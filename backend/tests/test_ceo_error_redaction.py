import logging
from urllib.error import URLError

import pytest

from titan.llm import ceo


def test_provider_error_is_not_exposed(monkeypatch, caplog):
    monkeypatch.delenv("TITAN_SECRET_GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    marker = "synthetic-sensitive-provider-detail"

    def fail(*args, **kwargs):
        raise URLError(marker)

    monkeypatch.setattr(ceo, "urlopen", fail)
    with caplog.at_level(logging.WARNING), pytest.raises(ceo.CEOUnavailable) as caught:
        ceo.answer("dummy-key", "test", None, {}, [])
    assert str(caught.value) == "Executive answer unavailable"
    assert marker not in caplog.text
    assert all(record.exc_info is None for record in caplog.records if record.name == ceo.__name__)
