"""Case recall trainer: cards, grading, hints, Leitner scheduling.

RULE: every cue and answer comes from CONFIRMED brief fields only. Cards
reference brief_fields by id (not copies), so edits to a brief update its
cards. No facts or principles are ever generated here.
"""

import re
from datetime import date, timedelta

from rapidfuzz import fuzz

STOPWORDS = {
    "pp", "public", "prosecutor", "pendakwa", "raya", "v", "lwn",
    "sdn", "bhd", "bank", "malaysia", "kerajaan", "anor", "ors",
}

SHORT_NAME_STRIP = [
    "public prosecutor v",
    "pp v",
    "pendakwa raya lwn",
    "pendakwa raya v",
    "v public prosecutor",
    "& anor",
    "& ors",
    "sdn bhd",
    "bhd",
]

BOX_GAPS_DAYS = {1: 1, 2: 2, 3: 4, 4: 7, 5: 14}
FUZZY_THRESHOLD = 85


# --- short name ---------------------------------------------------------------


def make_short_name(case_name: str) -> str:
    """Case name minus prosecutor/stopword noise: 'Public Prosecutor v
    Julasiri Akilmara' -> 'Julasiri Akilmara'."""
    name = (case_name or "").strip().lower()
    for pattern in SHORT_NAME_STRIP:
        name = name.replace(pattern + " ", " ")
        name = name.replace(" " + pattern, " ")
    name = name.strip(" ,")
    if not name:
        return (case_name or "").strip()
    # title-case words but keep lowercase connectors like 'v'
    connectors = {"v", "lwn", "dan", "and"}
    words = []
    for i, w in enumerate(name.split()):
        if i > 0 and w in connectors:
            words.append(w)
        else:
            words.append(w.capitalize())
    return " ".join(words)


# --- card creation (confirmed briefs only) ------------------------------------


def create_cards_for_brief(conn, document_id: int, brief_id: int) -> int:
    """Upsert the card set for a CONFIRMED brief. Returns cards created.

    One principle_to_case (ratio), one facts_to_case (facts), one
    issue_to_case per issue (max 3), one case_to_principle. Cards
    reference brief_fields by id. Learning history is never lost:
    card_state and attempts survive re-confirmation; cards whose source
    field no longer exists are marked inactive (excluded from sessions),
    not deleted.
    """
    with conn.cursor() as cur:
        cur.execute("SELECT status FROM briefs WHERE id = %s", (brief_id,))
        row = cur.fetchone()
        if row is None or row[0] != "confirmed":
            return 0

        cur.execute(
            "SELECT id, name, value FROM brief_fields WHERE brief_id = %s",
            (brief_id,),
        )
        fields = {r[1]: (r[0], r[2]) for r in cur.fetchall()}

        wanted: list[tuple[str, int]] = []  # (type, cue_field_id)
        ratio = fields.get("ratio")
        if ratio and ratio[1].strip():
            wanted.append(("principle_to_case", ratio[0]))
        facts = fields.get("facts")
        if facts and facts[1].strip():
            wanted.append(("facts_to_case", facts[0]))
        issues = [
            (r[0], r[2]) for r in _fields_by_prefix(cur, brief_id, "issue_") if r[1].strip()
        ]
        for field_id, _ in issues[:3]:
            wanted.append(("issue_to_case", field_id))
        case_name = fields.get("case_name")
        if case_name and case_name[1].strip():
            wanted.append(("case_to_principle", case_name[0]))
        # FEATURE_MIXED: facts -> topic card (only documents with a topic)
        from ratio.features import mixed_enabled

        if mixed_enabled():
            cur.execute(
                "SELECT topic FROM documents WHERE id = %s", (document_id,)
            )
            doc_topic = (cur.fetchone() or ("",))[0]
            if doc_topic.strip() and facts and facts[1].strip():
                wanted.append(("facts_to_topic", facts[0]))

        wanted_keys = {(card_type, cue_field_id) for card_type, cue_field_id in wanted}

        # everything still wanted becomes/exists as active
        for card_type, cue_field_id in wanted:
            cur.execute(
                """
                INSERT INTO cards (document_id, type, cue_field_id, active)
                VALUES (%s, %s, %s, TRUE)
                ON CONFLICT (document_id, type, cue_field_id)
                DO UPDATE SET active = TRUE
                """,
                (document_id, card_type, cue_field_id),
            )
        # cards whose source field is gone: deactivate, keep state and attempts
        cur.execute(
            "SELECT id, type, cue_field_id FROM cards WHERE document_id = %s AND active",
            (document_id,),
        )
        for card_id, card_type, cue_field_id in cur.fetchall():
            if (card_type, cue_field_id) not in wanted_keys:
                cur.execute(
                    "UPDATE cards SET active = FALSE WHERE id = %s", (card_id,)
                )
        return len(wanted)


