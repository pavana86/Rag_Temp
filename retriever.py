
"""Tiny dependency-free BM25 retriever and SQLite-backed schema index."""

import math
import re
import sqlite3
from collections import Counter
from pathlib import Path

import yaml


HERE = Path(__file__).resolve().parent


def tok(s):
    """Convert text into lowercase alphanumeric tokens."""
    if not isinstance(s, str):
        return []
    return re.findall(r"[a-z0-9]+", s.lower())


def quote_identifier(value):
    """Safely quote a SQLite identifier."""
    return '"' + str(value).replace('"', '""') + '"'


class BM25:
    def __init__(self, docs, k1=1.5, b=0.75):
        self.docs = docs
        self.k1 = k1
        self.b = b

        self.toks = [
            tok(d.get("text", ""))
            for d in docs
        ]

        self.avg = (
            sum(map(len, self.toks)) / len(self.toks)
            if self.toks else 0.0
        )

        self.df = Counter(
            term
            for terms in self.toks
            for term in set(terms)
        )

    def search(self, query, k=5):
        if not self.docs or k <= 0:
            return []

        query_tokens = tok(query)

        if not query_tokens:
            return []

        n = len(self.docs)
        scored = []

        for index, terms in enumerate(self.toks):
            if not terms:
                continue

            term_frequency = Counter(terms)
            score = 0.0

            for term in query_tokens:
                frequency = term_frequency.get(term, 0)

                if not frequency:
                    continue

                idf = math.log(
                    1.0
                    + (n - self.df[term] + 0.5)
                    / (self.df[term] + 0.5)
                )

                length_norm = (
                    1 - self.b
                    + self.b * len(terms) / self.avg
                    if self.avg > 0 else 1.0
                )

                score += (
                    idf
                    * frequency
                    * (self.k1 + 1)
                    / (
                        frequency
                        + self.k1 * length_norm
                    )
                )

            if score > 0:
                scored.append((score, index))

        scored.sort(key=lambda item: item[0], reverse=True)

        return [
            self.docs[index]
            for _, index in scored[:k]
        ]


class SchemaRAG:
    """
    Builds an in-memory search index from the database and semantic layer.

    Important:
    - SQLite connections are created only during initialization.
    - The connection is never stored on self.
    - All later search methods use in-memory data only.
    """

    def __init__(self, db_path):
        db_file = Path(db_path).expanduser().resolve()

        if not db_file.exists():
            raise FileNotFoundError(
                f"Database file not found: {db_file}"
            )

        db_uri = db_file.as_uri() + "?mode=ro"

        con = sqlite3.connect(
            db_uri,
            uri=True,
            timeout=10
        )

        try:
            con.execute("PRAGMA query_only = ON")

            config_path = HERE / "semantic_layer.yaml"

            if not config_path.exists():
                raise FileNotFoundError(
                    f"Semantic layer file not found: {config_path}"
                )

            cfg = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}

            self.glossary = cfg.get("glossary", {}) or {}
            self.table_desc = cfg.get("tables", {}) or {}

            docs = []

            # Table documentation and actual database columns.
            for table_name, description in self.table_desc.items():
                quoted_table = quote_identifier(table_name)

                columns = [
                    f"{row[1]} {row[2]}"
                    for row in con.execute(
                        f"PRAGMA table_info({quoted_table})"
                    )
                ]

                docs.append({
                    "kind": "table",
                    "name": table_name,
                    "text": (
                        f"{table_name} {description} "
                        f"{' '.join(columns)}"
                    ),
                    "show": (
                        f"TABLE {table_name}: {description}\n"
                        f"  columns: {', '.join(columns)}"
                    )
                })

            # Glossary documents.
            for term, description in self.glossary.items():
                docs.append({
                    "kind": "glossary",
                    "text": f"{term} {description}",
                    "show": f"GLOSSARY {term}: {description}"
                })

            # Verified example queries.
            for example in cfg.get("examples", []) or []:
                if not isinstance(example, dict):
                    continue

                question = example.get("q")
                sql = example.get("sql")

                if not isinstance(question, str) or not question.strip():
                    continue

                if not isinstance(sql, str) or not sql.strip():
                    continue

                docs.append({
                    "kind": "example",
                    "q": question,
                    "sql": sql,
                    "text": question,
                    "show": (
                        f"EXAMPLE Q: {question}\n"
                        f"  SQL: {sql}"
                    )
                })

            self.schema_index = BM25(docs)

            # Audit parameter index.
            rows = con.execute(
                """
                SELECT param_id, section_no, sl_no, parameter_text
                FROM audit_parameters
                """
            ).fetchall()

            self.param_index = BM25([
                {
                    "text": row[3] or "",
                    "row": row
                }
                for row in rows
            ])

            self._compact = self._build_compact(con)

            # Existing tables and views.
            self._known = {
                row[0].lower()
                for row in con.execute(
                    """
                    SELECT name
                    FROM sqlite_master
                    WHERE type IN ('table', 'view')
                    """
                )
            }

            # Department names.
            self._depts = [
                row[0]
                for row in con.execute(
                    """
                    SELECT name
                    FROM departments
                    ORDER BY name
                    """
                )
            ]

        finally:
            # The connection is always closed in the same thread
            # in which it was created.
            con.close()

    def search_schema(self, query, k=6):
        hits = self.schema_index.search(query, k)

        return (
            "\n".join(
                hit.get("show", "")
                for hit in hits
            )
            or "No matches. Try different keywords."
        )

    def lookup_parameters(self, query, k=6):
        hits = self.param_index.search(query, k)

        return [
            {
                "param_id": hit["row"][0],
                "section_no": hit["row"][1],
                "sl_no": hit["row"][2],
                "parameter_text": hit["row"][3]
            }
            for hit in hits
        ]

    def _build_compact(self, con):
        """
        Build a compact schema using views and departments.

        The model is intended to query the views rather than
        construct joins across raw tables.
        """
        lines = []

        tables = con.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE type = 'view' OR name = 'departments'
            ORDER BY type DESC, name
            """
        )

        for (table_name,) in tables:
            quoted_table = quote_identifier(table_name)

            columns = ", ".join(
                row[1]
                for row in con.execute(
                    f"PRAGMA table_info({quoted_table})"
                )
                if row[1] != "dept_id"
            )

            hint = (
                self.table_desc.get(table_name, "")
                if table_name.startswith("v_")
                else ""
            )

            lines.append(
                f"{table_name}({columns})"
                + (f"  -- {hint}" if hint else "")
            )

        return "\n".join(lines)

    def compact_schema(self):
        return self._compact

    def known_tables(self):
        return self._known

    def top_examples(self, query, k=3):
        """Return closest verified examples, most similar last."""
        hits = [
            hit
            for hit in self.schema_index.search(query, 40)
            if hit.get("kind") == "example"
        ][:k]

        return "\n".join(
            hit.get("show", "")
            for hit in reversed(hits)
        )

    def top_glossary(self, query, k=3):
        hits = [
            hit
            for hit in self.schema_index.search(query, 30)
            if hit.get("kind") == "glossary"
        ][:k]

        return "\n".join(
            hit.get("show", "")
            for hit in hits
        )

    def list_departments(self):
        return list(self._depts)
