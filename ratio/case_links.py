"""Grounded case-link suggestions (FEATURE_CASE_MAP) — E4.

Deterministic: citation and party-name matching between HER documents.
Every suggestion carries evidence: a paragraph number and a verbatim
quote from the citing document. No LLM. Never stores a link without a
matching paragraph. Upsert, never delete: confirmed/edited/rejected links
are untouched by re-runs.
"""

import re

from rapidfuzz import fuzz

COURT_RANK = {"federal": 5, "court of appeal": 4, "high": 3, "sessions": 2, "magistrates": 1}

GENERIC_PARTIES = {
    "public prosecutor", "pp", "pendakwa raya", "kerajaan malaysia",
    "government of malaysia", "ketua pengarah", "ketua pengarah kastam",
    "& ors", "dan lain-lain", "& anor",
}

FUZZ_NAME_THRESHOLD = 92
SAME_PROCEEDINGS_THRESHOLD = 90


def normalise_citation(citation: str) -> str:
    """Uppercase, collapse whitespace."""
    return re.sub(r"\s+", " ", (citation or "").strip().upper())


def normalise_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip()).lower()


def split_parties(case_name: str) -> list[str]:
    """Split on ' v ', ' v. ', ' lwn ' and return distinctive parties."""
    parts = re.split(r"\s+v\.?\s+|\s+lwn\s+", case_name or "", flags=re.IGNORECASE)
    parties = []
    for part in parts:
        cleaned = re.sub(r",.*$", "", part).strip().lower()
        # drop "& ors"-style tails
        for generic in ("& ors", "& anor", "dan lain-lain"):
            cleaned = cleaned.replace(generic, "").strip()
        if not cleaned:
            continue
        # generic parties never count
        if any(g in cleaned for g in GENERIC_PARTIES):
            continue
        if len(cleaned.replace(" ", "")) >= 8:  # distinctive: 8+ chars
            parties.append(cleaned)
    return parties


def distinctive_parties(case_name: str) -> list[str]:
    return split_parties(case_name)


def citation_suggestion(citing_paras: list[dict], cited_citation: str) -> tuple[int, str] | None:
    """(para_no, quote) when the cited citation appears exactly in a
    paragraph of the citing document, else None."""
    target = normalise_citation(cited_citation)
    if not target:
        return None
    for para in citing_paras:
        if target in normalise_citation(para["text"]):
            quote = make_quote(para["text"], target)
            return para["para_no"], quote
    return None


def name_suggestion(citing_paras: list[dict], cited_case_name: str) -> tuple[int, str] | None:
    """(para_no, quote) via distinctive-party matching (partial_ratio
    >= 92) against the paragraphs."""
    parties = split_parties(cited_case_name)
    if not parties:
        return None
    for para in citing_paras:
        text_n = normalise_text(para["text"])
        for party in parties:
            if fuzz.partial_ratio(party, text_n) >= FUZZ_NAME_THRESHOLD:
                # quote around the matching party
                quote = make_quote(para["text"], party)
                return para["para_no"], quote
    return None


def make_quote(para_text: str, matched_fragment: str, max_words: int = 30,
               min_words: int = 5, context_before: int = 4) -> str:
    """A 5-30 word quote covering the matched fragment, with a few words
    of context before it (a bare report citation like '[2026] 1 MLJ 42'
    reads better with the case name that precedes it)."""
    words = para_text.split()
    if not words:
        return ""
    n = len(words)
    fragment_words = matched_fragment.split()
    fw = [w.lower().strip(".,;:") for w in fragment_words]
    lowered = [w.lower().strip(".,;:") for w in words]
    # best window start: most fragment words matched in sequence
    start, best = 0, -1
    for i in range(n):
        score = sum(
            1 for j, fw_word in enumerate(fw)
            if i + j < n and lowered[i + j] == fw_word
        )
        if score > best:
            best = score
            start = i
    # back up for context, not past the paragraph start
    start = max(0, start - context_before)
    length = max(min_words, len(fragment_words) + context_before,
                 min(max_words, len(fw) + context_before + 4))
    end = min(start + length, n)
    if end - start < min_words:
        end = min(start + min_words, n)
        start = max(0, end - min_words)
    return " ".join(words[start:end])


def same_proceedings(a_parties: list[str], b_parties: list[str]) -> bool:
    """Two documents share the same distinctive parties (token_set_ratio
    >= 90 on the joined party sets)."""
    joined_a = " ".join(a_parties)
    joined_b = " ".join(b_parties)
    if not joined_a or not joined_b:
        return False
    return fuzz.token_set_ratio(joined_a, joined_b) >= SAME_PROCEEDINGS_THRESHOLD


def court_rank(court: str) -> int:
    c = (court or "").lower()
    for name, rank in COURT_RANK.items():
        if name in c:
            return rank
    return 0


def same_proceedings_direction(from_doc: dict, to_doc: dict) -> tuple[int, int] | None:
    """(from_document_id, to_document_id) directed from the higher court
    to the lower; same level: later decided_on -> earlier. None if
    indistinguishable."""
    ra, rb = court_rank(from_doc["court"]), court_rank(to_doc["court"])
    if ra != rb:
        if ra > rb:
            return from_doc["id"], to_doc["id"]
        return to_doc["id"], from_doc["id"]
    da = from_doc.get("decided_on") or date_min()
    db = to_doc.get("decided_on") or date_min()
    if da != db:
        if da > db:
            return from_doc["id"], to_doc["id"]
        return to_doc["id"], from_doc["id"]
    return from_doc["id"], to_doc["id"]


def date_min():
    from datetime import date

    return date(1970, 1, 1)
