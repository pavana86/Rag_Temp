"""Path-parameterised engine for the hosted app (no module-level state, safe for many sessions)."""
import difflib, json, re, sqlite3
from pathlib import Path
from retriever import SchemaRAG

MAX_ROWS = 200

def run_sql(db_path, sql):
    s = sql.strip().rstrip(";")
    if not re.match(r"(?is)^\s*(select|with)\b", s) or ";" in s:
        return {"error": "Only a single SELECT/WITH statement is allowed."}
    try:
        con = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)   # read-only
        con.execute("PRAGMA query_only=ON")
        cur = con.execute(s); cols = [c[0] for c in cur.description]
        rows = cur.fetchmany(MAX_ROWS + 1); con.close()
        return {"columns": cols, "rows": rows[:MAX_ROWS], "truncated": len(rows) > MAX_ROWS}
    except Exception as e:
        return {"error": str(e)}

def extract_sql(text):
    m = re.search(r"```(?:sql)?\s*(.*?)(?:```|$)", text, re.S | re.I)
    return (m.group(1) if m else text).strip().rstrip(";")

tok = lambda s: re.findall(r"[a-z0-9]+", s.lower())

class SqlAgent:
    def __init__(self, db_path):
        self.db_path = str(db_path); self.rag = SchemaRAG(self.db_path)

    def build_prompt(self, q):
        rag = self.rag
        params = "; ".join(f"{p['section_no']}.{p['sl_no']} {p['parameter_text'][:70]}" for p in rag.lookup_parameters(q, 2))
        return f"""SQLite database of college IQAC audit data. Output ONE SELECT in a ```sql block. No explanation.
Rules: use ONLY the views below and NEVER join - every view already has a `department` column. Years look like '2025-26'. Levels are 'UG'/'PG'. Departments: {', '.join(rag.list_departments())}.
Views:
{rag.compact_schema()}
Terms: {rag.top_glossary(q, 2).replace(chr(10), ' | ') or '-'}
Solved examples:
{rag.top_examples(q)}
Related audit parameters (for v_responses/v_metrics): {params}

Question: {q}
```sql
"""

    def repair_sql(self, sql):
        known = self.rag.known_tables() | {c.lower() for c in re.findall(r"(?i)\b(\w+)\s+AS\s*\(", sql)}
        def fix(m):
            n = m.group(2)
            if n.lower() in known: return m.group(0)
            c = difflib.get_close_matches("v_" + n.lower(), known, 1, 0.8) or difflib.get_close_matches(n.lower(), known, 1, 0.8)
            return f"{m.group(1)} {c[0]}" if c else m.group(0)
        return re.sub(r"(?i)\b(from|join)\s+([A-Za-z_]\w*)", fix, sql)

    def generate_sql(self, question, chat, retries=2):
        """chat(messages) -> str. Returns (sql, result, n_llm_calls)."""
        msgs, calls = [{"role": "user", "content": self.build_prompt(question)}], 0
        for _ in range(retries + 1):
            sql = self.repair_sql(extract_sql(chat(msgs))); calls += 1
            res = run_sql(self.db_path, sql)
            if "error" not in res and res["rows"]: break
            why = res.get("error") or "Zero rows returned; check year format, department names and column names."
            msgs += [{"role": "assistant", "content": f"```sql\n{sql}\n```"},
                     {"role": "user", "content": f"Failed: {why}\nReturn a corrected query in a ```sql block."}]
        return sql, res, calls

    def offline(self, question):
        """No-LLM fallback: closest solved example + department/year/level slot filling. Returns (sql, matched_q) or (None, None)."""
        qt, best, score = set(tok(question)), None, 0.0
        for h in self.rag.schema_index.docs:
            if h["kind"] != "example": continue
            et = tok(h["q"]); sc = sum(t in qt for t in et) / ((len(et) * len(qt)) ** .5 or 1)
            if sc > score: best, score = h, sc
        if not best or score < 0.3: return None, None
        sql = best["sql"]
        d = next((x for x in self.rag.list_departments() if re.search(r"\b" + re.escape(x) + r"\b", question, re.I)), None)
        if d: sql = re.sub(r"(?i)department\s*=\s*'[^']*'", f"department='{d}'", sql)
        y = re.search(r"\b20\d\d-\d\d\b", question)
        if y: sql = re.sub(r"(?i)(academic_year|audit_year)\s*=\s*'\d{4}-\d{2}'", lambda m: f"{m.group(1)}='{y.group(0)}'", sql)
        if re.search(r"\bpg\b", question, re.I) and not re.search(r"\bug\b", question, re.I):
            sql = re.sub(r"(?i)level\s*=\s*'UG'", "level='PG'", sql)
        return sql, best["q"]
