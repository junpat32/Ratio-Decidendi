"""Feature flags (env-driven, read at request time so tests can toggle)."""

import os


def confidence_enabled() -> bool:
    """FEATURE_CONFIDENCE: confidence picker, lucky-guess scheduling rule
    and the calibration panel. Unset or anything but 'off'/'0'/'false'
    means ON (the current default behaviour)."""
    value = os.environ.get("FEATURE_CONFIDENCE", "").strip().lower()
    return value not in ("off", "0", "false", "no")


def confidence_enabled_jinja() -> bool:
    """Jinja-visible alias for templates."""
    return confidence_enabled()
