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
