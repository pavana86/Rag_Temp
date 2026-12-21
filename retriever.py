
"""Tiny dependency-free BM25 retriever."""
import math
import re
import sqlite3
from collections import Counter
from pathlib import Path

import yaml

HERE = Path(__file__).parent


def tok(s):
    return re.findall(r"[a-z0-9]+", s.lower())


class BM25:

    def __init__(self, docs, k1=1.5, b=0.75):
        self.docs = docs
        self.k1 = k1
        self.b = b

        self.toks = [
            tok(d["text"])
            for d in docs
        ]

        self.avg = (
            sum(map(len, self.toks))
            / max(len(self.toks), 1)
        )

        self.df = Counter(
            t
            for ts in self.toks
            for t in set(ts)
        )

    def search(self, q, k=5):

        qs = tok(q)
        n = len(self.docs)
        scored = []

        for i, ts in enumerate(self.toks):

            tf = Counter(ts)
            score = 0.0

            for t in qs:

                if t in tf:

                    idf = math.log(
                        1
                        + (n - self.df[t] + 0.5)
                        / (self.df[t] + 0.5)
                    )

                    score += (
                        idf
                        * tf[t]
                        * (self.k1 + 1)
                        / (
                            tf[t]
                            + self.k1
                            * (
                                1 - self.b
                                + self.b * len(ts) / self.avg
                            )
                        )
                    )

            if score > 0:
                scored.append((score, i))

        return [
            self.docs[i]
            for _, i in sorted(
                scored,
                reverse=True
            )[:k]
        ]


class SchemaRAG:

    def __init__(self, db_path):

        db_file = Path(db_path).expanduser().resolve()
        db_uri = db_file.as_uri() + "?mode=ro"

        # Local connection: never store it on self.
        con = sqlite3.connect(
            db_uri,
            uri=True,
            timeout=10
        )

        try:

            cfg = yaml.safe_load(
                (HERE / "semantic_layer.yaml").read_text()
            )

            self.glossary = cfg["glossary"]
            self.table_desc = cfg["tables"]

            docs = []

            for t, desc in cfg["tables"].items():

                cols = [
                    f"{r[1]} {r[2]}"
                    for r in con.execute(
                        f"PRAGMA table_info({t})"
                    )
                ]

                docs.append({
                    "kind": "table",
                    "name": t,
                    "text": f"{t} {desc} {' '.join(cols)}",
                    "show": (
                        f"TABLE {t}: {desc}\n"
                        f"  columns: {', '.join(cols)}"
                    )
                })

            for term, description in self.glossary.items():

                docs.append({
                    "kind": "glossary",
                    "text": f"{term} {description}",
                    "show": (
                        f"GLOSSARY {term}: {description}"
                    )
                })

            for ex in cfg["examples"]:

                docs.append({
                    "kind": "example",
                    "q": ex["q"],
                    "sql": ex["sql"],
                    "text": ex["q"],
                    "show": (
                        f"EXAMPLE Q: {ex['q']}\n"
                        f"  SQL: {ex['sql']}"
                    )
                })

            self.schema_index = BM25(docs)

            rows = con.execute(
                """
                SELECT param_id, section_no, sl_no, parameter_text
                FROM audit_parameters
                """
            ).fetchall()

            self.param_index = BM25([
                {
                    "text": r[3],
                    "row": r
                }
                for r in rows
            ])

            self._compact = self._build_compact(con)

            self._known = {
                n.lower()
                for (n,) in con.execute(
                    """
                    SELECT name
                    FROM sqlite_master
                    WHERE type IN ('table', 'view')
                    """
                )
            }

            self._depts = [
                x[0]
                for x in con.execute(
                    "SELECT name FROM departments ORDER BY name"
                )
            ]

        finally:
            # Closes on both success and initialization failure.
            con.close()

    def search_schema(self, query, k=6):

        hits = self.schema_index.search(query, k)

        return (
            "\n".join(h["show"] for h in hits)
            or "No matches. Try different keywords."
        )

    def lookup_parameters(self, query, k=6):

        hits = self.param_index.search(query, k)

        return [
            {
                "param_id": h["row"][0],
                "section_no": h["row"][1],
                "sl_no": h["row"][2],
                "parameter_text": h["row"][3]
            }
            for h in hits
        ]

    def _build_compact(self, con):
        """Views only (+ departments): the model never needs raw tables or joins."""

        lines = []

        tables = con.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE type='view' OR name='departments'
            ORDER BY type DESC, name
            """
        )

        for (t,) in tables:

            cols = ", ".join(
                r[1]
                for r in con.execute(
                    f"PRAGMA table_info({t})"
                )
                if r[1] != "dept_id"
            )

            hint = (
                self.table_desc.get(t, "")
                if t.startswith("v_")
                else ""
            )

            lines.append(
                f"{t}({cols})"
                + (f"  -- {hint}" if hint else "")
            )

        return "\n".join(lines)

    def compact_schema(self):
        return self._compact

    def known_tables(self):
        return self._known

    def top_examples(self, q, k=3):
        """Closest verified examples, most similar LAST."""

        hits = [
            h
            for h in self.schema_index.search(q, 40)
            if h["kind"] == "example"
        ][:k]

        return "\n".join(
            h["show"]
            for h in reversed(hits)
        )

    def top_glossary(self, q, k=3):

        hits = [
            h
            for h in self.schema_index.search(q, 30)
            if h["kind"] == "glossary"
        ][:k]

        return "\n".join(
            h["show"]
            for h in hits
        )

    def list_departments(self):
        return self._depts
