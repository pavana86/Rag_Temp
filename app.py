"""IQAC audit Q&A: hosted text-to-SQL demo (Streamlit). Secrets (Streamlit Cloud -> App settings -> Secrets):
   GROQ_API_KEY (or LLM_API_KEY + LLM_BASE_URL), LLM_MODEL (optional), APP_PASSWORD (optional), MAX_QUESTIONS (optional)."""
import os, tempfile, time
from pathlib import Path
import openai
import pandas as pd
import streamlit as st
import ingest
from engine import SqlAgent, run_sql

st.set_page_config(page_title="IQAC audit Q&A", page_icon="📊", layout="centered")
HERE = Path(__file__).parent

def secret(key, default=None):
    try: return st.secrets.get(key, os.getenv(key, default))
    except Exception: return os.getenv(key, default)

GROQ = secret("GROQ_API_KEY")
API_KEY = secret("LLM_API_KEY") or GROQ
BASE_URL = secret("LLM_BASE_URL") or ("https://api.groq.com/openai/v1" if GROQ else None)
MODEL = secret("LLM_MODEL", "llama-3.3-70b-versatile")
MAX_Q = int(secret("MAX_QUESTIONS", 30))

# ---- optional access code ----
pw = secret("APP_PASSWORD")
if pw and not st.session_state.get("ok"):
    st.title("IQAC audit Q&A")
    if st.text_input("Access code", type="password") == pw:
        st.session_state.ok = True; st.rerun()
    st.stop()

@st.cache_resource
def get_agent(db_path):
    return SqlAgent(db_path)

def make_chat():
    from openai import OpenAI
    client = OpenAI(base_url=BASE_URL, api_key=API_KEY)
    def chat(messages):
        r = client.chat.completions.create(model=MODEL, messages=messages, temperature=0, max_tokens=300, stop=["\n```"])
        return r.choices[0].message.content or ""
    return chat

ss = st.session_state
ss.setdefault("db_path", str(HERE / "demo.db")); ss.setdefault("db_label", "Demo data (synthetic: CSE, ISE, ECE)")
ss.setdefault("n", 0); ss.setdefault("last", None); ss.setdefault("rev", 0); ss.setdefault("q", "")

st.title("IQAC audit Q&A")
st.write("Ask about IQAC audit data in plain English. You always see the SQL that produced the answer.")

# ---- data ----
st.caption(f"Data: **{ss.db_label}**")
with st.expander("Use my own filled IQAC workbook instead"):
    files = st.file_uploader("One .xls or .xlsx per department", type=["xls", "xlsx"], accept_multiple_files=True)
    ay = st.text_input("Audit year", "2025-26")
    if st.button("Build database from these files") and files:
        try:
            tmp = Path(tempfile.mkdtemp()); path = tmp / "user.db"; ingest.init_db(path); names = []
            for f in files:
                src = tmp / f.name; src.write_bytes(f.getvalue())
                p = ingest.parse_workbook(src, Path(f.name).stem); ingest.load(p, ay, path); names.append(p["dept"])
            ss.db_path, ss.db_label, ss.last = str(path), "Your workbook(s): " + ", ".join(names), None
            st.success("Loaded. Files are processed on the server for this session only.")
        except Exception as e:
            st.error(f"Could not read those files: {e}")
    if st.button("Back to demo data"):
        ss.db_path, ss.db_label, ss.last = str(HERE / "demo.db"), "Demo data (synthetic: CSE, ISE, ECE)", None

agent = get_agent(ss.db_path)
if not API_KEY:
    st.info("No AI key is configured, so this runs in offline mode: it matches your question to the closest solved example.")

# ---- ask ----
def pick(text): ss.q = text; ss.run_now = True
st.text_input("Your question", key="q", placeholder="e.g. Which department has the highest placement percentage in 2024-25?")
ask = st.button("Ask", type="primary")
ex = [h["q"] for h in agent.rag.schema_index.docs if h["kind"] == "example"][:5]
for e in ex: st.button(e, on_click=pick, args=(e,), key="ex_" + e)

if (ask or ss.pop("run_now", False)) and ss.q.strip():
    q = ss.q.strip()
    if ss.n >= MAX_Q:
        st.warning("Question limit reached for this session. Reload the page to continue.")
    else:
        ss.n += 1; t0 = time.time()
        try:
            if API_KEY:
                with st.spinner("Writing the SQL…"):
                    sql, res, calls = agent.generate_sql(q, make_chat()); mode = f"{MODEL}, {calls} call(s)"
            else:
                sql, matched = agent.offline(q); mode = "offline"
                res = run_sql(ss.db_path, sql) if sql else {"error": "No solved example is close to that question. Add an AI key, or write SQL below."}
                sql = sql or "SELECT 1"
            ss.last = dict(sql=sql, res=res, mode=mode, secs=time.time() - t0); ss.rev += 1
        except openai.OpenAIError as e:
            st.error(f"The AI service returned an error ({type(e).__name__}): {e}. Check the API key and model name in the app secrets.")
        except Exception as e:
            st.error(f"Something went wrong ({type(e).__name__}): {e}")

def show(res):
    if "error" in res: st.error("The query failed: " + res["error"])
    elif not res["rows"]: st.warning("The query ran but returned no rows.")
    else: st.dataframe(pd.DataFrame(res["rows"], columns=res["columns"]), width="stretch", hide_index=True)

if ss.last:
    st.subheader("SQL")
    edited = st.text_area("Edit and run if needed", ss.last["sql"], key=f"sql_{ss.rev}", height=110, label_visibility="collapsed")
    if st.button("Run edited SQL"):
        ss.last["res"] = run_sql(ss.db_path, edited); ss.last["sql"] = edited
    st.subheader("Result"); show(ss.last["res"])
    st.caption(f"{ss.last['mode']} · {ss.last['secs']:.1f}s · {ss.n}/{MAX_Q} questions this session")
