
"""Load IQAC audit workbooks (.xls, one per department) into SQLite.

Usage:
  python ingest.py init
  python ingest.py load FILE.xls --dept "CSE" --audit-year 2025-26
  python ingest.py demo

SQLite connections are local to each operation and are always closed.
"""

import argparse
import random
import re
import sqlite3
import sys
import warnings
from pathlib import Path

import pandas as pd


warnings.filterwarnings(
    "ignore",
    message=".*xlrd.*"
)

DB = Path(__file__).resolve().with_name("iqac.db")
NUM = r"(-?\d[\d,]*(?:\.\d+)?)"


# ---------------------------------------------------------
# Metric extraction
# ---------------------------------------------------------

def extract_metrics(text):
    """Return [(metric, value)] from a free-text quantitative cell."""
    if not isinstance(text, str):
        return []

    out = []
    prefix = None

    pattern = (
        r"([A-Za-z][A-Za-z .&/()\-]*?)\s*:\s*"
        r"(?:Rs\.?|₹|INR)?\s*"
        + NUM
        + r"?"
    )

    for match in re.finditer(pattern, text):
        label = re.sub(
            r"^[a-z]\.\s+",
            "",
            match.group(1).strip()
        )

        value = match.group(2)

        if value is None:
            prefix = label

        else:
            metric = (
                f"{prefix}/{label}"
                if prefix and len(label) <= 2
                else label
            )

            out.append((
                metric,
                float(value.replace(",", ""))
            ))

            if len(label) > 2:
                prefix = None

    return out


def cell(df, row, column):
    try:
        value = df.iat[row, column]
    except (IndexError, KeyError):
        return None

    if pd.isna(value):
        return None

    return (
        str(value)
        .strip()
        .replace("\xa0", " ")
        or None
    )


def first_num(value):
    match = re.search(NUM, value or "")

    if not match:
        return None

    return float(
        match.group(1).replace(",", "")
    )


# ---------------------------------------------------------
# Workbook parsing
# ---------------------------------------------------------

