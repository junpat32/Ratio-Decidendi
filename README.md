# Ratio — verified case briefs from Malaysian judgments

Ratio turns a court judgment into a case brief where every field cites a
paragraph number and a quote that the code itself verifies.

## Quick start (web app)

```bash
# Postgres (dev): docker run -d --name ratio-pg -e POSTGRES_USER=ratio \
#   -e POSTGRES_PASSWORD=ratio -e POSTGRES_DB=ratio -p 5432:5432 postgres:16
uv venv .venv --python 3.12
uv pip install -r pyproject.toml --group dev
cp .env.example .env    # set LLM_*, DATABASE_URL, SESSION_SECRET
.venv/Scripts/python -m ratio.admin migrate
.venv/Scripts/python -m ratio.admin create-user her@uni.edu
.venv/Scripts/python -m uvicorn ratio.web:app --port 8000
# open http://localhost:8000
```

## Extraction spike (CLI)

```bash
# parse only, no LLM calls (checks your PDFs extract cleanly)
.venv/Scripts/python -m ratio.cli samples/ --dry-run

# the real spike: parse, extract, quote-check, report
.venv/Scripts/python -m ratio.cli samples/
```

`outputs/report.json` holds per-document and overall pass rates
(verified / fuzzy / unverified / null), per-field pass rates, paragraph
stats, gap warnings and LLM tokens/latency; `<stem>.brief.md` is the
student-readable draft. Exit code 0 = the 50% gate passed.

## Layout

```
ratio/parse.py    PDF → paragraphs ([n], n., (n) styles; front matter; scanned rejection)
ratio/schema.py   Pydantic v2 models: Field, Brief, VerifyResult, DocumentReport
ratio/llm.py      one OpenAI-compatible client (env-configured), structured output + retry
ratio/verify.py   normalize + exact/fuzzy quote check (the core algorithm)
ratio/cli.py      CLI spike: folder → briefs + pass-rate report
ratio/db.py       Postgres connection + migrations
ratio/service.py  ingestion + background extraction (web glue around the core)
ratio/web.py      FastAPI app: login, upload, review, my cases
ratio/admin.py    create-user, migrate commands
migrations/       plain SQL, applied in order
templates/        Jinja2 + HTMX + Pico.css pages
tests/            parser, verify, LLM (mocked), CLI and web tests
```

## Known limits

- "Verified" proves the quote exists in the cited paragraph — it does not
  prove the legal label (this is the ratio) is right; a human checks that.
- One opinion per judgment: split decisions get a flag, not per-judge records.
- No OCR: scanned judgments (including eFiling image-wrapped PDFs) are rejected.
