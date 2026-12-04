-- ============================================================================
-- SQL Practice Programs (12 Queries)
-- ============================================================================

-- Setup: Sample schema and data so all queries can be executed directly
CREATE TABLE departments (
    dept_id INT PRIMARY KEY,
    dept_name VARCHAR(50) NOT NULL,
    location VARCHAR(50)
);

CREATE TABLE employees (
    emp_id INT PRIMARY KEY,
    emp_name VARCHAR(100) NOT NULL,
    dept_id INT,
    salary DECIMAL(10, 2),
    hire_date DATE,
    manager_id INT,
    FOREIGN KEY (dept_id) REFERENCES departments(dept_id)
);

INSERT INTO departments (dept_id, dept_name, location) VALUES
(1, 'Engineering', 'Bengaluru'),
(2, 'Data Science', 'Hyderabad'),
(3, 'Product', 'Pune'),
(4, 'Human Resources', 'Delhi');

INSERT INTO employees (emp_id, emp_name, dept_id, salary, hire_date, manager_id) VALUES
(101, 'Aarav Sharma', 1, 95000.00, '2022-03-15', NULL),
(102, 'Priya Verma', 1, 78000.00, '2023-06-01', 101),
(103, 'Rohan Das', 2, 88000.00, '2022-11-10', NULL),
(104, 'Sneha Nair', 2, 72000.00, '2024-01-20', 103),
(105, 'Vikram Singh', 3, 82000.00, '2023-02-14', NULL),
(106, 'Ananya Roy', 1, 69000.00, '2024-07-08', 101),
(107, 'Karthik Menon', NULL, 60000.00, '2024-09-12', 105);

-- ----------------------------------------------------------------------------
-- Program 1: Basic SELECT, WHERE, and ORDER BY
-- Retrieve employees earning more than 75,000, sorted by highest salary first.
-- ----------------------------------------------------------------------------
SELECT emp_id, emp_name, salary, hire_date
FROM employees
WHERE salary > 75000
ORDER BY salary DESC;

-- ----------------------------------------------------------------------------
-- Program 2: Pattern Matching with LIKE and IN
-- Find employees whose names start with 'A' or 'S' in departments 1 or 2.
-- ----------------------------------------------------------------------------
SELECT emp_id, emp_name, dept_id
FROM employees
WHERE (emp_name LIKE 'A%' OR emp_name LIKE 'S%')
  AND dept_id IN (1, 2);

-- ----------------------------------------------------------------------------
-- Program 3: Aggregate Functions (COUNT, AVG, MIN, MAX, SUM)
-- Calculate overall salary statistics across all employees.
-- ----------------------------------------------------------------------------
SELECT
    COUNT(*) AS total_employees,
    ROUND(AVG(salary), 2) AS avg_salary,
    MIN(salary) AS min_salary,
    MAX(salary) AS max_salary,
    SUM(salary) AS total_payroll
FROM employees;

-- ----------------------------------------------------------------------------
-- Program 4: GROUP BY and HAVING
-- Find departments where the average employee salary exceeds 75,000.
-- ----------------------------------------------------------------------------
SELECT
    dept_id,
    COUNT(emp_id) AS employee_count,
    ROUND(AVG(salary), 2) AS avg_dept_salary
FROM employees
WHERE dept_id IS NOT NULL
GROUP BY dept_id
HAVING AVG(salary) > 75000;

-- ----------------------------------------------------------------------------
-- Program 5: INNER JOIN
-- List employees along with their department names and office locations.
-- ----------------------------------------------------------------------------
SELECT
    e.emp_id,
    e.emp_name,
    d.dept_name,
    d.location,
    e.salary
FROM employees e
INNER JOIN departments d ON e.dept_id = d.dept_id;

-- ----------------------------------------------------------------------------
-- Program 6: LEFT JOIN (Finding Unassigned Records)
-- List all employees including those not yet assigned to any department.
-- ----------------------------------------------------------------------------
SELECT
    e.emp_id,
    e.emp_name,
    COALESCE(d.dept_name, 'Unassigned') AS department
FROM employees e
LEFT JOIN departments d ON e.dept_id = d.dept_id;

-- ----------------------------------------------------------------------------
-- Program 7: SELF JOIN
-- Display each employee alongside their reporting manager's name.
-- ----------------------------------------------------------------------------
SELECT
    e.emp_name AS employee,
    COALESCE(m.emp_name, 'No Manager') AS manager
FROM employees e
LEFT JOIN employees m ON e.manager_id = m.emp_id;

-- ----------------------------------------------------------------------------
-- Program 8: Subquery in WHERE Clause
-- Find employees who earn more than the company-wide average salary.
-- ----------------------------------------------------------------------------
SELECT emp_id, emp_name, salary
FROM employees
WHERE salary > (SELECT AVG(salary) FROM employees)
ORDER BY salary DESC;

-- ----------------------------------------------------------------------------
-- Program 9: Conditional Logic with CASE WHEN
-- Categorize employees into salary bands (High, Medium, Entry).
-- ----------------------------------------------------------------------------
SELECT
    emp_name,
    salary,
    CASE
        WHEN salary >= 85000 THEN 'High'
        WHEN salary >= 70000 THEN 'Medium'
        ELSE 'Entry'
    END AS salary_band
FROM employees;

-- ----------------------------------------------------------------------------
-- Program 10: Common Table Expression (CTE)
-- Use a CTE to compute department totals and filter high-budget departments.
-- ----------------------------------------------------------------------------
WITH DeptSummary AS (
    SELECT
        d.dept_name,
        COUNT(e.emp_id) AS headcount,
        COALESCE(SUM(e.salary), 0) AS total_salary
    FROM departments d
    LEFT JOIN employees e ON d.dept_id = e.dept_id
    GROUP BY d.dept_name
)
SELECT *
FROM DeptSummary
WHERE total_salary > 100000
ORDER BY total_salary DESC;

-- ----------------------------------------------------------------------------
-- Program 11: Window Functions (RANK)
-- Rank employees within each department based on their salary.
-- ----------------------------------------------------------------------------
SELECT
    e.emp_name,
    d.dept_name,
    e.salary,
    RANK() OVER (PARTITION BY e.dept_id ORDER BY e.salary DESC) AS dept_salary_rank
FROM employees e
INNER JOIN departments d ON e.dept_id = d.dept_id;

-- ----------------------------------------------------------------------------
-- Program 12: Finding the 2nd Highest Salary
-- Retrieve the second highest distinct salary in the company.
-- ----------------------------------------------------------------------------
SELECT MAX(salary) AS second_highest_salary
FROM employees
WHERE salary < (SELECT MAX(salary) FROM employees);