def parse_workbook(path, dept=None):
    path = Path(path)

    engine = (
        "xlrd"
        if path.suffix.lower() == ".xls"
        else "openpyxl"
    )

    with pd.ExcelFile(path, engine=engine) as workbook:
        main = pd.read_excel(
            workbook,
            sheet_name=workbook.sheet_names[0],
            header=None
        )

        out = {
            "dept": dept,
            "basic": {},
            "students": [],
            "admissions": [],
            "sections": [],
            "params": [],
            "pass": [],
            "best": [],
            "summary": {},
            "placement": []
        }

        # Department name.
        for row in range(len(main)):
            value = cell(main, row, 1)

            if value and value.lower().startswith(
                "name of the department"
            ):
                name = (
                    value.split(":", 1)[1].strip()
                    if ":" in value
                    else ""
                )

                name = (
                    name
                    or cell(main, row, 2)
                    or cell(main, row, 3)
                    or ""
                )

                out["dept"] = dept or name or path.stem

        out["dept"] = out["dept"] or path.stem

        section_no = None

        for row in range(len(main)):
            label = cell(main, row, 1) or ""
            c0 = cell(main, row, 0) or ""

            # Basic information block.
            simple_fields = {
                "name of hod": "hod_name",
                "number of faculty": "faculty_count",
                "programmes offered": "programmes_offered",
                "year of establishment": "established_year",
                "current accreditation": "accreditation"
            }

            for prefix, field in simple_fields.items():
                if label.lower().startswith(prefix):
                    out["basic"][field] = (
                        cell(main, row, 2)
                        or cell(main, row, 3)
                    )

            if label.lower().startswith("number of non teaching"):
                for column in (3, 4):
                    value = cell(main, row, column) or ""

                    if value.lower().startswith("technical"):
                        out["basic"]["technical_staff"] = first_num(value)

                    if value.lower().startswith("supp"):
                        out["basic"]["supporting_staff"] = first_num(value)

            # Student counts.
            if label.lower().startswith("number of students"):
                for column in range(3, 7):
                    academic_year = re.search(
                        r"(\d{4})\s*-\s*(\d{2,4})",
                        cell(main, row, column) or ""
                    )

                    values = cell(main, row + 1, column) or ""

                    if academic_year:
                        academic_year = (
                            f"{academic_year.group(1)}-"
                            f"{academic_year.group(2)[-2:]}"
                        )

                        for level in ("UG", "PG"):
                            match = re.search(
                                level + r":\s*" + NUM,
                                values
                            )

                            if match:
                                count = int(
                                    float(
                                        match.group(1).replace(",", "")
                                    )
                                )

                                out["students"].append(
                                    (academic_year, level, count)
                                )

            # Admissions.
            if label.lower().startswith("admission"):
                academic_year_match = re.search(
                    r"(\d{4}-\d{2})",
                    label
                )

                academic_year = (
                    academic_year_match.group(1)
                    if academic_year_match
                    else None
                )

                # Assumption: first Sanctioned/Actual pair is UG,
                # second pair is PG. Values are on the next row.
                for level, (sanctioned_col, actual_col) in (
                    ("UG", (3, 4)),
                    ("PG", (5, 6))
                ):
                    sanctioned = first_num(
                        cell(main, row + 1, sanctioned_col)
                    )

                    actual = first_num(
                        cell(main, row + 1, actual_col)
                    )

                    if sanctioned is not None or actual is not None:
                        out["admissions"].append(
                            (
                                academic_year,
                                level,
                                sanctioned,
                                actual
                            )
                        )

            # Section header, e.g. "1. Curriculum".
            section_match = re.match(
                r"^(\d+)\.\s*(.+)$",
                label
            )

            if (
                section_match
                and (cell(main, row + 1, 0) or "").lower().startswith("sl")
            ):
                section_no = int(section_match.group(1))

                out["sections"].append(
                    (
                        section_no,
                        section_match.group(2).strip()
                    )
                )

                continue

            if (
                label.lower().startswith("best practices")
                or c0.lower().startswith("best practices")
            ):
                section_no = "BP"
                continue

            if label.lower().startswith(
                "department action taken report"
            ):
                out["summary"]["previous_atr_available"] = label
                section_no = None
                continue

            if label.lower().startswith("observations"):
                section_no = None
                continue

            # Best practices.
            if section_no == "BP" and c0.isdigit():
                out["best"].append(
                    (
                        int(c0),
                        cell(main, row, 1)
                    )
                )

            # Audit parameter rows.
            elif isinstance(section_no, int) and c0.isdigit():
                quant_cells = [
                    cell(main, row, column)
                    for column in (2, 3, 4, 5)
                ]

                wide = any(
                    value and ":" in value
                    for value in quant_cells[2:]
                )

                quant = " ".join(
                    value
                    for value in (
                        quant_cells
                        if wide
                        else quant_cells[:1]
                    )
                    if value
                )

                available = (
                    None
                    if wide
                    else cell(main, row, 4)
                )

                available = {
                    "y": "Y",
                    "yes": "Y",
                    "n": "N",
                    "no": "N",
                    "partial": "Partial"
                }.get(
                    (available or "").lower()
                )

                if quant and not re.search(r"\d", quant):
                    quant = None

                details_cell = cell(main, row, 3)
                link_cell = cell(main, row, 5)

                details = (
                    None
                    if (
                        wide
                        or (details_cell or "").lower().startswith("ug - pass")
                    )
                    else details_cell
                )

                link = (
                    None
                    if (
                        wide
                        or re.match(
                            r"(?i)(ug|pg) - pass",
                            link_cell or ""
                        )
                    )
                    else link_cell
                )

                out["params"].append({
                    "section_no": section_no,
                    "sl_no": int(c0),
                    "text": label,
                    "quant": quant or None,
                    "details": details,
                    "available": available,
                    "remarks": cell(main, row, 6),
                    "link": link
                })

            # Pass percentage rows in section 5.
            elif (
                section_no == 5
                and not c0.strip()
                and cell(main, row, 3) in (
                    "I", "II", "III", "IV",
                    "V", "VI", "VII/VIII", "VIII"
                )
            ):
                semester = cell(main, row, 3)

                ug = first_num(cell(main, row, 4))

                pg_text = cell(main, row, 5) or ""
                pg = first_num(pg_text.split(":")[-1])

                if ug is not None:
                    out["pass"].append(
                        ("UG", semester, ug)
                    )

                if pg is not None:
                    out["pass"].append(
                        ("PG", semester, pg)
                    )

        # Placement sheet.
        if "Placement - Trend" in workbook.sheet_names:
            placement = pd.read_excel(
                workbook,
                sheet_name="Placement - Trend",
                header=None
            )

            for row in range(len(placement)):
                for level, start_col in (
                    ("UG", 1),
                    ("PG", 10)
                ):
                    academic_year = cell(
                        placement,
                        row,
                        start_col
                    )

                    if (
                        academic_year
                        and re.match(r"\d{4}-\d{2}", academic_year)
                    ):
                        values = [
                            first_num(
                                cell(
                                    placement,
                                    row,
                                    start_col + offset
                                )
                            )
                            for offset in range(1, 8)
                        ]

                        if any(value is not None for value in values):
                            out["placement"].append(
                                (
                                    academic_year,
                                    level,
                                    *values
                                )
                            )

    return out


