# Deploying Ratio to Render (Docker) with Neon Postgres

Follow these steps in order. Nothing here is automated — you push, click
and paste. Total time: about 30 minutes, most of it waiting on builds.

The app refuses to start in production without `SESSION_SECRET`, listens
on `$PORT`, runs migrations at startup, and exposes `GET /healthz` for
Render's health check.

## a) Push to a private GitHub repo

```bash
cd "C:\Users\Patrick Wong\Desktop\Coding Files\Ratio Decidendi"
git remote add origin git@github.com:YOUR_USERNAME/ratio.git
git push -u origin main
```

Create the repo first on github.com (Private). `.env`, `samples/` and
`outputs/` are gitignored, so no secrets or judgments are pushed.
Note: the extraction cache lives in `outputs/.cache/` and is NOT pushed —
the first extraction on Render will be a fresh LLM call.

## b) Create the Neon database

1. Sign up at https://neon.com (free tier).
2. **New Project** → name `ratio`. Pick the **Singapore (ap-southeast-1)**
   region if offered (lowest latency from Malaysia; any region works).
3. On the project dashboard, open **Connection string** and copy the
   pooled connection string (it ends with `-pooler` and includes
   `?sslmode=require`). It looks like:
   `postgresql://user:password@ep-ratio-pooler.ap-southeast-1.aws.neon.tech/neondb?sslmode=require`
4. Keep it for step d. Treat it like a password.

## c) Create the Render Web Service

1. Sign up at https://render.com (free plan is enough to start).
2. **New + → Web Service** → connect your `ratio` GitHub repo.
3. Settings:
   - **Name**: `ratio`
   - **Region**: Singapore if offered
   - **Branch**: `main`
   - **Runtime**: Docker (Render detects the `Dockerfile` automatically —
     confirm it shows "Docker" and leave the Dockerfile path and build
     command empty)
   - **Instance type**: Free
   - **Health check path**: `/healthz`
4. Add the environment variables (below) under **Environment**.
5. **Create Web Service**. First build takes ~3–5 minutes.
6. When it's live, your URL is `https://ratio.onrender.com` (or the name
   you chose). Visit `/healthz` — it should show `{"status":"ok"}`.

## d) Environment variables to set on Render

| Variable | Value | Notes |
|---|---|---|
| `APP_ENV` | `production` | turns on secure cookies and the secret check |
| `SESSION_SECRET` | generate a new one | **must be newly generated** — see below |
| `DATABASE_URL` | the Neon connection string from step b | keep `?sslmode=require` |
| `LLM_BASE_URL` | your ILMU API base URL | same value as your local `.env` |
| `LLM_API_KEY` | your ILMU API key | same value as your local `.env` |
| `LLM_MODEL` | `ilmu-glm-5.3` | same as local |

Generate the session secret on your machine and paste the output:

```
.venv\Scripts\python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Optional: `LLM_REASONING_EFFORT=low` (about 3–4× faster extraction, but one
judgment lost 2 verified fields in testing — recommend leaving it unset).

Do NOT set `RATIO_*` or anything else; unset variables stay unset.

## e) Create her account against the Neon database

Run from the project folder on your machine (this talks to Neon directly —
no need to exec into the container):

```bash
# PowerShell
$env:DATABASE_URL = "postgresql://...your-neon-string..."
$env:NEW_USER_PASSWORD = "her-password-at-least-8-chars"
.venv\Scripts\python -m ratio.admin create-user her-email@uni.edu --password-env NEW_USER_PASSWORD

# Git Bash
DATABASE_URL="postgresql://...neon-string..." \
NEW_USER_PASSWORD="her-password" \
.venv\Scripts\python -m ratio.admin create-user her-email@uni.edu --password-env NEW_USER_PASSWORD
```

For coursemates later: repeat with their email. (Migrations are applied by
the container at startup, so the tables exist by the time you run this.)

To verify her login without a browser:
`curl -s -o NUL -w "%{http_code}" -X POST https://ratio.onrender.com/login -d "email=...&password=..."` → expect `303`.

## f) Upgrading to Starter later

Free instances sleep after ~15 minutes of no traffic, which makes the
first page load slow (~30–60 s) — fine while she's the only user, bad for
judging day.

To upgrade: Render dashboard → your `ratio` service → **Settings →
Instance type → Starter** ($7/month). It redeploys automatically; no code
or env changes needed. Do this before the demo video / judging day so the
app never sleeps, and consider it part of the "never break on judging day"
budget.

## Troubleshooting

- **Deploy fails with "SESSION_SECRET must be set"** — you forgot the env
  var, or `APP_ENV` isn't exactly `production`.
- **`/healthz` returns 503 `{"status":"db-down"}`** — the Neon string is
  wrong, or the database was suspended (free tier auto-suspends; it wakes
  on connection).
- **Upload of a known-good PDF fails** — check the Render logs; the most
  common cause is an LLM auth problem (bad `LLM_API_KEY`).
- **Extraction takes ~60 s** — that's the model's reasoning time at the
  default effort; expected. The page polls every 3 s and opens the brief
  when done.
- **Local container test**: `docker build -t ratio-app .` then run with
  `APP_ENV=production`, `DATABASE_URL`, `SESSION_SECRET`, `LLM_*` env vars
  and `-p 8000:8000`; in Git Bash use `MSYS_NO_PATHCONV=1` before `docker
  run -v ...` to avoid path mangling of bind mounts.
