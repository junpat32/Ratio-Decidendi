"""Feature flags, env-driven and read at request time.

A flag is ON only if its env var is explicitly "on" / "1" / "true" / "yes"
(case-insensitive). If unset: OFF when APP_ENV=production, ON otherwise —
features are enabled for local development and tests, but stay dark in
production until deliberately switched on.

When a flag is off, its nav links are hidden and its routes return 404.
"""

import os

_ON_VALUES = ("on", "1", "true", "yes")


def _is_on(var_name: str) -> bool:
    value = os.environ.get(var_name, "").strip().lower()
    if value:
        return value in _ON_VALUES
    # unset: on locally, off in production
    return os.environ.get("APP_ENV", "").strip().lower() != "production"


def confidence_enabled() -> bool:
    """FEATURE_CONFIDENCE: confidence picker, lucky-guess scheduling rule
    and the calibration panel."""
    return _is_on("FEATURE_CONFIDENCE")


def confidence_enabled_jinja() -> bool:
    """Jinja-visible alias for templates."""
    return confidence_enabled()


def slides_enabled() -> bool:
    """FEATURE_SLIDES: lecture slide decks (upload, extraction, review,
    slide cards, pre-lecture mode)."""
    return _is_on("FEATURE_SLIDES")


def mixed_enabled() -> bool:
    """FEATURE_MIXED: 'Which law applies?' mixed practice (facts_to_topic
    cards, mixed sessions, chaining, topic metrics)."""
    return _is_on("FEATURE_MIXED")


def problems_enabled() -> bool:
    """FEATURE_PROBLEMS: problem-question practice (checklists, AI issue
    spotting against her confirmed bank, feedback)."""
    return _is_on("FEATURE_PROBLEMS")


def calibration_enabled() -> bool:
    """FEATURE_CALIBRATION: E1-E3 — one-tap confidence buttons, mastery
    (successive relearning), calibration table, blind spots."""
    return _is_on("FEATURE_CALIBRATION")


def case_map_enabled() -> bool:
    """FEATURE_CASE_MAP: E4 — grounded case links and the topic map."""
    return _is_on("FEATURE_CASE_MAP")