# ---------------------------------------------------------
# SQLite connection helpers
# ---------------------------------------------------------

def connect(path=None):
    """
    Open a new SQLite connection.

    Never share this connection between threads.
    The caller is responsible for closing it.
    """
    db_path = Path(path or DB).expanduser().resolve()

    con = sqlite3.connect(
        str(db_path),
        timeout=30
    )

    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA busy_timeout = 30000")

    return con


def init_db(path=None):
    """Create an empty database using schema.sql."""
    db_path = Path(path or DB).expanduser().resolve()
    schema_path = Path(__file__).resolve().with_name("schema.sql")

    if not schema_path.exists():
        raise FileNotFoundError(
            f"Schema file not found: {schema_path}"
        )

    if db_path.exists():
        db_path.unlink()

    con = connect(db_path)

    try:
        schema_sql = schema_path.read_text(encoding="utf-8")
        con.executescript(schema_sql)
        con.commit()

    except Exception:
        con.rollback()
        raise

    finally:
        con.close()


# ---------------------------------------------------------
# Database loading
# ---------------------------------------------------------

def load(parsed, audit_year, path=None):
    """
    Load one parsed department workbook into SQLite.

    A new connection is created for this call and closed before
    the function returns. Any failure rolls back the transaction.
    """
    con = connect(path)

    try:
        cur = con.cursor()
        basic = parsed["basic"]

        cur.execute(
            """
            INSERT OR IGNORE INTO departments(name)
            VALUES (?)
            """,
            (parsed["dept"],)
        )

        department_row = cur.execute(
            """
            SELECT dept_id
            FROM departments
            WHERE name = ?
            """,
            (parsed["dept"],)
        ).fetchone()

        if not department_row:
            raise RuntimeError(
                f"Could not find department: {parsed['dept']}"
            )

        dept_id = department_row[0]

        cur.execute(
            """
            UPDATE departments
            SET
                hod_name = ?,
                faculty_count = ?,
                technical_staff = ?,
                supporting_staff = ?,
                programmes_offered = ?,
                established_year = ?,
                accreditation = ?
            WHERE dept_id = ?
            """,
            (
                basic.get("hod_name"),
                first_num(str(basic.get("faculty_count") or "")),
                basic.get("technical_staff"),
                basic.get("supporting_staff"),
                basic.get("programmes_offered"),
                first_num(str(basic.get("established_year") or "")),
                basic.get("accreditation"),
                dept_id
            )
        )

        # Sections.
        for section_number, title in parsed["sections"]:
            cur.execute(
                """
                INSERT OR IGNORE INTO audit_sections
                VALUES (?, ?)
                """,
                (section_number, title)
            )

        # Audit parameters and responses.
        for parameter in parsed["params"]:
            cur.execute(
                """
                INSERT OR IGNORE INTO audit_parameters
                    (section_no, sl_no, parameter_text)
                VALUES (?, ?, ?)
                """,
                (
                    parameter["section_no"],
                    parameter["sl_no"],
                    parameter["text"]
                )
            )

            parameter_row = cur.execute(
                """
                SELECT param_id
                FROM audit_parameters
                WHERE section_no = ?
                  AND sl_no = ?
                """,
                (
                    parameter["section_no"],
                    parameter["sl_no"]
                )
            ).fetchone()

            if not parameter_row:
                raise RuntimeError(
                    "Could not resolve audit parameter "
                    f"{parameter['section_no']}/{parameter['sl_no']}"
                )

            parameter_id = parameter_row[0]

            response_fields = (
                "quant",
                "details",
                "available",
                "link",
                "remarks"
            )

            if any(parameter.get(key) for key in response_fields):
                cur.execute(
                    """
                    INSERT OR REPLACE INTO audit_responses
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        dept_id,
                        audit_year,
                        parameter_id,
                        parameter.get("quant"),
                        parameter.get("details"),
                        parameter.get("available"),
                        parameter.get("link"),
                        parameter.get("remarks")
                    )
                )

                cur.execute(
                    """
                    DELETE FROM response_metrics
                    WHERE dept_id = ?
                      AND audit_year = ?
                      AND param_id = ?
                    """,
                    (
                        dept_id,
                        audit_year,
                        parameter_id
                    )
                )

                for metric, value in extract_metrics(
                    parameter.get("quant")
                ):
                    cur.execute(
                        """
                        INSERT INTO response_metrics
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            dept_id,
                            audit_year,
                            parameter_id,
                            metric,
                            value
                        )
                    )

        # Student counts.
        for academic_year, level, count in parsed["students"]:
            cur.execute(
                """
                INSERT OR REPLACE INTO student_counts
                VALUES (?, ?, ?, ?)
                """,
                (
                    dept_id,
                    academic_year,
                    level,
                    count
                )
            )

        # Admissions.
        for academic_year, level, sanctioned, actual in parsed["admissions"]:
            cur.execute(
                """
                INSERT OR REPLACE INTO admissions
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    dept_id,
                    academic_year or audit_year,
                    level,
                    sanctioned,
                    actual
                )
            )

        # Pass percentage.
        cur.execute(
            """
            DELETE FROM result_pass_pct
            WHERE dept_id = ?
              AND audit_year = ?
            """,
            (dept_id, audit_year)
        )

        for level, semester, percentage in parsed["pass"]:
            cur.execute(
                """
                INSERT INTO result_pass_pct
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    dept_id,
                    audit_year,
                    level,
                    semester,
                    percentage
                )
            )

        # Placement.
        for (
            academic_year,
            level,
            total,
            eligible,
            placed,
            percentage,
            companies,
            highest,
            average
        ) in parsed["placement"]:
            cur.execute(
                """
                INSERT OR REPLACE INTO placement_summary
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    dept_id,
                    academic_year,
                    level,
                    total,
                    eligible,
                    placed,
                    percentage,
                    companies,
                    highest,
                    average
                )
            )

        # Best practices.
        cur.execute(
            """
            DELETE FROM best_practices
            WHERE dept_id = ?
              AND audit_year = ?
            """,
            (dept_id, audit_year)
        )

        for number, description in parsed["best"]:
            if description:
                cur.execute(
                    """
                    INSERT INTO best_practices
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        dept_id,
                        audit_year,
                        number,
                        description
                    )
                )

        con.commit()
        return dept_id

    except Exception:
        con.rollback()
        raise

    finally:
        con.close()


