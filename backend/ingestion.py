import os
import uuid
import logging
from pathlib import Path
from typing import List, Dict, Any, Optional
from langchain_text_splitters import RecursiveCharacterTextSplitter
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, VectorParams, PointStruct, Filter, FieldCondition, MatchValue
from sqlalchemy.orm import Session

from config import settings
from database import Document, Chunk, get_db

# Restrict threading to 1 thread per library to stay within Render's 512MB RAM
os.environ["OMP_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["VECLIB_MAXIMUM_THREADS"] = "1"
os.environ["NUMEXPR_NUM_THREADS"] = "1"
os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
os.environ["MALLOC_TRIM_THRESHOLD_"] = "65536"  # Tells glibc to return freed memory to the OS immediately

logger = logging.getLogger("ingestion")
logging.basicConfig(level=logging.INFO)


class IngestionEngine:
    def __init__(self):
        self._embedding_model = None
        self.vector_dim = 384  # bge-small-en-v1.5 vector dimensionality
        self.collection_name = settings.QDRANT_COLLECTION_NAME

        self._is_cloud = False
        # Initialize Qdrant Client (Cloud if URL provided, else persistent local disk)
        if settings.QDRANT_URL and settings.QDRANT_URL.strip():
            logger.info(f"Connecting to remote Qdrant Cloud at {settings.QDRANT_URL}")
            self.qdrant_client = QdrantClient(
                url=settings.QDRANT_URL,
                api_key=settings.QDRANT_API_KEY if settings.QDRANT_API_KEY else None,
            )
            self._is_cloud = True
        else:
            logger.info(f"Using local persistent Qdrant at {settings.LOCAL_QDRANT_PATH}")
            os.makedirs(settings.LOCAL_QDRANT_PATH, exist_ok=True)
            self.qdrant_client = QdrantClient(path=settings.LOCAL_QDRANT_PATH)

        self._ensure_collection()

    @property
    def embedding_model(self):
        """Lazy-loaded FastEmbed model (single-thread) to stay well within 512MB RAM."""
        if self._embedding_model is None:
            from fastembed import TextEmbedding
            logger.info(f"Lazy-loading FastEmbed model: {settings.FASTEMBED_MODEL_NAME} (threads=1)...")
            self._embedding_model = TextEmbedding(model_name=settings.FASTEMBED_MODEL_NAME, threads=1)
        return self._embedding_model

    def _ensure_collection(self):
        """Ensures the Qdrant vector collection exists."""
        try:
            collections = self.qdrant_client.get_collections().collections
            exists = any(c.name == self.collection_name for c in collections)
            if not exists:
                logger.info(f"Creating Qdrant collection '{self.collection_name}' with dim {self.vector_dim}")
                self.qdrant_client.create_collection(
                    collection_name=self.collection_name,
                    vectors_config=VectorParams(size=self.vector_dim, distance=Distance.COSINE),
                )
            # Create payload indexes for fast filtering and deletion (Cloud Qdrant only)
            if self._is_cloud:
                try:
                    from qdrant_client.models import PayloadSchemaType
                    for field_name in ["user_id", "document_id", "domain_category", "filename"]:
                        try:
                            self.qdrant_client.create_payload_index(
                                collection_name=self.collection_name,
                                field_name=field_name,
                                field_schema=PayloadSchemaType.KEYWORD,
                            )
                        except Exception:
                            pass
                except Exception:
                    pass
        except Exception as e:
            logger.error(f"Error connecting to Qdrant Cloud ({e}). Falling back to local persistent Qdrant storage.")
            try:
                os.makedirs(settings.LOCAL_QDRANT_PATH, exist_ok=True)
                self.qdrant_client = QdrantClient(path=settings.LOCAL_QDRANT_PATH)
                collections = self.qdrant_client.get_collections().collections
                if not any(c.name == self.collection_name for c in collections):
                    self.qdrant_client.create_collection(
                        collection_name=self.collection_name,
                        vectors_config=VectorParams(size=self.vector_dim, distance=Distance.COSINE),
                    )
            except Exception as e2:
                logger.error(f"Local Qdrant fallback error: {e2}")

    # =========================================================================
    # Multi-Format Parsers
    # =========================================================================

    @staticmethod
    def parse_pdf(file_path: str) -> List[Dict[str, Any]]:
        """Parses PDF preserving page numbers."""
        import pypdf
        pages_content = []
        reader = pypdf.PdfReader(file_path)
        for i, page in enumerate(reader.pages):
            text = page.extract_text() or ""
            if text.strip():
                pages_content.append({"text": text.strip(), "page_number": i + 1})
        return pages_content

    @staticmethod
    def parse_docx(file_path: str) -> List[Dict[str, Any]]:
        """Parses DOCX documents."""
        import docx
        doc = docx.Document(file_path)
        full_text = []
        for para in doc.paragraphs:
            if para.text.strip():
                full_text.append(para.text.strip())
        for table in doc.tables:
            for row in table.rows:
                row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                if row_text:
                    full_text.append(row_text)

        joined = "\n\n".join(full_text)
        return [{"text": joined, "page_number": 1}] if joined else []

    @staticmethod
    def parse_txt(file_path: str) -> List[Dict[str, Any]]:
        """Parses plain TXT file with utf-8 / latin-1 fallback."""
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                text = f.read()
        except UnicodeDecodeError:
            with open(file_path, "r", encoding="latin-1") as f:
                text = f.read()
        return [{"text": text.strip(), "page_number": 1}] if text.strip() else []

    @staticmethod
    def parse_csv(file_path: str) -> List[Dict[str, Any]]:
        """Parses FAQ or tabular CSV files into contextual question-answer units."""
        import pandas as pd
        try:
            df = pd.read_csv(file_path, skipinitialspace=True)
        except Exception:
            df = pd.read_csv(file_path, on_bad_lines="skip", encoding="latin-1", skipinitialspace=True)

        results = []

        # Check if question/answer structure exists
        q_col = next((c for c in df.columns if "question" in c.lower() or "query" in c.lower() or "prompt" in c.lower()), None)
        a_col = next((c for c in df.columns if "answer" in c.lower() or "response" in c.lower() or "resolution" in c.lower()), None)
        cat_col = next((c for c in df.columns if "category" in c.lower() or "topic" in c.lower() or "domain" in c.lower()), None)

        if q_col and a_col:
            for row_idx, (_, row) in enumerate(df.iterrows(), start=1):
                if pd.isna(row[q_col]) or pd.isna(row[a_col]):
                    continue
                q = str(row[q_col]).strip()
                a = str(row[a_col]).strip()
                if not q or not a or q.lower() == "nan" or a.lower() == "nan":
                    continue
                cat = str(row[cat_col]).strip() if cat_col and pd.notna(row[cat_col]) else None
                cat_str = f" [Category: {cat}]" if cat and cat.lower() != "nan" else ""
                faq_text = f"FAQ Item #{row_idx}{cat_str}\nQuestion: {q}\nAnswer: {a}"
                results.append({"text": faq_text, "page_number": 1})
        else:
            # General CSV: serialize row entries
            for row_idx, (_, row) in enumerate(df.iterrows(), start=1):
                row_str = " ; ".join(
                    f"{col}: {val}" for col, val in row.items()
                    if pd.notna(val) and str(val).strip().lower() != "nan"
                )
                if row_str.strip():
                    results.append({"text": f"Row #{row_idx}: {row_str}", "page_number": (row_idx // 20) + 1})

        return results

    def extract_document_pages(self, file_path: str, filename: str) -> List[Dict[str, Any]]:
        """Determines format and extracts page-level text."""
        ext = Path(filename).suffix.lower()
        if ext == ".pdf":
            return self.parse_pdf(file_path)
        elif ext in [".docx", ".doc"]:
            return self.parse_docx(file_path)
        elif ext == ".csv":
            return self.parse_csv(file_path)
        elif ext in [".txt", ".md"]:
            return self.parse_txt(file_path)
        else:
            raise ValueError(f"Unsupported file format: {ext}. Supported formats: PDF, DOCX, TXT, CSV")

    # =========================================================================
    # Chunking & Embedding Pipeline
    # =========================================================================

    def chunk_and_index_document(
        self,
        file_path: str,
        filename: str,
        domain_category: str,
        db_session: Session,
        user_id: Optional[str] = None,
    ) -> Document:
        """Parses document, applies RecursiveCharacterTextSplitter (chunk size: 800, overlap: 120),

        computes FastEmbed vectors, indexes into Qdrant, and commits to SQL DB.
        user_id is stored in both the SQL Document record and every Qdrant point
        payload so retrieval can be scoped per user.
        """
        pages = self.extract_document_pages(file_path, filename)
        if not pages:
            raise ValueError(f"No readable text content extracted from {filename}")

        # Determine file type
        ext = Path(filename).suffix.lower().replace(".", "")

        # Create Document record (with optional user ownership)
        doc_record = Document(
            filename=filename,
            file_type=ext,
            domain_category=domain_category or "General",
            user_id=user_id,
        )
        db_session.add(doc_record)
        db_session.flush()  # Populates doc_record.id

        text_splitter = RecursiveCharacterTextSplitter(
            chunk_size=settings.CHUNK_SIZE,
            chunk_overlap=settings.CHUNK_OVERLAP,
            separators=["\n\n", "\n", ". ", " ", ""],
        )

        all_chunk_records = []
        chunk_texts_for_embedding = []
        chunk_metadata_list = []

        chunk_counter = 0
        for page in pages:
            raw_text = page["text"]
            page_num = page["page_number"]
            splits = text_splitter.split_text(raw_text)

            for split in splits:
                clean_text = split.strip()
                if not clean_text:
                    continue

                chunk_counter += 1
                chunk_id = str(uuid.uuid4())

                # SQLAlchemy record
                chunk_obj = Chunk(
                    id=chunk_id,
                    document_id=doc_record.id,
                    chunk_index=chunk_counter,
                    chunk_text=clean_text,
                    page_number=page_num,
                )
                all_chunk_records.append(chunk_obj)

                # Prepare for Qdrant
                chunk_texts_for_embedding.append(clean_text)
                chunk_metadata_list.append(
                    {
                        "chunk_id": chunk_id,
                        "document_id": doc_record.id,
                        "filename": filename,
                        "chunk_index": chunk_counter,
                        "page_number": page_num,
                        "chunk_text": clean_text,
                        "domain_category": domain_category,
                        "user_id": user_id,  # store for per-user retrieval scoping
                    }
                )

        if not all_chunk_records:
            raise ValueError(f"Could not generate text chunks for {filename}")

        # Batch compute local CPU FastEmbed vectors with small batch size to prevent memory spikes
        logger.info(f"Generating FastEmbed embeddings for {len(chunk_texts_for_embedding)} chunks...")
        embeddings = list(self.embedding_model.embed(chunk_texts_for_embedding, batch_size=8))

        # Prepare Qdrant Points
        points = []
        for i, (embedding, meta) in enumerate(zip(embeddings, chunk_metadata_list)):
            points.append(
                PointStruct(
                    id=meta["chunk_id"],
                    vector=embedding.tolist(),
                    payload=meta,
                )
            )

        # Batch upload to Qdrant
        logger.info(f"Indexing {len(points)} points into Qdrant collection '{self.collection_name}'...")
        self.qdrant_client.upsert(
            collection_name=self.collection_name,
            points=points,
        )

        # Update SQL DB
        doc_record.chunk_count = len(all_chunk_records)
        db_session.add_all(all_chunk_records)
        db_session.commit()
        db_session.refresh(doc_record)

        # Release temporary vector memory
        del points
        del embeddings
        del chunk_texts_for_embedding
        import gc
        gc.collect()

        logger.info(f"Successfully indexed document '{filename}' with {len(all_chunk_records)} chunks.")
        return doc_record

    # =========================================================================
    # Semantic Search
    # =========================================================================

    def search_candidates(
        self,
        query: str,
        top_k: int = None,
        domain_filter: Optional[str] = None,
        user_id: Optional[str] = None,
        active_doc_ids: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Embeds query using FastEmbed and searches Qdrant for top candidate chunks.
        
        Args:
            query: Natural language query string.
            top_k: Number of candidates to retrieve (defaults to RETRIEVAL_TOP_K).
            domain_filter: Optional domain category constraint.
            user_id: If provided, strictly restricts search to chunks uploaded by this user.
            active_doc_ids: If provided, strictly restricts search to documents currently active in user's DB.
        """
        # If the user has explicitly 0 active documents in DB, return empty immediately
        if active_doc_ids is not None and len(active_doc_ids) == 0:
            logger.info("Active document list is empty. Returning 0 candidate chunks.")
            return []

        top_k = top_k or settings.RETRIEVAL_TOP_K

        # Generate query embedding
        query_embeddings = list(self.embedding_model.embed([query]))
        if not query_embeddings:
            return []
        query_vector = query_embeddings[0].tolist()

        # Build Qdrant filter conditions
        must_conditions = []
        if domain_filter and domain_filter.lower() != "all":
            must_conditions.append(
                FieldCondition(
                    key="domain_category",
                    match=MatchValue(value=domain_filter),
                )
            )
        if user_id:
            # Strictly match authenticated user's ID — NEVER allow orphan or other users' chunks
            must_conditions.append(
                FieldCondition(
                    key="user_id",
                    match=MatchValue(value=user_id),
                )
            )

        if active_doc_ids:
            try:
                from qdrant_client.models import MatchAny
                must_conditions.append(
                    FieldCondition(
                        key="document_id",
                        match=MatchAny(any=active_doc_ids),
                    )
                )
            except Exception:
                pass

        qdrant_filter = Filter(must=must_conditions) if must_conditions else None

        # Search in Qdrant
        search_result = []
        try:
            if hasattr(self.qdrant_client, "query_points"):
                search_result = self.qdrant_client.query_points(
                    collection_name=self.collection_name,
                    query=query_vector,
                    query_filter=qdrant_filter,
                    limit=top_k * 2 if active_doc_ids else top_k,
                ).points
            else:
                search_result = self.qdrant_client.search(
                    collection_name=self.collection_name,
                    query_vector=query_vector,
                    query_filter=qdrant_filter,
                    limit=top_k * 2 if active_doc_ids else top_k,
                )
        except Exception as filter_err:
            logger.error(f"Filtered Qdrant search encountered error: {filter_err}")
            return []

        try:
            candidates = []
            for hit in search_result:
                payload = hit.payload or {}
                chunk_user_id = payload.get("user_id")
                chunk_doc_id = payload.get("document_id")

                # Strict Security Post-Filter: Never allow chunks from other users
                if user_id and chunk_user_id and chunk_user_id != user_id:
                    continue

                # Strict Active Document Post-Filter: Never allow deleted documents to be returned
                if active_doc_ids is not None and chunk_doc_id not in active_doc_ids:
                    continue

                candidates.append(
                    {
                        "chunk_id": str(hit.id),
                        "score": float(hit.score),
                        "chunk_text": payload.get("chunk_text", ""),
                        "document_id": chunk_doc_id or "",
                        "filename": payload.get("filename", "Unknown Document"),
                        "page_number": payload.get("page_number", 1),
                        "chunk_index": payload.get("chunk_index", 0),
                        "domain_category": payload.get("domain_category", "General"),
                    }
                )

                if len(candidates) >= top_k:
                    break

            return candidates
        except Exception as e:
            logger.error(f"Error parsing Qdrant search results: {e}")
            return []

    def delete_document(self, document_id: str, db_session: Session) -> bool:
        """Deletes a document and its chunks from both Qdrant and SQL DB."""
        # 1. Query document record from DB
        doc = db_session.query(Document).filter(Document.id == document_id).first()
        
        # 2. Retrieve all chunk IDs for this document (if doc exists)
        chunk_rows = db_session.query(Chunk.id).filter(Chunk.document_id == document_id).all()
        chunk_ids = [str(r[0]) for r in chunk_rows]

        # 3. Delete points from Qdrant by Point IDs AND by document_id filter
        try:
            from qdrant_client.models import PointIdsList
            if chunk_ids:
                try:
                    self.qdrant_client.delete(
                        collection_name=self.collection_name,
                        points_selector=PointIdsList(points=chunk_ids),
                    )
                    logger.info(f"Deleted {len(chunk_ids)} vector points by PointIdsList from Qdrant for document {document_id}")
                except Exception as e1:
                    logger.warning(f"PointIdsList delete failed ({e1}). Trying Filter delete.")

            # Always run payload filter delete to ensure 100% vector cleanup
            self.qdrant_client.delete(
                collection_name=self.collection_name,
                points_selector=Filter(
                    must=[FieldCondition(key="document_id", match=MatchValue(value=document_id))]
                ),
            )
            logger.info(f"Deleted points by document_id Filter from Qdrant for document {document_id}")
        except Exception as q_err:
            logger.error(f"Error deleting points from Qdrant for document {document_id}: {q_err}")

        if not doc:
            logger.warning(f"Document {document_id} not found in database (already removed).")
            return True

        # 4. Explicitly delete child chunks first, then document to prevent FK violations
        try:
            db_session.query(Chunk).filter(Chunk.document_id == document_id).delete(synchronize_session=False)
            db_session.delete(doc)
            db_session.commit()
            logger.info(f"Successfully deleted document '{doc.filename}' ({document_id}) from database.")
            return True
        except Exception as e:
            logger.error(f"Error deleting document {document_id} from DB: {e}")
            db_session.rollback()
            return False
            logger.info(f"Successfully deleted document '{doc.filename}' ({document_id}) from database.")
            return True
        except Exception as e:
            logger.error(f"Error deleting document {document_id} from DB: {e}")
            db_session.rollback()
            return False


# Global singleton instance
ingestion_engine = IngestionEngine()
