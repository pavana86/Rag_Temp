```python
"""
Tiny dependency-free BM25 retriever over:
table docs, glossary, few-shot examples, audit parameters.

Thread-safe SQLite access using thread-local connections.
Swap for embeddings (e.g. sentence-transformers + FAISS/pgvector)
once the corpus grows.
"""

import math
import re
import sqlite3
import threading

from collections import Counter
from pathlib import Path

import yaml


HERE = Path(__file__).parent

tok = lambda s: re.findall(r"[a-z0-9]+", s.lower())


class BM25:
    def __init__(self, docs, k1=1.5, b=0.75):
        self.docs = docs
        self.k1 = k1
        self.b = b

        self.toks = [tok(d["text"]) for d in docs]
        self.avg = sum(map(len, self.toks)) / max(len(self.toks), 1)
        self.df = Counter(t for ts in self.toks for t in set(ts))

    def search(self, q, k=5):
        qs, n, scored = tok(q), len(self.docs), []

        for i, ts in enumerate(self.toks):
            tf = Counter(ts)
            s = 0.0

            for t in qs:
                if t in tf:
                    idf = math.log(
                        1 + (n - self.df[t] + .5) /
                        (self.df[t] + .5)
                    )

                    s += (
                        idf * tf[t] * (self.k1 + 1) /
                        (
                            tf[t] +
                            self.k1 * (
                                1 - self.b +
                                self.b * len(ts) / self.avg
                            )
                        )
                    )

            if s > 0:
                scored.append((s, i))

        return [
            self.docs[i]
            for _, i in sorted(scored, reverse=True)[:k]
        ]


class SchemaRAG:

    def __init__(self, db_path):
        # Store DB path instead of sharing a SQLite connection.
        self.db_path = str(db_path)

        # Each thread gets its own SQLite connection.
        self._local = threading.local()

        cfg = yaml.safe_load(
            (HERE / "semantic_layer.yaml").read_text()
        )

        self.glossary = cfg["glossary"]
        self.table_desc = cfg["tables"]

        docs = []

        # Build schema search index.
        for t, desc in cfg["tables"].items():

            cols = [
                f"{r[1]} {r[2]}"
                for r in self.db.execute(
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

        # Add glossary entries.
        for term, d in self.glossary.items():

            docs.append({
                "kind": "glossary",
                "text": f"{term} {d}",
                "show": f"GLOSSARY {term}: {d}"
            })

        # Add verified SQL examples.
        for ex in cfg["examples"]:

            docs.append({
                "kind": "example",
                "text": ex["q"],
                "show": (
                    f"EXAMPLE Q: {ex['q']}\n"
                    f"  SQL: {ex['sql']}"
                )
            })

        self.schema_index = BM25(docs)

        # Build audit parameter index.
        rows = self.db.execute(
            """
            SELECT param_id, section_no, sl_no, parameter_text
            FROM audit_parameters
            """
        ).fetchall()

        self.param_index = BM25([
            {"text": r[3], "row": r}
            for r in rows
        ])

    @property
    def db(self):
        """
        Return a SQLite connection dedicated to the current thread.
        Connections are created lazily and reused within that thread.
        """

        con = getattr(
            self._local,
            "connection",
            None
        )

        if con is None:
            con = sqlite3.connect(
                f"file:{self.db_path}?mode=ro",
                uri=True
            )

            con.execute("PRAGMA query_only=ON")

            self._local.connection = con

        return con

    def search_schema(self, query, k=6):

        hits = self.schema_index.search(query, k)

        return "\n".join(
            h["show"] for h in hits
        ) or "No matches. Try different keywords."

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

    def compact_schema(self):
        """
        Views only (+ departments):
        the model never needs raw tables or joins.
        One short hint per view.
        """

        lines = []

        for (t,) in self.db.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE type='view' OR name='departments'
            ORDER BY type DESC, name
            """
        ):

            cols = ", ".join(
                r[1]
                for r in self.db.execute(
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
                f"{t}({cols})" +
                (f"  -- {hint}" if hint else "")
            )

        return "\n".join(lines)

    def known_tables(self):

        return {
            n.lower()
            for (n,) in self.db.execute(
                """
                SELECT name
                FROM sqlite_master
                WHERE type IN ('table','view')
                """
            )
        }

    def top_examples(self, q, k=3):
        """
        Closest verified examples, most similar LAST
        (nearest the question).
        """

        hits = [
            h
            for h in self.schema_index.search(q, 40)
            if h["kind"] == "example"
        ][:k]

        return "\n".join(
            h["show"] for h in reversed(hits)
        )

    def top_glossary(self, q, k=3):

        return "\n".join(
            h["show"]
            for h in [
                h
                for h in self.schema_index.search(q, 30)
                if h["kind"] == "glossary"
            ][:k]
        )

    def list_departments(self):

        return [
            r[0]
            for r in self.db.execute(
                """
                SELECT name
                FROM departments
                ORDER BY name
                """
            )
        ]
```
