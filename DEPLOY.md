# Deploying Ratio to Render (Docker) with Neon Postgres

Follow these steps in order. Total time: about 30 minutes, most of it
waiting on builds. The app refuses to start in production without
`SESSION_SECRET`, runs migrations at startup (all 8: users/documents/
paragraphs/briefs/brief_fields, events/llm_calls, recall trainer cards,
history-preserving card lifecycle, demo + feedback, cards-survive-delete,
hooks + drill, ratio elements for AI grading), and exposes `GET /healthz`.

## a) Push to a private GitHub repo

```bash
cd "C:\Users\Patrick Wong\Desktop\Coding Files\Ratio Decidendi"
git init -b main                      # only if not already a repo
git add -A
git commit -m "Ratio"
git remote add origin git@github.com:YOUR_USERNAME/ratio.git
git push -u origin main
```

Create the **Private** repo first on github.com. `.env`, `samples/`,
`outputs/` and `Ratio.docx` are gitignored, so no secrets or judgments
are pushed. The extraction cache (`outputs/.cache/`) is not pushed —
the first extraction on Render is a fresh LLM call.

## b) Create the Neon database

1. Sign up at https://neon.com (free tier).
2. **New Project** → name `ratio`. Pick the **Singapore (ap-southeast-1)**
   region if offered.
3. Copy the **pooled** connection string (ends `-pooler`, includes
   `?sslmode=require`):
   `postgresql://user:password@ep-ratio-pooler.ap-southeast-1.aws.neon.tech/neondb?sslmode=require`
4. Treat it like a password; you'll paste it into Render.

## c) Create the Render Web Service

1. Sign up at https://render.com.
2. **New + → Web Service** → connect the `ratio` repo.
3. Settings:
   - **Name**: `ratio` · **Region**: Singapore if offered · **Branch**: `main`
   - **Runtime**: Docker (auto-detected from the Dockerfile; leave the
     Dockerfile path and build command empty)
   - **Instance type**: Free
   - **Health check path**: `/healthz`
4. Add the environment variables (below) under **Environment**.
5. **Create Web Service** (first build ~3–5 min).
6. When live, your URL is `https://ratio.onrender.com`; `/healthz` should
   show `{"status":"ok"}`.

## d) Environment variables to set on Render (values NOT shown here)

| Variable | Notes |
|---|---|
| `APP_ENV` | must be exactly `production` |
| `SESSION_SECRET` | **generate a new one**: `python -c "import secrets; print(secrets.token_urlsafe(32))"` |
| `DATABASE_URL` | the Neon pooled connection string from step b |
| `LLM_BASE_URL` | your ILMU API base URL (same as local `.env`) |
| `LLM_API_KEY` | your ILMU API key (same as local `.env`) |
| `LLM_MODEL` | `ilmu-glm-5.3` |
| `GRADER_REASONING_EFFORT` | optional; default `low` — reasoning effort for the AI grader only |

Unset variables stay unset; nothing else is needed.

## e) Create her account against the production database

Run from the project folder on your machine (talks to Neon directly):

```bash
# PowerShell
$env:DATABASE_URL = "postgresql://...neon-string..."
$env:NEW_USER_PASSWORD = "her-password-at-least-8-chars"
.venv\Scripts\python -m ratio.admin create-user her-email@uni.edu --password-env NEW_USER_PASSWORD

# Git Bash
DATABASE_URL="postgresql://...neon-string..." \
NEW_USER_PASSWORD="her-password" \
.venv/Scripts/python -m ratio.admin create-user her-email@uni.edu --password-env NEW_USER_PASSWORD
```

Migrations have already run (the container runs them at startup), so the
tables exist. Repeat for coursemates. Verify a login without a browser:
`curl -s -o NUL -w "%{http_code}" -X POST https://ratio.onrender.com/login -d "email=...&password=..."` → expect `303`.

## f) Mark public documents and seed the demo account

Only documents with `source_type = 'public'` can be seeded into the demo
account. After she uploads and confirms a public judgment (e.g. from the
e-Judgment Portal):

```bash
# mark a document public (find ids with: SELECT id, title FROM documents;)
DATABASE_URL="postgresql://...neon-string..." \
.venv/Scripts/python -c "import psycopg, os; \
    psycopg.connect(os.environ['DATABASE_URL'], autocommit=True).execute( \
    \"UPDATE documents SET source_type = 'public' WHERE id = <ID>\")"

# seed the shared demo account (copies docs, paragraphs, briefs, fields,
# cards and ratio elements)
DATABASE_URL="postgresql://...neon-string..." \
.venv/Scripts/python -m ratio.admin seed-demo --from her-email@uni.edu --doc <ID> [--doc <ID2> ...]
```

The login page's "Try the demo" button then signs judges in read-only.

## g) Reading feedback

```bash
DATABASE_URL="postgresql://...neon-string..." \
.venv/Scripts/python -m ratio.admin feedback
```

Lists every "Something wrong?" report, newest first.

## h) Upgrading to Starter

Free instances sleep after ~15 min of no traffic (slow first load, ~30–60 s).
Before judging day: Render dashboard → `ratio` → **Settings → Instance
type → Starter** ($7/month). Redeploys automatically; no code or env
changes. Budget for this under "never break on judging day".

## Troubleshooting

- **"SESSION_SECRET must be set"** — the env var is missing, or `APP_ENV`
  isn't exactly `production`.
- **`/healthz` 503 `{"status":"db-down"}`** — wrong Neon string, or the
  free-tier database auto-suspended (it wakes on connection).
- **Upload of a known-good PDF fails** — check Render logs; usually LLM
  auth (`LLM_API_KEY`).
- **Extraction ~60 s** — normal model reasoning time at default effort;
  the page polls and opens the brief when done.
- **Local container test**: `docker build -t ratio-app .`, then run with
  `APP_ENV=production`, `DATABASE_URL`, `SESSION_SECRET`, `LLM_*` and
  `-p 8000:8000`; in Git Bash prefix `docker run -v ...` with
  `MSYS_NO_PATHCONV=1` to stop path mangling of bind mounts.