# ---------------------------------------------------------
# Synthetic demo data (NOT real)
# ---------------------------------------------------------

def demo(template):
    """
    Reuse the real template's parameter list and create
    three synthetic departments for testing.
    """
    random.seed(7)

    base = parse_workbook(
        template,
        dept="_tmp"
    )

    init_db()

    for department in ("CSE", "ISE", "ECE"):
        parsed = dict(base, dept=department)

        parsed["basic"] = {
            "hod_name": f"Dr. {department} HOD",
            "faculty_count": random.randint(30, 60),
            "technical_staff": random.randint(5, 12),
            "supporting_staff": random.randint(3, 9),
            "established_year": random.randint(1995, 2012),
            "accreditation": "NBA (UG)"
        }

        parsed["students"] = [
            (
                academic_year,
                level,
                (
                    random.randint(300, 700)
                    if level == "UG"
                    else random.randint(20, 60)
                )
            )
            for academic_year in (
                "2023-24",
                "2024-25",
                "2025-26"
            )
            for level in ("UG", "PG")
        ]

        parsed["admissions"] = [
            (
                "2025-26",
                "UG",
                180,
                random.randint(150, 180)
            ),
            (
                "2025-26",
                "PG",
                24,
                random.randint(10, 24)
            )
        ]

        parsed["placement"] = []

        for academic_year in (
            "2022-23",
            "2023-24",
            "2024-25"
        ):
            eligible = random.randint(120, 170)
            placed = random.randint(80, eligible)

            parsed["placement"].append(
                (
                    academic_year,
                    "UG",
                    eligible + 10,
                    eligible,
                    placed,
                    round(100 * placed / eligible, 1),
                    random.randint(40, 90),
                    round(random.uniform(12, 40), 1),
                    round(random.uniform(4, 8), 1)
                )
            )

        parsed["pass"] = [
            (
                "UG",
                semester,
                round(random.uniform(70, 98), 1)
            )
            for semester in (
                "I", "II", "III", "IV", "V", "VI"
            )
        ]

        parameters = []

        for parameter in base["params"]:
            item = dict(parameter)

            key = (
                parameter["section_no"],
                parameter["sl_no"]
            )

            if key == (2, 1):
                item["quant"] = (
                    "Professors: %d Associate Professors: %d "
                    "Assistant Professors: %d"
                ) % (
                    random.randint(3, 9),
                    random.randint(6, 14),
                    random.randint(15, 35)
                )

            elif key == (2, 3):
                professors = random.randint(5, 8)
                associates = random.randint(9, 14)
                assistants = random.randint(20, 32)
                total = professors + associates + assistants

                item["quant"] = (
                    "Professors: R: 8 A: %d "
                    "Associate Professors: R: 14 A: %d "
                    "Assistant Professors: R: 32 A: %d "
                    "TOTAL: R: 54 A: %d"
                ) % (
                    professors,
                    associates,
                    assistants,
                    total
                )

            elif key == (2, 5):
                item["quant"] = (
                    "FDP: %d NPTEL: %d"
                ) % (
                    random.randint(5, 40),
                    random.randint(2, 25)
                )

            elif key == (4, 1):
                allocated = random.randint(20, 60) * 100000

                item["quant"] = (
                    "Allocated: Rs. %d "
                    "Sanctioned: Rs. %d "
                    "Expenditure: Rs. %d"
                ) % (
                    allocated,
                    int(allocated * 0.9),
                    int(allocated * 0.8)
                )

            elif key == (9, 1):
                item["quant"] = (
                    "Total: %d"
                ) % random.randint(10, 80)

            elif key == (3, 1):
                item["quant"] = (
                    "Class rooms: %d Labs: %d"
                ) % (
                    random.randint(10, 25),
                    random.randint(8, 20)
                )

            if item.get("quant"):
                item["available"] = random.choice(
                    ["Y", "Y", "Partial"]
                )
                item["details"] = "Synthetic demo data"

            parameters.append(item)

        parsed["params"] = parameters

        parsed["best"] = [
            (1, "Synthetic best practice"),
            (2, "Synthetic mentoring programme")
        ]

        load(
            parsed,
            "2025-26"
        )

    print(
        "Demo DB created with CSE, ISE, ECE (synthetic)."
    )


