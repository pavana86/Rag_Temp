"""Load IQAC audit workbooks (.xls, one per department) into SQLite.

Usage:
  python ingest.py init                                  # create empty DB from schema.sql
  python ingest.py load FILE.xls --dept "CSE" --audit-year 2025-26
  python ingest.py demo                                  # synthetic data to try the agent
"""
import argparse, random, re, sqlite3, sys, warnings
from pathlib import Path
import pandas as pd

warnings.filterwarnings("ignore", message=".*xlrd.*")   # pandas 3+/4 deprecation noise; xlrd still reads .xls
DB = Path(__file__).with_name("iqac.db")
NUM = r"(-?\d[\d,]*(?:\.\d+)?)"

# ---------- metric extraction: "FDP: 12  NPTEL: 5" / "Professors: R: 5 A: 4" ----------
def extract_metrics(text):
    """Return [(metric, value)] from a free-text quantitative cell."""
    if not isinstance(text, str):
        return []
    out, prefix = [], None
    for m in re.finditer(r"([A-Za-z][A-Za-z .&/()\-]*?)\s*:\s*(?:Rs\.?|₹|INR)?\s*" + NUM + r"?", text):
        label = re.sub(r"^[a-z]\.\s+", "", m.group(1).strip())      # drop "a. " bullets
        val = m.group(2)
        if val is None:
            prefix = label                                           # e.g. 'Professors' before R:/A:
        else:
            out.append((f"{prefix}/{label}" if prefix and len(label) <= 2 else label,
                        float(val.replace(",", ""))))
            if len(label) > 2:
                prefix = None
    return out

def cell(df, r, c):
    try:
        v = df.iat[r, c]
    except IndexError:
        return None
    if pd.isna(v):
        return None
    return str(v).strip().replace("\xa0", " ") or None

def first_num(s):
    m = re.search(NUM, s or "")
    return float(m.group(1).replace(",", "")) if m else None

