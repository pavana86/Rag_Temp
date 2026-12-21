-- IQAC audit database (SQLite; portable to Postgres with minor type changes)
-- Design: typed tables where the template has a clean grid (students, admissions,
-- placement, pass %), and a generic response table + parsed numeric metrics for the
-- ~90 free-form audit parameters.

CREATE TABLE departments (
  dept_id INTEGER PRIMARY KEY,
  name TEXT UNIQUE NOT NULL,
  hod_name TEXT, faculty_count INTEGER, technical_staff INTEGER, supporting_staff INTEGER,
  programmes_offered TEXT, established_year INTEGER, accreditation TEXT
);

CREATE TABLE student_counts (          -- "Number of Students" grid
  dept_id INTEGER REFERENCES departments, academic_year TEXT, level TEXT CHECK(level IN ('UG','PG')),
  students INTEGER, PRIMARY KEY (dept_id, academic_year, level)
);

CREATE TABLE admissions (              -- "Admission (2025-26)"
  dept_id INTEGER REFERENCES departments, academic_year TEXT, level TEXT CHECK(level IN ('UG','PG')),
  sanctioned_intake INTEGER, actual_admitted INTEGER, PRIMARY KEY (dept_id, academic_year, level)
);

CREATE TABLE audit_sections (section_no INTEGER PRIMARY KEY, title TEXT NOT NULL);

CREATE TABLE audit_parameters (        -- the audit checklist itself (same for every dept)
  param_id INTEGER PRIMARY KEY, section_no INTEGER REFERENCES audit_sections,
  sl_no INTEGER, parameter_text TEXT NOT NULL, UNIQUE(section_no, sl_no)
);

CREATE TABLE audit_responses (         -- one row per dept x audit year x parameter
  dept_id INTEGER REFERENCES departments, audit_year TEXT, param_id INTEGER REFERENCES audit_parameters,
  quantitative_data TEXT, details TEXT,
  available TEXT CHECK(available IN ('Y','N','Partial') OR available IS NULL),
  reference_link TEXT, evaluator_remarks TEXT,
  PRIMARY KEY (dept_id, audit_year, param_id)
);

CREATE TABLE response_metrics (        -- numbers parsed out of quantitative_data, e.g. 'FDP: 12'
  dept_id INTEGER, audit_year TEXT, param_id INTEGER,
  metric TEXT,                          -- e.g. 'FDP', 'Professors/R', 'Allocated'
  value REAL
);
CREATE INDEX idx_metrics ON response_metrics(param_id, metric);

CREATE TABLE result_pass_pct (         -- semester-wise pass % (Learning & Teaching item 11)
  dept_id INTEGER, audit_year TEXT, level TEXT CHECK(level IN ('UG','PG')),
  semester TEXT, pass_pct REAL
);

CREATE TABLE placement_summary (       -- 'Placement - Trend' sheet
  dept_id INTEGER REFERENCES departments, academic_year TEXT, level TEXT CHECK(level IN ('UG','PG')),
  total_students INTEGER, eligible_students INTEGER, students_placed INTEGER, pct_placed REAL,
  companies_visited INTEGER, highest_ctc_lpa REAL, average_ctc_lpa REAL,
  PRIMARY KEY (dept_id, academic_year, level)
);

CREATE TABLE best_practices (dept_id INTEGER, audit_year TEXT, sl_no INTEGER, description TEXT);

CREATE TABLE audit_summary (
  dept_id INTEGER, audit_year TEXT, previous_atr_available TEXT, auditor_observations TEXT, audit_date TEXT,
  PRIMARY KEY (dept_id, audit_year)
);

-- Convenience view the agent should prefer for parameter-level questions
CREATE VIEW v_responses AS
SELECT r.dept_id, d.name AS department, r.audit_year, s.section_no, s.title AS section, p.sl_no, p.param_id,
       p.parameter_text, r.quantitative_data, r.details, r.available, r.reference_link, r.evaluator_remarks
FROM audit_responses r JOIN departments d USING(dept_id)
JOIN audit_parameters p USING(param_id) JOIN audit_sections s USING(section_no);

CREATE VIEW v_metrics AS
SELECT m.dept_id, d.name AS department, m.audit_year, p.section_no, p.param_id, p.parameter_text, m.metric, m.value
FROM response_metrics m JOIN departments d USING(dept_id) JOIN audit_parameters p USING(param_id);