def _fields_by_prefix(cur, brief_id: int, prefix: str) -> list[tuple[int, str, str]]:
    cur.execute(
        "SELECT id, name, value FROM brief_fields WHERE brief_id = %s AND name LIKE %s ORDER BY position",
        (brief_id, prefix + "%"),
    )
    return cur.fetchall()


# --- grading --------------------------------------------------------------------


def normalize_answer(text: str) -> str:
    text = text.lower()
    text = re.sub(r"[^\w\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def meaningful_tokens(text: str) -> list[str]:
    return [t for t in normalize_answer(text).split() if t not in STOPWORDS]


FUZZY_THRESHOLD = 85
UNIQUENESS_MARGIN = 10
MIN_TOKEN_LENGTH = 3


def _best_match(
    typed: str, candidates: list[tuple[int, str, str]]
) -> tuple[int | None, int, int]:
    """Score the typed answer against every case's names.

    candidates: (document_id, short_name, case_name) — all cases the user
    has cards for. Returns (best_document_id, best_score, second_score).
    Correct only when the target has the highest score, >= threshold, and
    beats the runner-up by >= UNIQUENESS_MARGIN; at least one matched
    token must be >= MIN_TOKEN_LENGTH chars.
    """
    tokens = meaningful_tokens(typed)
    if not tokens or not any(len(t) >= MIN_TOKEN_LENGTH for t in tokens):
        return None, 0, 0
    typed_norm = " ".join(tokens)
    scores: list[tuple[int, int]] = []  # (score, document_id)
    for doc_id, short_name, case_name in candidates:
        best = 0
        for target in (short_name, case_name):
            target_tokens = meaningful_tokens(target)
            if not target_tokens:
                continue
            score = fuzz.token_set_ratio(typed_norm, " ".join(target_tokens))
            best = max(best, score)
        scores.append((best, doc_id))
    if not scores:
        return None, 0, 0
    scores.sort(reverse=True)
    best_score, best_doc = scores[0]
    second_score = scores[1][0] if len(scores) > 1 else 0
    return best_doc, best_score, second_score


def grade_case_answer(
    typed: str, candidates: list[tuple[int, str, str]]
) -> tuple[bool, int | None]:
    """Uniqueness-graded answer: (correct, matched_document_id).

    Correct when (a) the target case has the highest score across all the
    user's cases, (b) that score >= 85, (c) it beats the second-best case
    by >= 10 points, and at least one typed token of length >= 3 matches.
    """
    best_doc, best_score, second_score = _best_match(typed, candidates)
    if best_doc is None:
        return False, None
    if best_score < FUZZY_THRESHOLD:
        return False, None
    if best_score - second_score < UNIQUENESS_MARGIN:
        return False, None
    return True, best_doc


# --- hints ------------------------------------------------------------------------
# Hint order: 1 initials -> 2 my hook (if present) -> 3 facts -> 4 reveal.
# Levels are semantic, not positional: hooks shift facts/reveal up one.
HINT_INITIALS = "initials"
HINT_HOOK = "my_hook"
HINT_FACTS = "facts"
HINT_REVEAL = "reveal"


def hint_initials(short_name: str) -> str:
    """'K___ J_ M___' style initials of the short name."""
    words = short_name.split()
    if not words:
        return ""
    parts = []
    for word in words:
        if len(word) <= 1:
            parts.append(word)
        else:
            parts.append(word[0].upper() + "_" * (len(word) - 1))
    return " ".join(parts)


def hint_sequence(card_type: str, my_hook: str) -> list[str]:
    """The hint ladder for a card: semantic levels in order.

    my_hook slots in after initials when present. facts is skipped for
    facts_to_case cards (the facts are the cue). reveal always last.
    """
    seq = [HINT_INITIALS]
    if my_hook.strip():
        seq.append(HINT_HOOK)
    if card_type != "facts_to_case":
        seq.append(HINT_FACTS)
    seq.append(HINT_REVEAL)
    return seq


def hint_after(seq: list[str], current: str) -> str | None:
    """The next hint in the ladder after `current`, or None at the end."""
    try:
        idx = seq.index(current)
    except ValueError:
        return seq[0] if seq else None
    return seq[idx + 1] if idx + 1 < len(seq) else None


# Scheduling hint classes: after initials or my hook the card keeps its box;
# after facts or reveal it drops to box 1.
SOFT_HINTS = {HINT_INITIALS, HINT_HOOK}


def hints_reached(seq: list[str], hints_used: int) -> str | None:
    """The hint level reached after `hints_used` requests along `seq`."""
    if hints_used <= 0:
        return None
    if hints_used > len(seq):
        return seq[-1] if seq else None
    return seq[hints_used - 1]


# --- scheduling (Leitner) -----------------------------------------------------------

CONFIDENCE_LEVELS = ("guess", "unsure", "sure")


def next_box(
    box: int,
    correct: bool,
    hints_used: int,
    hint_seq: list[str] | None = None,
    confidence: str | None = None,
) -> int:
    """Correct, no hints -> box +1. Correct after initials or my hook ->
    same box. After facts, reveal, or a wrong answer -> box 1.

    Confidence tweak: correct but "guess" keeps the box (no promotion for
    lucky guesses). "sure" + wrong already goes to box 1 (all wrongs do).

    hint_seq (the card's ladder) maps hints_used to a semantic level;
    when absent, the legacy positional rule applies (1 = soft, 2+ = hard).
    """
    if not correct:
        return 1
    # lucky guess: she says she was guessing — keep the box
    # (only when the confidence feature is on)
    from ratio.features import confidence_enabled

    if confidence_enabled() and confidence == "guess":
        return box
    if hint_seq is None:
        if hints_used >= 2:
            return 1
        if hints_used == 1:
            return box
        return min(box + 1, 5)
    level = hints_reached(hint_seq, hints_used)
    if level is None:
        return min(box + 1, 5)
    if level in SOFT_HINTS:
        return box
    return 1


def is_overconfident(correct: bool, confidence: str | None) -> bool:
    """Wrong while 'Sure' — the calibration signal."""
    return (not correct) and confidence == "sure"


def gap_days(box: int, exam_date: date | None, today: date | None = None) -> int:
    """Base gap by box: 1, 2, 4, 7, 14 days. With an exam date, cap every
    gap at max(1, round(0.2 * days_until_exam))."""
    gap = BOX_GAPS_DAYS.get(box, 14)
    if exam_date is not None:
        today = today or date.today()
        days_until = (exam_date - today).days
        cap = max(1, round(0.2 * days_until))
        gap = min(gap, cap)
    return gap


def next_due(box: int, exam_date: date | None, today: date | None = None) -> date:
    today = today or date.today()
    return today + timedelta(days=gap_days(box, exam_date, today))


# --- session ----------------------------------------------------------------------


def build_session(card_rows: list[dict]) -> list[dict]:
    """Today's session from due cards.

    Topic expansion: every topic with a due card includes at least one card
    for every case in that topic. Interleave: never two consecutive cards
    from the same case; topics mixed round-robin.
    """
    due_keys = {(c["document_id"]) for c in card_rows}
    topics = {}
    for c in card_rows:
        topics.setdefault(c["topic"], []).append(c)

    # expansion: one card per case in each due topic (any card of that case,
    # preferring ones already due)
    session: list[dict] = []
    seen: set[tuple[str, int]] = set()
    for topic, cards in topics.items():
        cases = {}
        for c in cards:
            cases.setdefault(c["document_id"], c)
        for doc_id, card in cases.items():
            if (topic, doc_id) not in seen:
                seen.add((topic, doc_id))
                session.append(card)

    # add any remaining due cards not already in the session
    chosen_ids = {c["card_id"] for c in session}
    for c in card_rows:
        if c["card_id"] not in chosen_ids:
            session.append(c)
            chosen_ids.add(c["card_id"])

    return interleave(session)


def interleave(cards: list[dict]) -> list[dict]:
    """Order so no two consecutive cards share a case, spreading cases as
    evenly as possible (pick from the longest remaining queue each turn)."""
    if len(cards) <= 1:
        return cards
    from collections import defaultdict

    by_case: dict[int, list[dict]] = defaultdict(list)
    for c in cards:
        by_case[c["document_id"]].append(c)

    result: list[dict] = []
    last_case = None
    while True:
        queues = [q for q in by_case.values() if q]
        if not queues:
            break
        pickable = [q for q in queues if q[0]["document_id"] != last_case]
        if not pickable:  # only one case left: cannot avoid adjacency
            q = queues[0]
        else:
            q = max(pickable, key=len)  # longest queue keeps spacing even
        result.append(q.pop(0))
        last_case = result[-1]["document_id"]
    return result
