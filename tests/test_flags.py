"""Flag default semantics: explicit on-values, unset→off in production,
unset→on locally. Route/nav gating is covered per-feature."""

import pytest


@pytest.mark.parametrize("value", ["on", "1", "true", "yes", "ON", "Yes"])
def test_explicit_on_values(value, monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("FEATURE_CONFIDENCE", value)
    from ratio import features
    assert features.confidence_enabled() is True


@pytest.mark.parametrize("value", ["off", "0", "false", "no", "maybe", "anything"])
def test_explicit_off_values(value, monkeypatch):
    monkeypatch.setenv("FEATURE_CONFIDENCE", value)
    from ratio import features
    assert features.confidence_enabled() is False


def test_unset_off_in_production(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("FEATURE_CONFIDENCE", raising=False)
    from ratio import features
    assert features.confidence_enabled() is False


def test_unset_on_locally(monkeypatch):
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("FEATURE_CONFIDENCE", raising=False)
    from ratio import features
    assert features.confidence_enabled() is True


def test_production_but_explicitly_on(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("FEATURE_SLIDES", "on")
    monkeypatch.setenv("FEATURE_CONFIDENCE", "on")
    from ratio import features
    assert features.slides_enabled() is True
    assert features.confidence_enabled() is True


def test_local_unset_slides_on(monkeypatch):
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("FEATURE_SLIDES", raising=False)
    from ratio import features
    assert features.slides_enabled() is True
