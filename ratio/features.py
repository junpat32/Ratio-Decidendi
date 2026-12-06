"""Feature flags, env-driven and read at request time.

A flag is ON only if its env var is explicitly "on" / "1" / "true" / "yes"
(case-insensitive). If unset: OFF when APP_ENV=production, ON otherwise —
features are enabled for local development and tests, but stay dark in
production until deliberately switched on.

When a flag is off, its nav links are hidden and its routes return 404.

Flag inventory (what each controls, and its dependencies):

- FEATURE_CONFIDENCE — the Phase A confidence system: the Guess/Unsure/
  Sure radio pickers on recall cards, the lucky-guess scheduling rule
  (a correct 'guess' keeps the box), and the Phase A calibration panel
  (10-answers interpretation line) on the progress page. Depends on:
  nothing (attempts.confidence column, Phase A).
- FEATURE_SLIDES — lecture slide decks: upload with image-only rejection,
  per-slide grounded extraction, slide review, slide cards (AI-graded
  rules/definitions, self-graded statutes, case mentions), pre-lecture
  mode. Depends on: LLM settings (extraction + grading reuse LLMClient).
- FEATURE_MIXED — 'Which law applies?' mixed practice: facts_to_topic
  cards (created on confirm + backfill), mixed sessions with topic/
  subject interleaving, chaining to facts_to_case, first-attempt
  accuracy metrics. Depends on: documents.topic being set (the review
  header tags); cards from FEATURE_SLIDES are unaffected.
- FEATURE_PROBLEMS — problem-question practice: pasted questions, the
  grounded issue checklist (linked ONLY to her confirmed cases and
  slide rules), templated answer feedback with overrides, practice
  metrics. Depends on: confirmed judgment briefs and (optionally)
  confirmed slide rules from FEATURE_SLIDES.
- FEATURE_CALIBRATION — Phase E E1-E3: one-tap confidence buttons in
  drill and mixed modes, mastery (correct unhinted recall on 3 separate
  KL days, latest attempt correct and unhinted), the E3 calibration
  table with over/underconfident flags, blind-spot-first ordering.
  Overlaps FEATURE_CONFIDENCE (both write attempts.confidence; the
  Phase A panel is FEATURE_CONFIDENCE's, the E3 panel is this flag's).
  Depends on: attempts.confidence (written by either flag's UI).
- FEATURE_CASE_MAP — Phase E E4: grounded case link suggestions
  (citation + party matching, same_proceedings by court rank), the
  case page Connections section, the SVG topic map, backfill-case-links.
  Depends on: documents.topic (the topic map), citations and case names
  in confirmed brief fields.

The production flag set (every study-system feature ON) is documented in
docs/RELEASE.md. Tests import PRODUCTION_FLAG_SET to boot the app with
exactly it.
"""

import os

_ON_VALUES = ("on", "1", "true", "yes")

# The production flag set: every study-system feature deliberately ON.
PRODUCTION_FLAG_SET = {
    "FEATURE_CONFIDENCE": "on",
    "FEATURE_SLIDES": "on",
    "FEATURE_MIXED": "on",
    "FEATURE_PROBLEMS": "on",
    "FEATURE_CALIBRATION": "on",
    "FEATURE_CASE_MAP": "on",
}


def _is_on(var_name: str) -> bool:
    value = os.environ.get(var_name, "").strip().lower()
    if value:
        return value in _ON_VALUES
    # unset: on locally, off in production
    return os.environ.get("APP_ENV", "").strip().lower() != "production"


def confidence_enabled() -> bool:
    """FEATURE_CONFIDENCE (see module docstring for scope)."""
    return _is_on("FEATURE_CONFIDENCE")


def confidence_enabled_jinja() -> bool:
    """Jinja-visible alias for templates."""
    return confidence_enabled()


def slides_enabled() -> bool:
    """FEATURE_SLIDES (see module docstring for scope)."""
    return _is_on("FEATURE_SLIDES")


def mixed_enabled() -> bool:
    """FEATURE_MIXED (see module docstring for scope)."""
    return _is_on("FEATURE_MIXED")


def problems_enabled() -> bool:
    """FEATURE_PROBLEMS (see module docstring for scope)."""
    return _is_on("FEATURE_PROBLEMS")


def calibration_enabled() -> bool:
    """FEATURE_CALIBRATION (see module docstring for scope)."""
    return _is_on("FEATURE_CALIBRATION")


def case_map_enabled() -> bool:
    """FEATURE_CASE_MAP (see module docstring for scope)."""
    return _is_on("FEATURE_CASE_MAP")