-- ===== Flattened "easy mode" views: small LLMs should prefer these over raw response_metrics =====
CREATE VIEW v_faculty_adequacy AS            -- required vs available faculty per cadre (cadre 'TOTAL' = all)
SELECT m.dept_id, d.name AS department, m.audit_year,
       substr(m.metric, 1, instr(m.metric, '/') - 1) AS cadre,
       SUM(CASE WHEN m.metric LIKE '%/R' THEN m.value END) AS required,
       SUM(CASE WHEN m.metric LIKE '%/A' THEN m.value END) AS available,
       SUM(CASE WHEN m.metric LIKE '%/R' THEN m.value END) - SUM(CASE WHEN m.metric LIKE '%/A' THEN m.value END) AS shortfall
FROM response_metrics m JOIN departments d USING(dept_id)
WHERE m.metric LIKE '%/R' OR m.metric LIKE '%/A'
GROUP BY m.dept_id, m.audit_year, cadre;

CREATE VIEW v_budget AS                      -- allocated / sanctioned / expenditure (Rs) and utilisation %
SELECT m.dept_id, d.name AS department, m.audit_year, p.parameter_text AS item,
       SUM(CASE WHEN m.metric = 'Allocated'   THEN m.value END) AS allocated,
       SUM(CASE WHEN m.metric = 'Sanctioned'  THEN m.value END) AS sanctioned,
       SUM(CASE WHEN m.metric = 'Expenditure' THEN m.value END) AS expenditure,
       ROUND(100.0 * SUM(CASE WHEN m.metric = 'Expenditure' THEN m.value END)
                   / NULLIF(SUM(CASE WHEN m.metric = 'Allocated' THEN m.value END), 0), 1) AS utilisation_pct
FROM response_metrics m JOIN departments d USING(dept_id) JOIN audit_parameters p USING(param_id)
WHERE m.metric IN ('Allocated', 'Sanctioned', 'Expenditure')
GROUP BY m.dept_id, m.audit_year, m.param_id;

CREATE VIEW v_fdp_nptel AS                   -- faculty development programmes and NPTEL counts
SELECT m.dept_id, d.name AS department, m.audit_year,
       SUM(CASE WHEN m.metric = 'FDP'   THEN m.value END) AS fdp,
       SUM(CASE WHEN m.metric = 'NPTEL' THEN m.value END) AS nptel
FROM response_metrics m JOIN departments d USING(dept_id)
WHERE m.metric IN ('FDP', 'NPTEL') GROUP BY m.dept_id, m.audit_year;

CREATE VIEW v_department_summary AS          -- one row per department, headline numbers
SELECT d.dept_id, d.name AS department, d.hod_name, d.faculty_count,
  (SELECT SUM(s.students) FROM student_counts s WHERE s.dept_id = d.dept_id
     AND s.academic_year = (SELECT MAX(academic_year) FROM student_counts WHERE dept_id = d.dept_id)) AS latest_students,
  (SELECT ROUND(100.0 * SUM(a.actual_admitted) / NULLIF(SUM(a.sanctioned_intake), 0), 1)
     FROM admissions a WHERE a.dept_id = d.dept_id AND a.level = 'UG') AS ug_intake_fill_pct,
  (SELECT ROUND(AVG(r.pass_pct), 1) FROM result_pass_pct r WHERE r.dept_id = d.dept_id AND r.level = 'UG') AS avg_ug_pass_pct,
  (SELECT p.pct_placed FROM placement_summary p WHERE p.dept_id = d.dept_id AND p.level = 'UG'
     ORDER BY p.academic_year DESC LIMIT 1) AS latest_ug_placement_pct
FROM departments d;

-- Join-free views over the typed tables (every v_* view has dept_id AND department)
CREATE VIEW v_placement AS SELECT d.dept_id, d.name AS department, p.academic_year, p.level, p.total_students,
  p.eligible_students, p.students_placed, p.pct_placed, p.companies_visited, p.highest_ctc_lpa, p.average_ctc_lpa
FROM placement_summary p JOIN departments d USING(dept_id);
CREATE VIEW v_admissions AS SELECT d.dept_id, d.name AS department, a.academic_year, a.level, a.sanctioned_intake,
  a.actual_admitted, ROUND(100.0 * a.actual_admitted / NULLIF(a.sanctioned_intake, 0), 1) AS fill_pct
FROM admissions a JOIN departments d USING(dept_id);
CREATE VIEW v_student_counts AS SELECT d.dept_id, d.name AS department, s.academic_year, s.level, s.students
FROM student_counts s JOIN departments d USING(dept_id);
CREATE VIEW v_pass_pct AS SELECT d.dept_id, d.name AS department, r.audit_year, r.level, r.semester, r.pass_pct
FROM result_pass_pct r JOIN departments d USING(dept_id);
CREATE VIEW v_best_practices AS SELECT d.dept_id, d.name AS department, b.audit_year, b.sl_no, b.description
FROM best_practices b JOIN departments d USING(dept_id);
