
"""Path-parameterised engine for the hosted app."""

import difflib
import re
import sqlite3
from pathlib import Path

from retriever import SchemaRAG


MAX_ROWS = 200


# ---- SQL execution ----

def run_sql(db_path, sql):
    """
    Execute one read-only SELECT/WITH query.

    Every connection is created and closed inside this function.
    No SQLite connection is shared between Streamlit threads.
    """

    if not isinstance(sql, str) or not sql.strip():

        return {
            "error": "Please enter a SQL query."
        }

    s = sql.strip()

    # Allow one optional trailing semicolon.
    if s.endswith(";"):
        s = s[:-1].rstrip()

    # Reject non-read queries and multiple statements.
    if (
        not re.match(r"(?is)^\s*(select|with)\b", s)
        or ";" in s
    ):

        return {
            "error": "Only a single SELECT/WITH statement is allowed."
        }

    con = None

    try:

        db_file = Path(db_path).expanduser().resolve()

        db_uri = db_file.as_uri() + "?mode=ro"

        con = sqlite3.connect(
            db_uri,
            uri=True,
            timeout=10
        )

        con.execute("PRAGMA query_only=ON")

        cur = con.execute(s)

        if cur.description is None:

            return {
                "error": "The SQL statement did not return a result set."
            }

        cols = [
            c[0]
            for c in cur.description
        ]

        rows = cur.fetchmany(MAX_ROWS + 1)

        return {
            "columns": cols,
            "rows": rows[:MAX_ROWS],
            "truncated": len(rows) > MAX_ROWS
        }

    except Exception as e:

        return {
            "error": str(e)
        }

    finally:

        if con is not None:
            con.close()


# ---- SQL extraction ----

def extract_sql(text):

    if not isinstance(text, str):
        return ""

    m = re.search(
        r"```(?:sql)?\s*(.*?)(?:```|$)",
        text,
        re.S | re.I
    )

    return (
        m.group(1) if m else text
    ).strip().rstrip(";").strip()


# ---- tokenisation ----

def tok(s):

    return re.findall(
        r"[a-z0-9]+",
        str(s).lower()
    )


# ---- SQL agent ----

class SqlAgent:

    def __init__(self, db_path):

        self.db_path = str(
            Path(db_path).expanduser().resolve()
        )

        # SchemaRAG must load and close its own connection.
        # The agent stores only in-memory retrieval data.
        self.rag = SchemaRAG(self.db_path)

    # ---- prompt construction ----

    def build_prompt(self, q):

        rag = self.rag

        params = "; ".join(
            f"{p['section_no']}.{p['sl_no']} "
            f"{p['parameter_text'][:70]}"
            for p in rag.lookup_parameters(q, 2)
        )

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

    # ---- repair table names ----

    def repair_sql(self, sql):

        known = (
            self.rag.known_tables()
            |
            {
                c.lower()
                for c in re.findall(
                    r"(?i)\b(\w+)\s+AS\s*\(",
                    sql
                )
            }
        )

        def fix(m):

            n = m.group(2)

            if n.lower() in known:
                return m.group(0)

            candidates = (
                difflib.get_close_matches(
                    "v_" + n.lower(),
                    known,
                    1,
                    0.8
                )
                or difflib.get_close_matches(
                    n.lower(),
                    known,
                    1,
                    0.8
                )
            )

            return (
                f"{m.group(1)} {candidates[0]}"
                if candidates
                else m.group(0)
            )

        return re.sub(
            r"(?i)\b(from|join)\s+([A-Za-z_]\w*)",
            fix,
            sql
        )

    # ---- AI SQL generation ----

    def generate_sql(self, question, chat, retries=2):
        """
        chat(messages) -> str.

        Returns:
            sql, result, number_of_model_calls
        """

        msgs = [
            {
                "role": "user",
                "content": self.build_prompt(question)
            }
        ]

        calls = 0

        sql = ""

        res = {
            "error": "The model did not return SQL."
        }

        for _ in range(retries + 1):

            sql = self.repair_sql(
                extract_sql(
                    chat(msgs)
                )
            )

            calls += 1

            res = run_sql(
                self.db_path,
                sql
            )

            if (
                "error" not in res
                and res["rows"]
            ):
                break

            why = res.get("error") or (
                "Zero rows returned; check year format, "
                "department names and column names."
            )

            msgs += [
                {
                    "role": "assistant",
                    "content": f"```sql\n{sql}\n```"
                },
                {
                    "role": "user",
                    "content": (
                        f"Failed: {why}\n"
                        "Return a corrected query in a ```sql block."
                    )
                }
            ]

        return sql, res, calls

    # ---- offline mode ----

    def offline(self, question):
        """
        Closest solved example + department/year/level slot filling.

        Invalid or incomplete example records are ignored.
        """

        qt = set(tok(question))

        best = None
        score = 0.0

        for h in self.rag.schema_index.docs:

            if not isinstance(h, dict):
                continue

            if h.get("kind") != "example":
                continue

            example_question = h.get("q")
            example_sql = h.get("sql")

            # Skip malformed examples.
            if (
                not isinstance(example_question, str)
                or not example_question.strip()
            ):
                continue

            if (
                not isinstance(example_sql, str)
                or not example_sql.strip()
            ):
                continue

            et = tok(example_question)

            if not et:
                continue

            sc = sum(
                t in qt
                for t in et
            ) / (
                (len(et) * len(qt)) ** 0.5 or 1
            )

            if sc > score:

                best = h
                score = sc

        if not best or score < 0.3:

            return None, None

        sql = best["sql"]

        # ---- department filter ----

        department = next(
            (
                x
                for x in self.rag.list_departments()
                if re.search(
                    r"\b" + re.escape(x) + r"\b",
                    question,
                    re.I
                )
            ),
            None
        )

        if department:

            sql = re.sub(
                r"(?i)department\s*=\s*'[^']*'",
                lambda _: (
                    "department='"
                    + department.replace("'", "''")
                    + "'"
                ),
                sql
            )

        # ---- academic year filter ----

        year = re.search(
            r"\b20\d\d-\d\d\b",
            question
        )

        if year:

            sql = re.sub(
                r"(?i)(academic_year|audit_year)\s*=\s*'\d{4}-\d{2}'",
                lambda m: (
                    f"{m.group(1)}='{year.group(0)}'"
                ),
                sql
            )

        # ---- PG filter ----

        if (
            re.search(r"\bpg\b", question, re.I)
            and not re.search(r"\bug\b", question, re.I)
        ):

            sql = re.sub(
                r"(?i)level\s*=\s*'UG'",
                "level='PG'",
                sql
            )

        return sql, best["q"]
