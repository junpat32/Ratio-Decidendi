"""Mastery, calibration and blind spots (FEATURE_CALIBRATION) — E1-E3.

Deterministic: derived from her attempts with SQL. No LLM, no stored
mastery flag. Research basis (shown in UI help text):
- Dunlosky & Rawson 2012 — students overestimate their learning; confidence
  ratings expose it.
- Rawson, Dunlosky & Sciartelli 2013 — correct recall on several separate
  days (successive relearning) gives durable retention.
- Nesbit & Adesope 2006 — concept maps help learning, especially when the
  student builds them (the case map's add-by-hand flow).

Local day = Asia/Kuala_Lumpur (Render runs in UTC).
"""

KL_TZ = "Asia/Kuala_Lumpur"

# The one confidence ordering mapping: TEXT value -> rank 1-3.
# ALL ordering / comparison / display order goes through this; the raw
# TEXT value is never sorted (alphabetical would be guess < sure < unsure).
CONFIDENCE_LEVELS = {"guess": 1, "unsure": 2, "sure": 3}
CONFIDENCE_ORDER = ("guess", "unsure", "sure")  # display order

CALIBRATION_MIN_N = 5
OVERCONFIDENT_SURE_ACCURACY = 0.70
UNDERCONFIDENT_GUESS_ACCURACY = 0.60
BLIND_SPOT_WINDOW_DAYS = 14


def mastered_cards_sql() -> str:
    """Cards with correct, unhinted attempts on >= 3 different Kuala
    Lumpur days AND latest attempt (any outcome) correct AND unhinted.
    Mode not pretest/drill. The day count looks at clean attempts only;
    the 'latest' check looks at the most recent attempt of any kind
    (correct and unhinted — a hinted latest attempt doesn't count)."""
    return f"""
        SELECT m.card_id
        FROM (
            SELECT a.card_id,
                   count(DISTINCT (a.at AT TIME ZONE '{KL_TZ}')::date) AS distinct_days
            FROM attempts a
            WHERE a.user_id = %(uid)s
              AND a.correct AND a.hints_used = 0
              AND a.mode NOT IN ('pretest', 'drill')
            GROUP BY a.card_id
        ) m
        JOIN LATERAL (
            SELECT a.correct AS latest_correct, a.hints_used AS latest_hints
            FROM attempts a
            WHERE a.user_id = %(uid)s AND a.card_id = m.card_id
              AND a.mode NOT IN ('pretest', 'drill')
            ORDER BY a.at DESC LIMIT 1
        ) latest ON TRUE
        WHERE m.distinct_days >= 3
          AND latest.latest_correct AND latest.latest_hints = 0
    """


def topic_mastery(cur, user_id: int) -> list[dict]:
    """Per topic: mastered / total active cards. Mastery text states
    exactly what the code checks: 'Recalled correctly on 3 separate days.'"""
    cur.execute(
        f"""
        WITH mastery AS ({mastered_cards_sql()})
        SELECT d.topic, count(*) AS total, count(m.card_id) AS mastered
        FROM cards c
        JOIN documents d ON d.id = c.document_id
        LEFT JOIN mastery m ON m.card_id = c.id
        WHERE d.user_id = %(uid)s AND c.active AND d.kind = 'judgment'
        GROUP BY d.topic ORDER BY d.topic
        """,
        {"uid": user_id},
    )
    return [
        {"topic": r[0] or "Untagged", "total": r[1], "mastered": r[2]}
        for r in cur.fetchall()
    ]


def is_mastered(cur, user_id: int, card_id: int) -> bool:
    cur.execute(
        f"SELECT card_id FROM ({mastered_cards_sql()}) m WHERE m.card_id = %(card)s",
        {"uid": user_id, "card": card_id},
    )
    return cur.fetchone() is not None


def calibration_rows(cur, user_id: int) -> list[dict]:
    """Calibration per confidence level: rated, unhinted attempts only."""
    cur.execute(
        f"""
        SELECT a.confidence,
               count(*) AS n,
               count(*) FILTER (WHERE a.correct) AS correct
        FROM attempts a
        JOIN users u ON u.id = a.user_id
        WHERE a.user_id = %(uid)s AND u.role <> 'demo'
          AND a.confidence IS NOT NULL
          AND a.hints_used = 0
          AND a.mode NOT IN ('pretest', 'drill')
        GROUP BY a.confidence
        """,
        {"uid": user_id},
    )
    # display order is always Guess, Unsure, Sure — via the mapping,
    # never the raw TEXT (alphabetical would be guess < sure < unsure)
    order = {name: i for i, name in enumerate(CONFIDENCE_ORDER)}
    results = sorted(cur.fetchall(), key=lambda r: order.get(r[0], 99))
    rows = []
    for conf, n, correct in results:
        rows.append({
            "confidence": conf,
            "n": n,
            "correct": correct,
            "rate": (correct / n) if n else 0.0,
            "enough": n >= CALIBRATION_MIN_N,
        })
    return rows


def calibration_flags(rows: list[dict]) -> dict:
    """Overconfident: Sure accuracy < 70% (n >= 5).
    Underconfident: Guess accuracy > 60% (n >= 5)."""
    flags = {"overconfident": False, "underconfident": False}
    for r in rows:
        if not r["enough"]:
            continue
        if r["confidence"] == "sure" and r["rate"] < OVERCONFIDENT_SURE_ACCURACY:
            flags["overconfident"] = True
        if r["confidence"] == "guess" and r["rate"] > UNDERCONFIDENT_GUESS_ACCURACY:
            flags["underconfident"] = True
    return flags


def blind_spot_card_ids(cur, user_id: int) -> list[int]:
    """Cards answered Sure but graded wrong in the last 14 days."""
    cur.execute(
        f"""
        SELECT DISTINCT a.card_id
        FROM attempts a
        JOIN users u ON u.id = a.user_id
        WHERE a.user_id = %(uid)s AND u.role <> 'demo'
          AND a.confidence = 'sure' AND NOT a.correct
          AND a.hints_used = 0
          AND a.mode NOT IN ('pretest', 'drill')
          AND a.at >= now() - interval '{BLIND_SPOT_WINDOW_DAYS} days'
        """,
        {"uid": user_id},
    )
    return [r[0] for r in cur.fetchall()]


def order_due_cards(cards: list[dict], blind_spot_ids: list[int]) -> list[dict]:
    """Due blind-spot cards sort first in the daily queue. Never pulls a
    not-yet-due card forward (only reorders the due list given)."""
    blind = {c for c in blind_spot_ids}
    return sorted(cards, key=lambda c: 0 if c["card_id"] in blind else 1)