# ---------- parsing ----------
def parse_workbook(path, dept=None):
    xl = pd.ExcelFile(path, engine="xlrd" if str(path).lower().endswith(".xls") else "openpyxl")
    main = pd.read_excel(xl, sheet_name=xl.sheet_names[0], header=None)
    out = {"dept": dept, "basic": {}, "students": [], "admissions": [], "sections": [],
           "params": [], "pass": [], "best": [], "summary": {}, "placement": []}

    # department name ("Name of the Department:  <value>")
    for r in range(len(main)):
        t = cell(main, r, 1)
        if t and t.lower().startswith("name of the department"):
            val = t.split(":", 1)[1].strip() if ":" in t else ""
            val = val or cell(main, r, 2) or cell(main, r, 3) or ""
            out["dept"] = dept or val or Path(path).stem
    out["dept"] = out["dept"] or Path(path).stem

    section_no = None
    for r in range(len(main)):
        label = cell(main, r, 1) or ""
        c0 = cell(main, r, 0) or ""
        # basic information block
        simple = {"name of hod": "hod_name", "number of faculty": "faculty_count",
                  "programmes offered": "programmes_offered", "year of establishment": "established_year",
                  "current accreditation": "accreditation"}
        for k, f in simple.items():
            if label.lower().startswith(k):
                out["basic"][f] = cell(main, r, 2) or cell(main, r, 3)
        if label.lower().startswith("number of non teaching"):
            for c in (3, 4):
                t = cell(main, r, c) or ""
                if t.lower().startswith("technical"): out["basic"]["technical_staff"] = first_num(t)
                if t.lower().startswith("supp"): out["basic"]["supporting_staff"] = first_num(t)
        if label.lower().startswith("number of students"):          # years in row r, 'UG: n PG: n' in r+1
            for c in range(3, 7):
                ay = re.search(r"(\d{4})\s*-\s*(\d{2,4})", cell(main, r, c) or "")
                vals = cell(main, r + 1, c) or ""
                if ay:
                    ay = f"{ay.group(1)}-{ay.group(2)[-2:]}"
                    for lv in ("UG", "PG"):
                        m = re.search(lv + r":\s*" + NUM, vals)
                        if m: out["students"].append((ay, lv, int(float(m.group(1).replace(',', '')))))
        if label.lower().startswith("admission"):
            ay = re.search(r"(\d{4}-\d{2})", label)
            ay = ay.group(1) if ay else None
            # ASSUMPTION: template repeats 'Sanctioned/Actual' twice -> first pair UG, second pair PG;
            # values sit on the next row. Verify against a filled workbook.
            for lv, (cs, ca) in (("UG", (3, 4)), ("PG", (5, 6))):
                s, a = first_num(cell(main, r + 1, cs)), first_num(cell(main, r + 1, ca))
                if s is not None or a is not None:
                    out["admissions"].append((ay, lv, s, a))

        # section header, e.g. "1.   Curriculum" (next-ish row is the 'SL. No' header)
        m = re.match(r"^(\d+)\.\s*(.+)$", label)
        if m and (cell(main, r + 1, 0) or "").lower().startswith("sl"):
            section_no = int(m.group(1)); out["sections"].append((section_no, m.group(2).strip()))
            continue
        if label.lower().startswith("best practices") or c0.lower().startswith("best practices"):
            section_no = "BP"; continue
        if label.lower().startswith("department action taken report"):
            out["summary"]["previous_atr_available"] = label; section_no = None; continue
        if label.lower().startswith("observations"):
            section_no = None; continue

        if section_no == "BP" and c0.isdigit():
            out["best"].append((int(c0), cell(main, r, 1)))
        elif isinstance(section_no, int) and c0.isdigit():
            quant_cells = [cell(main, r, c) for c in (2, 3, 4, 5)]
            wide = any(q and ":" in q for q in quant_cells[2:])       # row uses cols 2-5 for numbers (e.g. adequacy)
            quant = " ".join(q for q in (quant_cells if wide else quant_cells[:1]) if q)
            avail = None if wide else cell(main, r, 4)
            avail = {"y": "Y", "yes": "Y", "n": "N", "no": "N", "partial": "Partial"}.get((avail or "").lower())
            if quant and not re.search(r"\d", quant):                  # template prompt only ("FDP:  NPTEL:") -> unanswered
                quant = None
            out["params"].append(dict(section_no=section_no, sl_no=int(c0), text=label, quant=quant or None,
                                      details=None if wide or (cell(main, r, 3) or "").lower().startswith("ug - pass") else cell(main, r, 3),
                                      available=avail, remarks=cell(main, r, 6),
                                      link=None if wide or re.match(r"(?i)(ug|pg) - pass", cell(main, r, 5) or "") else cell(main, r, 5)))
        elif section_no == 5 and not c0.strip() and cell(main, r, 3) in ("I","II","III","IV","V","VI","VII/VIII","VIII"):
            sem = cell(main, r, 3)                                    # UG label col3 -> value col4; PG 'I: 85' in col5
            ug = first_num(cell(main, r, 4)); pg = first_num((cell(main, r, 5) or "").split(":")[-1])
            if ug is not None: out["pass"].append(("UG", sem, ug))
            if pg is not None: out["pass"].append(("PG", sem, pg))

    # Placement sheet: UG block cols 1-8, PG block cols 10-17
    if "Placement - Trend" in xl.sheet_names:
        pl = pd.read_excel(xl, sheet_name="Placement - Trend", header=None)
        for r in range(len(pl)):
            for lv, c0_ in (("UG", 1), ("PG", 10)):
                ay = cell(pl, r, c0_)
                if ay and re.match(r"\d{4}-\d{2}", ay):
                    v = [first_num(cell(pl, r, c0_ + k)) for k in range(1, 8)]
                    if any(x is not None for x in v):
                        out["placement"].append((ay, lv, *v))
    return out

# ---------- loading ----------
def connect(path=None):
    con = sqlite3.connect(path or DB); con.execute("PRAGMA foreign_keys=ON"); return con

