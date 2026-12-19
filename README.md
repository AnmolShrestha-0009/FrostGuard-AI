# FrostGuard - Predicting winter emergencies before they happen

A household thermal-safety and community coordination prototype. Predict -> Understand -> Coordinate -> Respond.

## What is in this repo
| Path | What it is |
|---|---|
| `index.html` | The complete website (one file, no build step). Runs entirely in the browser with a **simulator** (5 simulated homes). This is what GitHub Pages serves. |
| `worker/` | Optional Cloudflare Worker that keeps your **Groq API key secret** (see below). |
| `backend/` | Python FastAPI + LangGraph backend (prediction engine, Sentinel agent, assistant, SMTP email). **Not used by `index.html`** and cannot run on GitHub Pages. Run it locally or on a server. |

Honest notes: all data on the site is simulated; the estimate is a what-if (Monte Carlo) simulation, not machine learning; the assistant's knowledge base is placeholder text that must be replaced with locally verified guidance; there is no login or email in the static site; `index.html` is not yet wired to the backend API.

## Deploy the website on GitHub Pages
1. Create a public repo and upload everything in this folder (keep `index.html` at the root).
2. Repo **Settings -> Pages -> Build and deployment**: Source = *Deploy from a branch*, Branch = `main`, folder = `/ (root)`. Save.
3. After a minute the site is live at `https://<your-username>.github.io/<repo-name>/`.

## Can I use the Groq API on a public GitHub Pages site?
**Yes, but never put your Groq key in `index.html`.** GitHub Pages is static and public, so any key in the page can be copied by anyone and used up on your account. Three safe options:

1. **Do nothing.** The site works with the built-in rule-based demo assistant (clearly labelled).
2. **Proxy (recommended for a public site).** Deploy `worker/worker.js` to Cloudflare Workers (free tier):
   ```bash
   cd worker
   # edit wrangler.toml: set ALLOWED_ORIGIN to https://<your-username>.github.io
   npx wrangler deploy
   npx wrangler secret put GROQ_API_KEY      # paste your key here, never in git
   ```
   Then in `index.html` set `const CFG={proxy:"https://frostguard-assistant.<you>.workers.dev", ...}`. The key stays on Cloudflare. Also add a rate limit in Cloudflare and a spending/usage limit in your Groq console: the origin check stops casual misuse but can be faked by non-browser clients.
3. **Bring your own key.** A visitor opens *Ask FrostGuard -> AI mode* and pastes their own Groq key; it is stored only in that browser tab (`sessionStorage`).

In every mode the deterministic safety rules (e.g. generator/carbon monoxide) answer first and never go to the model, and a client-side guard replaces model replies that contain phone numbers or claim help was dispatched.

## Run the Python backend (optional)
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env     # fill in GROQ_API_KEY, SMTP_*, AUTHORITY_PASSWORD
export $(grep -v '^#' .env | sed 's/#.*//' | xargs)
uvicorn backend.main:app --reload     # docs at http://localhost:8000/docs
```
The backend has LangGraph workflows for Sentinel (`backend/agent.py`) and the assistant (`backend/assistant.py`), SQLite storage, role-based endpoints, and SMTP email that is recorded as *failed* (never "sent") unless the mail server accepts it. Never commit `.env` (it is in `.gitignore`).

## Using the site
Use the dark **Simulator** bar at the bottom: *Start outage*, *+30 min*, *+1 h*, *Play* (auto-advance), *Restore*, *Reset*. Switch between **At home** (resident view) and **Command** (authority view) at the top. Try the "what if I wait?" slider, the checklist, Ask FrostGuard, Request help, then acknowledge and resolve incidents in Command.

## Troubleshooting the Groq Worker
First open your Worker URL in a browser tab (a GET request). You should see `{"ok":true,"hasKey":true,...}`. If `hasKey` is `false`, the secret is missing.
Then use **Ask FrostGuard -> AI mode -> Test** on your site: it shows the exact HTTP status and message.

| What you see | Meaning | Fix |
|---|---|---|
| `HTTP 500` + "GROQ_API_KEY secret is not set" | Worker has no key | `cd worker && npx wrangler secret put GROQ_API_KEY`, then `npx wrangler deploy` |
| `HTTP 500` + "Worker error: ..." | Worker crashed or Groq was unreachable | Check `npx wrangler tail` for logs |
| `HTTP 403` + "Origin ... is not allowed" | `ALLOWED_ORIGIN` does not match your site | Set it to the exact origin, e.g. `https://yourname.github.io` (no path, no trailing slash). Add `http://localhost:5500` for local tests. Redeploy |
| `HTTP 502` + "Groq said 401" | Groq key is wrong or revoked | Create a new key in the Groq console and set the secret again |
| `HTTP 502` + "Groq said 429" | Groq rate limit reached | Wait, or raise limits in the Groq console |
| `HTTP 404` | Wrong Worker URL | Copy the URL printed by `wrangler deploy` |
| CORS error, no status | Old Worker code is still deployed | Redeploy `worker/worker.js` (this version adds CORS headers to every response) |

If a model has been retired by Groq, the Worker automatically tries `llama-3.1-8b-instant` and `openai/gpt-oss-20b`; set `GROQ_MODEL` in `wrangler.toml` to a model listed in your Groq console.
Editing the Worker in the Cloudflare dashboard? Paste the whole `worker.js`; it must stay in "module" format (`export default`).
