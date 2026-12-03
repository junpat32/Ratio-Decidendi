"""'Which law applies?' mixed practice (FEATURE_MIXED).

facts_to_topic cards: cue = a confirmed facts quote, answer = the
document's topic. Sessions draw due cards across ALL subjects, choosing
from up to 8 topic options (correct + distractors, other subjects first).
GROUNDING: the cue is the confirmed, quote-checked facts field; nothing is
generated.
"""

import random

from rapidfuzz import fuzz

MIN_DISTINCT_TOPICS = 3
MAX_OPTIONS = 8


def eligible_for_topic_cards(doc_row) -> bool:
    """Only documents with a topic qualify for facts_to_topic cards."""
    return bool((doc_row.get("topic") or "").strip())


def topic_options(topics_by_doc: dict[int, dict], correct_doc_id: int,
                  rng: random.Random | None = None) -> list[str]:
    """Up to MAX_OPTIONS topic options for the select list.

    topics_by_doc: {doc_id: {"topic": ..., "subject": ...}}. Distractors
    come from other subjects first, then the correct topic's own subject.
    The correct topic is always present; no duplicates.
    """
    rng = rng or random.Random()
    correct = topics_by_doc[correct_doc_id]
    correct_topic = correct["topic"]
    correct_subject = correct["subject"]

    other_subject: set[str] = set()
    same_subject: set[str] = set()
    for doc_id, info in topics_by_doc.items():
        if doc_id == correct_doc_id:
            continue
        if not info["topic"]:
            continue
        if info["subject"] == correct_subject:
            same_subject.add(info["topic"])
        else:
            other_subject.add(info["topic"])
    # the correct topic itself never appears as a distractor
    other_subject.discard(correct_topic)
    same_subject.discard(correct_topic)

    distractor_pool = list(other_subject) + list(same_subject)
    rng.shuffle(distractor_pool)
    options = distractor_pool[: MAX_OPTIONS - 1]
    options.append(correct_topic)
    rng.shuffle(options)
    # deduplicate while preserving order (topics are unique by construction)
    seen: set[str] = set()
    unique = [o for o in options if not (o in seen or seen.add(o))]
    return unique


def distinct_topics(doc_rows: list[dict]) -> int:
    """Number of distinct non-empty topics."""
    return len({(r.get("topic") or "").strip() for r in doc_rows} - {""})


def grade_topic_answer(typed: str, correct_topic: str) -> bool:
    """Topic answers come from a select list, so an exact (normalised)
    match suffices; a light fuzzy tolerance handles stray whitespace."""
    from ratio.verify import normalize as _n

    return _n(typed) == _n(correct_topic)


def interleave_mixed(cards: list[dict]) -> list[dict]:
    """Order a mixed session: never more than 2 consecutive cards from the
    same topic, and never 2 consecutive from the same subject when
    avoidable.

    Greedy pass: at each step pick from the queue whose subject differs
    from the previous card, preferring the longest remaining queue, and
    avoiding a third consecutive same-topic card.
    """
    if len(cards) <= 2:
        return cards

    remaining = list(cards)
    result: list[dict] = []
    last_topic_run = 0
    while remaining:
        prev = result[-1] if result else None
        candidates = remaining
        if prev is not None:
            # avoid same subject when other options exist
            other_subject = [c for c in remaining if c["subject"] != prev["subject"]]
            if other_subject:
                candidates = other_subject
            # avoid a third consecutive same-topic card
            if last_topic_run >= 2:
                other_topic = [c for c in candidates if c["topic"] != prev["topic"]]
                if other_topic:
                    candidates = other_topic
        pick = max(candidates, key=lambda c: _queue_len(remaining, c))
        result.append(pick)
        remaining.remove(pick)
        if prev is not None and pick["topic"] == prev["topic"]:
            last_topic_run += 1
        else:
            last_topic_run = 1
    return result


def _queue_len(remaining: list[dict], card: dict) -> int:
    """Remaining cards sharing this card's topic (spreading heuristic)."""
    return sum(1 for c in remaining if c["topic"] == card["topic"])
