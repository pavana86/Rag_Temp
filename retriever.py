"""Tiny dependency-free BM25 retriever over table docs, glossary,
few-shot examples, and audit parameters.

SQLite connections are created separately for each thread. A connection
is never shared between threads.
"""

import math
import re
import sqlite3
import threading
from collections import Counter
from pathlib import Path

import yaml


HERE = Path(__file__).parent


def tok(s):
    return re.findall(r"[a-z0-9]+", s.lower())


def readonly_uri(db_path):
    """Return a SQLite read-only file URI for the database path."""
    return f"{Path(db_path).resolve().as_uri()}?mode=ro"


class BM25:
    def __init__(self, docs, k1=1.5, b=0.75):
        self.docs = docs
        self.k1 = k1
        self.b = b
        self.toks = [tok(d["text"]) for d in docs]
        self.avg = sum(map(len, self.toks)) / max(len(self.toks), 1)
        self.df = Counter(t for ts in self.toks for t in set(ts))

    def search(self, q, k=5):
        qs = tok(q)
        n = len(self.docs)
        scored = []

        for i, ts in enumerate(self.toks):
            tf = Counter(ts)
            score = 0.0

            for term in qs:
                if term in tf:
                    idf = math.log(
                        1 + (n - self.df[term] + 0.5) /
                        (self.df[term] + 0.5)
                    )
                    score += (
                        idf * tf[term] * (self.k1 + 1) /
                        (
                            tf[term] +
                            self.k1 * (
                                1 - self.b +
                                self.b * len(ts) / self.avg
                            )
                        )
                    )

            if score > 0:
                scored.append((score, i))

        return [
            self.docs[i]
            for _, i in sorted(scored, reverse=True)[:k]
        ]


class SchemaRAG:
    def __init__(self, db_path):
        self.db_path = Path(db_path).resolve()
        self._local = threading.local()

        cfg_path = HERE / "semantic_layer.yaml"
        cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))

        self.glossary = cfg["glossary"]
        self.table_desc = cfg["tables"]

        # Build the schema index using the connection belonging to the
        # thread that constructs this object.
        docs = []

        for table, desc in cfg["tables"].items():
            cols = [
                f"{row[1]} {row[2]}"
                for row in self.db.execute(
                    f"PRAGMA table_info({table})"
                )
            ]

            docs.append({
                "kind": "table",
                "name": table,
                "text": f"{table} {desc} {' '.join(cols)}",
                "show": (
                    f"TABLE {table}: {desc}\n"
                    f"  columns: {', '.join(cols)}"
                ),
            })

        for term, description in self.glossary.items():
            docs.append({
                "kind": "glossary",
                "text": f"{term} {description}",
                "show": f"GLOSSARY {term}: {description}",
            })

        for example in cfg["examples"]:
            docs.append({
                "kind": "example",
                "text": example["q"],
                "show": (
                    f"EXAMPLE Q: {example['q']}\n"
                    f"  SQL: {example['sql']}"
                ),
            })

        self.schema_index = BM25(docs)

        rows = self.db.execute(
            """
            SELECT param_id, section_no, sl_no, parameter_text
            FROM audit_parameters
            """
        ).fetchall()

        self.param_index = BM25([
            {"text": row[3], "row": row}
            for row in rows
        ])

    @property
    def db(self):
        """Get the current thread's SQLite connection."""
        con = getattr(self._local, "connection", None)

        if con is None:
            con = sqlite3.connect(
                readonly_uri(self.db_path),
                uri=True,
                timeout=30,
            )
            con.execute("PRAGMA query_only=ON")
            self._local.connection = con

        return con

    def close_thread_connection(self):
        """Close the SQLite connection belonging to the current thread."""
        con = getattr(self._local, "connection", None)

        if con is not None:
            con.close()
            del self._local.connection

    def search_schema(self, query, k=6):
        hits = self.schema_index.search(query, k)

        return (
            "\n".join(hit["show"] for hit in hits)
            or "No matches. Try different keywords."
        )

    def lookup_parameters(self, query, k=6):
        hits = self.param_index.search(query, k)

        return [
            {
                "param_id": hit["row"][0],
                "section_no": hit["row"][1],
                "sl_no": hit["row"][2],
                "parameter_text": hit["row"][3],
            }
            for hit in hits
        ]

    def compact_schema(self):
        """Return views and departments, with a short hint per view."""
        lines = []

        objects = self.db.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE type='view' OR name='departments'
            ORDER BY type DESC, name
            """
        ).fetchall()

        for (table,) in objects:
            cols = ", ".join(
                row[1]
                for row in self.db.execute(
                    f"PRAGMA table_info({table})"
                )
                if row[1] != "dept_id"
            )

            hint = (
                self.table_desc.get(table, "")
                if table.startswith("v_")
                else ""
            )

            line = f"{table}({cols})"

            if hint:
                line += f"  -- {hint}"

            lines.append(line)

        return "\n".join(lines)

    def known_tables(self):
        rows = self.db.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE type IN ('table', 'view')
            """
        ).fetchall()

        return {name.lower() for (name,) in rows}

    def top_examples(self, query, k=3):
        """Return closest verified examples, most similar last."""
        hits = [
            hit
            for hit in self.schema_index.search(query, 40)
            if hit["kind"] == "example"
        ][:k]

        return "\n".join(
            hit["show"] for hit in reversed(hits)
        )

    def top_glossary(self, query, k=3):
        hits = [
            hit
            for hit in self.schema_index.search(query, 30)
            if hit["kind"] == "glossary"
        ][:k]

        return "\n".join(hit["show"] for hit in hits)

    def list_departments(self):
        rows = self.db.execute(
            "SELECT name FROM departments ORDER BY name"
        ).fetchall()

        return [row[0] for row in rows]
