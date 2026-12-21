"""Tiny dependency-free BM25 retriever over: table docs, glossary, few-shot examples, audit parameters.
Swap for embeddings (e.g. sentence-transformers + FAISS/pgvector) once the corpus grows."""
import math, re, sqlite3
from collections import Counter
from pathlib import Path
import yaml

HERE = Path(__file__).parent
tok = lambda s: re.findall(r"[a-z0-9]+", s.lower())

class BM25:
    def __init__(self, docs, k1=1.5, b=0.75):
        self.docs, self.k1, self.b = docs, k1, b
        self.toks = [tok(d["text"]) for d in docs]
        self.avg = sum(map(len, self.toks)) / max(len(self.toks), 1)
        self.df = Counter(t for ts in self.toks for t in set(ts))
    def search(self, q, k=5):
        qs, n, scored = tok(q), len(self.docs), []
        for i, ts in enumerate(self.toks):
            tf = Counter(ts); s = 0.0
            for t in qs:
                if t in tf:
                    idf = math.log(1 + (n - self.df[t] + .5) / (self.df[t] + .5))
                    s += idf * tf[t] * (self.k1 + 1) / (tf[t] + self.k1 * (1 - self.b + self.b * len(ts) / self.avg))
            if s > 0: scored.append((s, i))
        return [self.docs[i] for _, i in sorted(scored, reverse=True)[:k]]

class SchemaRAG:
    def __init__(self, db_path):
        self.db = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
        cfg = yaml.safe_load((HERE / "semantic_layer.yaml").read_text())
        self.glossary = cfg["glossary"]
        self.table_desc = cfg["tables"]
        docs = []
        for t, desc in cfg["tables"].items():
            cols = [f"{r[1]} {r[2]}" for r in self.db.execute(f"PRAGMA table_info({t})")]
            docs.append({"kind": "table", "name": t, "text": f"{t} {desc} {' '.join(cols)}",
                         "show": f"TABLE {t}: {desc}\n  columns: {', '.join(cols)}"})
        for term, d in self.glossary.items():
            docs.append({"kind": "glossary", "text": f"{term} {d}", "show": f"GLOSSARY {term}: {d}"})
        for ex in cfg["examples"]:
            docs.append({"kind": "example", "q": ex["q"], "sql": ex["sql"], "text": ex["q"], "show": f"EXAMPLE Q: {ex['q']}\n  SQL: {ex['sql']}"})
        self.schema_index = BM25(docs)
        rows = self.db.execute("SELECT param_id, section_no, sl_no, parameter_text FROM audit_parameters").fetchall()
        self.param_index = BM25([{"text": r[3], "row": r} for r in rows])
        self._compact = self._build_compact()
        self._known = {n.lower() for (n,) in self.db.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
        self._depts = [x[0] for x in self.db.execute("SELECT name FROM departments ORDER BY name")]
        self.db.close(); self.db = None      # in-memory only from here on (thread-safe, cache-friendly)

    def search_schema(self, query, k=6):
        hits = self.schema_index.search(query, k)
        return "\n".join(h["show"] for h in hits) or "No matches. Try different keywords."

    def lookup_parameters(self, query, k=6):
        hits = self.param_index.search(query, k)
        return [{"param_id": h["row"][0], "section_no": h["row"][1], "sl_no": h["row"][2],
                 "parameter_text": h["row"][3]} for h in hits]

    def _build_compact(self):
        """Views only (+ departments): the model never needs raw tables or joins. One short hint per view."""
        lines = []
        for (t,) in self.db.execute("SELECT name FROM sqlite_master WHERE type='view' OR name='departments' ORDER BY type DESC, name"):
            cols = ", ".join(r[1] for r in self.db.execute(f"PRAGMA table_info({t})") if r[1] != "dept_id")
            hint = self.table_desc.get(t, "") if t.startswith("v_") else ""
            lines.append(f"{t}({cols})" + (f"  -- {hint}" if hint else ""))
        return "\n".join(lines)

    def compact_schema(self): return self._compact
    def known_tables(self): return self._known

    def top_examples(self, q, k=3):
        """Closest verified examples, most similar LAST (nearest the question)."""
        hits = [h for h in self.schema_index.search(q, 40) if h["kind"] == "example"][:k]
        return "\n".join(h["show"] for h in reversed(hits))

    def top_glossary(self, q, k=3):
        return "\n".join(h["show"] for h in [h for h in self.schema_index.search(q, 30) if h["kind"] == "glossary"][:k])

    def list_departments(self): return self._depts
