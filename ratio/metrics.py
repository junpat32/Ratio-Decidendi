"""Metrics queries: real-user activity only.

Demo traffic (role=demo) is excluded from every metric — the demo account
shares one user row, so its events would swamp her numbers.
"""

from datetime import datetime


def events_excluding_demo(cur, user_id: int | None = None) -> list[tuple]:
    """Events for real users, optionally one user. Demo rows excluded."""
    if user_id is not None:
        cur.execute(
            """
            SELECT e.type, e.payload, e.at FROM events e
            JOIN users u ON u.id = e.user_id
            WHERE e.user_id = %s AND u.role <> 'demo'
            ORDER BY e.at
            """,
            (user_id,),
        )
    else:
        cur.execute(
            """
            SELECT e.type, e.payload, e.at FROM events e
            JOIN users u ON u.id = e.user_id
            WHERE u.role <> 'demo'
            ORDER BY e.at
            """
        )
    return cur.fetchall()


def daily_first_attempt_recall(cur, user_id: int, days: int = 14) -> list[dict]:
    """First-attempt recall rate per day for a real user (demo writes no
    attempts, but this also explicitly excludes demo users' rows)."""
    cur.execute(
        """
        SELECT to_char(a.at, 'YYYY-MM-DD') AS day,
               count(*) FILTER (WHERE a.first_attempt AND a.mode <> 'drill') AS first_total,
               count(*) FILTER (WHERE a.first_attempt AND a.mode <> 'drill' AND a.correct) AS first_correct
        FROM attempts a
        JOIN users u ON u.id = a.user_id
        WHERE a.user_id = %s AND u.role <> 'demo'
        GROUP BY 1 ORDER BY 1 DESC LIMIT %s
        """,
        (user_id, days),
    )
    return [
        {"day": r[0], "total": r[1], "correct": r[2],
         "rate": (r[2] / r[1]) if r[1] else 0.0}
        for r in cur.fetchall()
    ]


def grader_override_rate(cur, user_id: int) -> dict:
    """How often she overruled the AI grader on case_to_principle cards."""
    cur.execute(
        """
        SELECT count(*) FILTER (WHERE ai_decision IS NOT NULL) AS ai_graded,
               count(*) FILTER (WHERE overridden) AS overridden,
               count(*) FILTER (WHERE overridden AND final_decision) AS to_correct,
               count(*) FILTER (WHERE overridden AND NOT final_decision) AS to_wrong
        FROM attempts a
        JOIN users u ON u.id = a.user_id
        WHERE a.user_id = %s AND u.role <> 'demo'
        """,
        (user_id,),
    )
    r = cur.fetchone()
    ai_graded, overridden, to_correct, to_wrong = r
    return {
        "ai_graded": ai_graded,
        "overridden": overridden,
        "override_rate": (overridden / ai_graded) if ai_graded else 0.0,
        "overridden_to_correct": to_correct,
        "overridden_to_wrong": to_wrong,
    }


def calibration(cur, user_id: int) -> list[dict]:
    """For each confidence level: how often she was actually right."""
    cur.execute(
        """
        SELECT a.confidence,
               count(*) AS total,
               count(*) FILTER (WHERE a.correct) AS correct
        FROM attempts a
        JOIN users u ON u.id = a.user_id
        WHERE a.user_id = %s AND u.role <> 'demo'
          AND a.confidence IS NOT NULL AND a.mode <> 'drill'
        GROUP BY 1 ORDER BY 1
        """,
        (user_id,),
    )
    return [
        {"confidence": r[0], "total": r[1], "correct": r[2],
         "rate": (r[2] / r[1]) if r[1] else 0.0}
        for r in cur.fetchall()
    ]


def sure_wrong_cards(cur, user_id: int, limit: int = 10) -> list[dict]:
    """Cards she got wrong while 'Sure' — the overconfidence list."""
    cur.execute(
        """
        SELECT ca.id, d.short_name, ca.type, a.at
        FROM attempts a
        JOIN cards ca ON ca.id = a.card_id
        JOIN documents d ON d.id = ca.document_id
        JOIN users u ON u.id = a.user_id
        WHERE a.user_id = %s AND u.role <> 'demo'
          AND a.overconfident AND a.mode <> 'drill'
        ORDER BY a.at DESC LIMIT %s
        """,
        (user_id, limit),
    )
    return [
        {"card_id": r[0], "short_name": r[1] or "(unnamed)", "type": r[2],
         "at": r[3]} for r in cur.fetchall()
    ]


def mixed_topic_accuracy(cur, user_id: int) -> dict:
    """First-attempt accuracy for facts_to_topic cards, overall and by
    subject. Excludes demo and drill/mixed-mode double counting: only
    first attempts count."""
    cur.execute(
        """
        SELECT d.subject,
               count(*) FILTER (WHERE a.first_attempt) AS total,
               count(*) FILTER (WHERE a.first_attempt AND a.correct) AS correct
        FROM attempts a
        JOIN cards ca ON ca.id = a.card_id
        JOIN documents d ON d.id = ca.document_id
        JOIN users u ON u.id = a.user_id
        WHERE a.user_id = %s AND u.role <> 'demo'
          AND ca.type = 'facts_to_topic' AND a.mode <> 'drill'
        GROUP BY 1
        """
    ,
        (user_id,),
    )
    by_subject = {}
    total = correct = 0
    for subject, t, c in cur.fetchall():
        by_subject[subject or "Untagged"] = {"total": t, "correct": c,
                                             "rate": (c / t) if t else 0.0}
        total += t
        correct += c
    return {
        "by_subject": by_subject,
        "total": total,
        "correct": correct,
        "rate": (correct / total) if total else 0.0,
    }


def problems_stats(cur, user_id: int) -> dict:
    """Problem practice: attempts, average issues spotted, most-missed
    linked items. Excludes demo by user filter."""
    attempts = 0
    spotted_total = 0
    spotted_count = 0
    cur.execute(
        "SELECT pa.id, pa.ai_result_json, pa.overrides_json, pa.fallback "
        "FROM problem_attempts pa "
        "JOIN problems p ON p.id = pa.problem_id WHERE p.user_id = %s",
        (user_id,),
    )
    rows = cur.fetchall()
    attempts = len(rows)
    for attempt_id, ai_json, overrides_json, fallback in rows:
        if fallback or not ai_json:
            continue
        marks = ai_json if isinstance(ai_json, dict) else {}
        overrides = overrides_json or {}
        for issue_id, m in marks.items():
            if str(issue_id) in (overrides or {}):
                continue  # overridden: she says she covered it
            if m.get("spotted") in ("yes",):
                spotted_total += 1
            spotted_count += 1
    # most-missed linked items: issues marked 'no'/'partly' for spotted
    cur.execute(
        """
        SELECT i.linked_kind, i.linked_id, count(*) AS missed
        FROM problem_attempts pa
        JOIN problems p ON p.id = pa.problem_id
        CROSS JOIN LATERAL jsonb_each_text(pa.ai_result_json) AS m(issue_id, mark)
        JOIN problem_issues i ON i.problem_id = pa.problem_id
              AND i.id::text = m.issue_id AND i.active
        WHERE p.user_id = %s AND pa.fallback = FALSE
          AND (m.mark::jsonb->>'spotted') IN ('no', 'partly')
        GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 5
        """,
        (user_id,),
    )
    missed = [(r[0], r[1], r[2]) for r in cur.fetchall()]
    return {
        "attempts": attempts,
        "avg_spotted": (spotted_total / spotted_count) if spotted_count else 0.0,
        "most_missed": missed,
    }
