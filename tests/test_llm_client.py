import pytest

from backend.errors import is_billing_error
from backend.llm import get_client


def test_client_requires_a_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        get_client()


def test_client_reads_the_key_and_optional_workspace(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.delenv("ANTHROPIC_WORKSPACE_ID", raising=False)
    assert get_client().api_key == "sk-ant-test"

    monkeypatch.setenv("ANTHROPIC_WORKSPACE_ID", "wrkspc_1")
    assert get_client().default_headers["anthropic-workspace-id"] == "wrkspc_1"


class _Error(Exception):
    def __init__(self, message, status_code):
        super().__init__(message)
        self.status_code = status_code


def test_exhausted_quota_reads_as_paused_but_plain_errors_do_not():
    assert is_billing_error(_Error("Your credit balance is too low", 400))
    assert is_billing_error(_Error("You exceeded your current quota", 429))
    assert is_billing_error(_Error("plan limit exceeded", 432))
    assert not is_billing_error(_Error("Too many requests", 429))
    assert not is_billing_error(_Error("Internal error", 500))