def init_db(path=None):
    p = Path(path or DB)
    if p.exists(): p.unlink()
    con = connect(p); con.executescript(Path(__file__).with_name("schema.sql").read_text()); con.commit(); con.close()

def load(parsed, audit_year, path=None):
    con = connect(path); cur = con.cursor()
    b = parsed["basic"]
    cur.execute("INSERT OR IGNORE INTO departments(name) VALUES (?)", (parsed["dept"],))
    dept_id = cur.execute("SELECT dept_id FROM departments WHERE name=?", (parsed["dept"],)).fetchone()[0]
    cur.execute("""UPDATE departments SET hod_name=?, faculty_count=?, technical_staff=?, supporting_staff=?,
                   programmes_offered=?, established_year=?, accreditation=? WHERE dept_id=?""",
                (b.get("hod_name"), first_num(str(b.get("faculty_count") or "")), b.get("technical_staff"),
                 b.get("supporting_staff"), b.get("programmes_offered"),
                 first_num(str(b.get("established_year") or "")), b.get("accreditation"), dept_id))
    for no, title in parsed["sections"]:
        cur.execute("INSERT OR IGNORE INTO audit_sections VALUES (?,?)", (no, title))
    for p in parsed["params"]:
        cur.execute("INSERT OR IGNORE INTO audit_parameters(section_no,sl_no,parameter_text) VALUES (?,?,?)",
                    (p["section_no"], p["sl_no"], p["text"]))
        pid = cur.execute("SELECT param_id FROM audit_parameters WHERE section_no=? AND sl_no=?",
                          (p["section_no"], p["sl_no"])).fetchone()[0]
        if any(p[k] for k in ("quant", "details", "available", "link", "remarks")):     # skip blank rows
            cur.execute("INSERT OR REPLACE INTO audit_responses VALUES (?,?,?,?,?,?,?,?)",
                        (dept_id, audit_year, pid, p["quant"], p["details"], p["available"], p["link"], p["remarks"]))
            cur.execute("DELETE FROM response_metrics WHERE dept_id=? AND audit_year=? AND param_id=?",
                        (dept_id, audit_year, pid))
            for m, v in extract_metrics(p["quant"]):
                cur.execute("INSERT INTO response_metrics VALUES (?,?,?,?,?)", (dept_id, audit_year, pid, m, v))
    for ay, lv, n in parsed["students"]:
        cur.execute("INSERT OR REPLACE INTO student_counts VALUES (?,?,?,?)", (dept_id, ay, lv, n))
    for ay, lv, s, a in parsed["admissions"]:
        cur.execute("INSERT OR REPLACE INTO admissions VALUES (?,?,?,?,?)", (dept_id, ay or audit_year, lv, s, a))
    cur.execute("DELETE FROM result_pass_pct WHERE dept_id=? AND audit_year=?", (dept_id, audit_year))
    for lv, sem, v in parsed["pass"]:
        cur.execute("INSERT INTO result_pass_pct VALUES (?,?,?,?,?)", (dept_id, audit_year, lv, sem, v))
    for ay, lv, tot, elig, plc, pct, comp, hi, avg in parsed["placement"]:
        cur.execute("INSERT OR REPLACE INTO placement_summary VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (dept_id, ay, lv, tot, elig, plc, pct, comp, hi, avg))
    cur.execute("DELETE FROM best_practices WHERE dept_id=? AND audit_year=?", (dept_id, audit_year))
    for n, d in parsed["best"]:
        if d: cur.execute("INSERT INTO best_practices VALUES (?,?,?,?)", (dept_id, audit_year, n, d))
    con.commit(); con.close()
    return dept_id

# ---------- synthetic demo data (NOT real) ----------
def demo(template):
    """Reuses the real template's parameter list; fills 3 fake departments so you can test the agent."""
    random.seed(7)
    base = parse_workbook(template, dept="_tmp")
    init_db()
    for dept in ("CSE", "ISE", "ECE"):
        parsed = dict(base, dept=dept)
        parsed["basic"] = dict(hod_name=f"Dr. {dept} HOD", faculty_count=random.randint(30, 60),
                               technical_staff=random.randint(5, 12), supporting_staff=random.randint(3, 9),
                               established_year=random.randint(1995, 2012), accreditation="NBA (UG)")
        parsed["students"] = [(ay, lv, random.randint(300, 700) if lv == "UG" else random.randint(20, 60))
                              for ay in ("2023-24", "2024-25", "2025-26") for lv in ("UG", "PG")]
        parsed["admissions"] = [("2025-26", "UG", 180, random.randint(150, 180)), ("2025-26", "PG", 24, random.randint(10, 24))]
        parsed["placement"] = []
        for ay in ("2022-23", "2023-24", "2024-25"):
            elig = random.randint(120, 170); plc = random.randint(80, elig)
            parsed["placement"].append((ay, "UG", elig + 10, elig, plc, round(100 * plc / elig, 1),
                                        random.randint(40, 90), round(random.uniform(12, 40), 1), round(random.uniform(4, 8), 1)))
        parsed["pass"] = [("UG", s, round(random.uniform(70, 98), 1)) for s in ("I", "II", "III", "IV", "V", "VI")]
        ps = []
        qty = {("2", 1): "Professors: %d Associate Professors: %d Assistant Professors: %d",
               ("2", 5): "FDP: %d NPTEL: %d", ("4", 1): "Allocated: Rs. %d Sanctioned: Rs. %d Expenditure: Rs. %d"}
        for p in base["params"]:
            q = dict(p)
            key = (p["section_no"], p["sl_no"])
            if key == (2, 1): q["quant"] = "Professors: %d Associate Professors: %d Assistant Professors: %d" % (random.randint(3, 9), random.randint(6, 14), random.randint(15, 35))
            elif key == (2, 3): q["quant"] = "Professors: R: 8 A: %d Associate Professors: R: 14 A: %d Assistant Professors: R: 32 A: %d TOTAL: R: 54 A: %d" % ((a := random.randint(5, 8)), (b := random.randint(9, 14)), (c := random.randint(20, 32)), a + b + c)
            elif key == (2, 5): q["quant"] = "FDP: %d NPTEL: %d" % (random.randint(5, 40), random.randint(2, 25))
            elif key == (4, 1): q["quant"] = "Allocated: Rs. %d Sanctioned: Rs. %d Expenditure: Rs. %d" % ((a := random.randint(20, 60) * 100000), int(a * .9), int(a * .8))
            elif key == (9, 1): q["quant"] = "Total: %d" % random.randint(10, 80)
            elif key == (3, 1): q["quant"] = "Class rooms: %d Labs: %d" % (random.randint(10, 25), random.randint(8, 20))
            if q["quant"]: q["available"] = random.choice(["Y", "Y", "Partial"]); q["details"] = "Synthetic demo data"
            ps.append(q)
        parsed["params"] = ps
        parsed["best"] = [(1, "Synthetic best practice"), (2, "Synthetic mentoring programme")]
        load(parsed, "2025-26")
    print("Demo DB created with CSE, ISE, ECE (synthetic).")

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("init")
    l = sp.add_parser("load"); l.add_argument("file"); l.add_argument("--dept"); l.add_argument("--audit-year", default="2025-26")
    d = sp.add_parser("demo"); d.add_argument("--template", help="path to the blank IQAC .xls (default: first .xls next to this script)")
    a = ap.parse_args()
    if a.cmd == "init": init_db()
    elif a.cmd == "load":
        if not DB.exists(): init_db()
        print("loaded dept_id", load(parse_workbook(a.file, a.dept), a.audit_year))
    else:
        tpl = a.template or next((str(p) for p in sorted(Path(__file__).parent.glob("*.xls"))), None)
        if not tpl or not Path(tpl).exists():
            sys.exit("Template not found. Put the IQAC .xls in this folder or run:\n"
                     '  python ingest.py demo --template "C:\\path\\to\\IQAC_AUDIT....xls"')
        demo(tpl)
