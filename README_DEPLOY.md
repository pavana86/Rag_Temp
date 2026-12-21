# Deploy: IQAC audit Q&A on Streamlit Community Cloud (free)

## 1. Accounts (all free)
- GitHub: github.com
- Groq (the AI): console.groq.com -> API Keys -> Create key (starts with `gsk_`)
- Streamlit Community Cloud: share.streamlit.io -> sign in with GitHub

## 2. Put the code on GitHub
1. GitHub -> New repository (name e.g. `iqac-audit-qa`). Public is simplest; the repo holds only synthetic demo data.
2. Upload the CONTENTS of this folder (so `app.py` is at the repo root): "Add file -> Upload files", drag everything in, commit.
   Do NOT upload a real `secrets.toml`.

## 3. Create the app
1. share.streamlit.io -> Create app -> pick your repo, branch `main`, main file `app.py`.
2. Advanced settings -> Secrets, paste (edit the values):
```
GROQ_API_KEY = "gsk_your_key_here"
LLM_MODEL = "llama-3.3-70b-versatile"
APP_PASSWORD = "choose-an-access-code"
```
3. Deploy. You get a URL like `https://<name>.streamlit.app`. Share it and the access code with lecturers.

## Notes
- `LLM_MODEL`: if you see a "model not found" error, open console.groq.com/docs/models and use a current name.
- The public link burns YOUR free Groq quota. Keep `APP_PASSWORD` set; `MAX_QUESTIONS` caps each browser session.
- Free apps go to sleep when idle; the first visit afterwards takes a few seconds to wake.
- Uploaded workbooks are processed on the server for that session only (temp files). Lecturers should not upload
  confidential data unless your institution is happy with that hosting. For real data prefer running it on an internal machine.
- No AI key? The app still runs in offline mode (closest-example matching).
- Run locally first: `pip install -r requirements.txt` then `streamlit run app.py`.
- Other free hosts that work the same way: Hugging Face Spaces (Streamlit SDK), Render.
