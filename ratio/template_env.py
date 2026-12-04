"""One shared Jinja2 template environment for every router.

All feature flags from ratio.features are registered as globals
automatically, so new flags never need edits in multiple places. Routers
that previously built their own Jinja2Templates now call
shared_templates().
"""

import inspect
from pathlib import Path

from fastapi.templating import Jinja2Templates

import ratio.features as features

TEMPLATES_DIR = Path(__file__).parent.parent / "templates"

_env: Jinja2Templates | None = None


def _flag_functions() -> dict[str, callable]:
    """Every public *_enabled() predicate in ratio.features."""
    return {
        name: fn
        for name, fn in inspect.getmembers(features, inspect.isfunction)
        if name.endswith("_enabled") and not name.startswith("_")
    }


def shared_templates() -> Jinja2Templates:
    """The shared environment: one Jinja2Templates instance, flags pre-registered."""
    global _env
    if _env is None:
        _env = Jinja2Templates(directory=str(TEMPLATES_DIR))
        for name, fn in _flag_functions().items():
            _env.env.globals[name] = fn
    return _env
