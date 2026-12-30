"""No test may ask the real internet: its result would depend on other people's servers."""
import pytest
import requests


@pytest.fixture(autouse=True)
def no_internet(monkeypatch):
    asked = []

    def refuse(self, request, **kw):
        asked.append(request.url.split("?")[0])
        raise requests.ConnectionError("no internet in tests")
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", refuse)
    yield
    assert not asked, f"this test asked the real internet: {asked}"
