# Ratio — Prove phase (extraction spike)

Ratio turns a Malaysian court judgment into a case brief where every field
cites a paragraph number and a quote that the code itself verifies.
This is the Day-1 spike: a command-line pipeline over a folder of judgment
PDFs. No web UI, database, auth or deployment — that all waits for the
2 Dec go/no-go.

## Pipeline

```
folder of PDFs ──parse──▶ numbered paragraphs ──LLM──▶ draft brief
                                 │                        │
                                 └────────quote check─────┘
                                                          ▼
                        outputs/<stem>.brief.json + outputs/report.json
```

A field is **verified** only when its quote is found in the paragraph it
cites — exact match, or fuzzy (rapidfuzz partial_ratio ≥ 90) for PDF
line-break noise. That makes an invented claim detectable by code, with no
legal knowledge needed.

## Setup

Python 3.12, pinned via uv (`.python-version`):

```bash
uv python install 3.12
uv venv .venv --python 3.12
uv pip install -r requirements-dev.txt
cp .env.example .env   # then fill in LLM_BASE_URL, LLM_API_KEY, LLM_MODEL
```

Any OpenAI-compatible chat API works. Structured (JSON-schema) output is
tried first; providers without it fall back to JSON mode + Pydantic
validation with one retry. Extractions are cached in `outputs/.cache/`
keyed by SHA-256(file) + prompt version + model, so re-runs are free and
reproducible.

## Run

```bash
# parse only, no LLM calls (checks your PDFs extract cleanly)
.venv/Scripts/python -m ratio.cli samples/ --dry-run

# the real spike: parse, extract, quote-check, report
.venv/Scripts/python -m ratio.cli samples/
```

Put judgment PDFs in `samples/`. Results land in `outputs/`: per judgment
`<stem>.brief.json` (fields + `_verify` statuses) and `<stem>.brief.md`
(student-readable draft: value, status, para number, full source paragraph),
plus `report.json` — per-document and overall pass rates (verified / fuzzy /
unverified / null), per-field pass rates, and LLM tokens and latency.

A paragraph marker `[n]` only counts when it starts a line AND continues the
sequence [1], [2], ... — so citations like "[2019] 1 MLJ 123" wrapped to a
line start never split a paragraph. Unnumbered judgments split on line
geometry (vertical gap > 1.5x median spacing, or indent past the median left
margin).

**Exit code 0 = the 2 Dec gate passed (≥ 50% of fields verified); 1 = failed.**

Scanned PDFs (no text layer) are rejected with a clear message and skipped,
not fatal.

## Tests

```bash
.venv/Scripts/python -m pytest
```

Parser, quote check and LLM client are all tested with synthetic PDFs and a
fake OpenAI-compatible backend — no network needed.

## Layout

```
ratio/parse.py    PDF → paragraphs ([n] numbering, header/footer strip, scanned rejection)
ratio/schema.py   Pydantic v2 models: Field, Brief, VerifyResult, DocumentReport
ratio/llm.py      one OpenAI-compatible client (env-configured), structured output + retry
ratio/verify.py   normalize + exact/fuzzy quote check (the core algorithm)
ratio/cli.py      folder → briefs + pass-rate report, gate exit code
tests/            pytest suite, synthetic PDFs, mocked LLM
samples/          judgment PDFs to run the spike on (gitignored)
outputs/          generated briefs and reports (gitignored)
```

## Known limits

- "Verified" proves the quote exists in the cited paragraph — it does not
  prove the legal label (this is the ratio) is right; a human checks that.
- One opinion per judgment: split decisions get a flag, not per-judge records.
- Footnotes are not kept apart from body paragraphs in this spike.
- No OCR: scanned judgments are rejected.
