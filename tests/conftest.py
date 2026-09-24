import pytest


@pytest.fixture(autouse=True)
def enable_legacy_research_tests(request, monkeypatch):
    if request.module.__name__ in {"test_normalization", "test_resolutions"}:
        monkeypatch.setenv("BUILDFLOW_RESEARCH_MODE", "1")
