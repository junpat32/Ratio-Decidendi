# Release: merging feature/study-system into main

A 30-minute checklist. No secrets in this document — values marked
`<from your notes>` come from your own records.

The merge is a **fast-forward** (main is an ancestor of the branch), so
`git merge --no-ff` keeps the branch history visible as one commit on
main. All 14 migrations are expand-only; main's code runs on the upgraded
schema, so a Render rollback needs no database rollback.

## Pre-merge (about 15 minutes)

1. **Neon backup branches** (rollback points):
   - Console → your project → Branches → create `pre-merge-dec7` from the
     main branch. This is the restore point if data is ever damaged.
   - Create `staging` the same way (for the staging service below).
2. **Staging Render service** (catches deploy problems before they touch
   production): Render → New → Web Service → same repo, **branch
   `feature/study-system`**, Docker runtime, Singapore region, Free
   instance, health check `/healthz`. Set the same environment variables
   as production (next section) but point `DATABASE_URL` at the Neon
   `staging` branch's connection string.
   - Create a throwaway user against the staging DB and click through:
     login, upload, review, confirm, recall session. Fix anything broken
     BEFORE merging.
3. **Phone smoke test list** (on staging, on her phone or yours):
   - [ ] Login page loads; "Try the demo" works
   - [ ] Upload a judgment; progress polls; brief appears
   - [ ] Review screen: fields, chips, Confirm
   - [ ] Recall: session starts, answer + confidence buttons, hint
   - [ ] My cases list; Progress page
   - [ ] (flag-gated) Slides, Which law?, Problems, Map pages
   - [ ] "Add to home screen" appears once, dismisses, stays dismissed

## Merge (2 minutes)

```bash
cd "C:\Users\Patrick Wong\Desktop\Coding Files\Ratio Decidendi"
git switch main
git merge --no-ff feature/study-system
git push origin main
```

Render deploys main automatically on push.

## Render env vars to add (production service)

Every study-system feature ON — the production flag set:

| Variable | Value |
|---|---|
| `FEATURE_CONFIDENCE` | `on` |
| `FEATURE_SLIDES` | `on` |
| `FEATURE_MIXED` | `on` |
| `FEATURE_PROBLEMS` | `on` |
| `FEATURE_CALIBRATION` | `on` |
| `FEATURE_CASE_MAP` | `on` |

(App settings run `migrate` at container start; no env changes needed
for migrations. `GRADER_REASONING_EFFORT` stays as documented in
DEPLOY.md.)

## After deploy (5 minutes, run once)

From the main working copy in PowerShell:

```powershell
cd "C:\Users\Patrick Wong\Desktop\Coding Files\Ratio Decidendi"
$env:DATABASE_URL = '<Neon production connection string>'

# 1. topic cards for already-confirmed briefs (FEATURE_MIXED)
.venv\Scripts\python -m ratio.admin backfill-topic-cards

# 2. case link suggestions for confirmed briefs (FEATURE_CASE_MAP)
.venv\Scripts\python -m ratio.admin backfill-case-links

# 3. (only if you haven't already) create her account / seed demo
#    .venv\Scripts\python -m ratio.admin create-user <email> --password-env NEW_USER_PASSWORD
#    .venv\Scripts\python -m ratio.admin seed-demo --from <email> --doc <id>

Remove-Item Env:DATABASE_URL
```

Both backfills are idempotent (verified: second runs change no rows) —
safe to re-run if a deploy restarts mid-step.

## Production smoke test (on the phone, 5 minutes)

Same list as the staging smoke test above, against the live URL. Plus:

- [ ] `/healthz` shows `{"status":"ok"}`
- [ ] Her existing cases still open (the upgrade preserved all data)
- [ ] Existing recall cards still due on their schedule

## Rollback

1. **Code only (normal case):** Render → your service → Deploys →
   **Rollback** to the previous deploy. Safe because every migration is
   expand-only — main's old code runs fine on the upgraded schema (verified
   against a simulated production database).
2. **Data damaged (rare):** restore Neon from the `pre-merge-dec7`
   branch. Point the production service's `DATABASE_URL` at the restored
   branch (or its rewritten connection string), then roll back the deploy.

## Migration audit (for reference)

Branch migrations 009–014, all additive:

| Migration | Additive? | Notes |
|---|---|---|
| 009_confidence | yes | two new nullable columns on attempts |
| 010_slides | yes | new tables; two NOT NULL relaxations (cards.cue_field_id, attempts.card_id later) |
| 011_slide_card_unique | yes* | unique constraint; contains a dedup DELETE that touches 0 rows on main data (main has no slide cards) |
| 012_attempts_card_nullable | yes | NOT NULL relaxation + FK to SET NULL |
| 013_problems | yes | three new tables |
| 014_case_links | yes | new table + unique constraint on empty data |

No RENAMEs, no destructive DROPs. `apply_migrations` is atomic: a failing
migration leaves no partial schema (verified with a deliberately broken
migration).