# ---------------------------------------------------------
# Command-line interface
# ---------------------------------------------------------

if __name__ == "__main__":
    parser = argparse.ArgumentParser()

    subparsers = parser.add_subparsers(
        dest="cmd",
        required=True
    )

    subparsers.add_parser("init")

    load_parser = subparsers.add_parser("load")
    load_parser.add_argument("file")
    load_parser.add_argument("--dept")
    load_parser.add_argument(
        "--audit-year",
        default="2025-26"
    )

    demo_parser = subparsers.add_parser("demo")
    demo_parser.add_argument(
        "--template",
        help=(
            "Path to the blank IQAC .xls "
            "(default: first .xls next to this script)"
        )
    )

    args = parser.parse_args()

    if args.cmd == "init":
        init_db()
        print(f"Database initialized: {DB}")

    elif args.cmd == "load":
        if not DB.exists():
            init_db()

        parsed = parse_workbook(
            args.file,
            args.dept
        )

        department_id = load(
            parsed,
            args.audit_year
        )

        print(
            "Loaded department ID:",
            department_id
        )

    elif args.cmd == "demo":
        template = (
            args.template
            or next(
                (
                    str(path)
                    for path in sorted(
                        Path(__file__).resolve().parent.glob("*.xls")
                    )
                ),
                None
            )
        )

        if not template or not Path(template).exists():
            sys.exit(
                "Template not found. Put the IQAC .xls in this folder "
                "or run:\n"
                '  python ingest.py demo --template '
                '"C:\\path\\to\\IQAC_AUDIT.xls"'
            )

        demo(template)
