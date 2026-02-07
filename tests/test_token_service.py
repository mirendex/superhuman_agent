import pytest

import src.services.token_service as token_module
from src.services.token_service import TokenService


class DummyEncoder:
    def encode(self, text):
        return list(text)


def test_count_tokens_empty(monkeypatch):
    monkeypatch.setattr(token_module, "_get_tiktoken_encoder", lambda: DummyEncoder())
    service = TokenService()
    assert service.count_tokens("") == 0


def test_count_tokens_non_empty(monkeypatch):
    monkeypatch.setattr(token_module, "_get_tiktoken_encoder", lambda: DummyEncoder())
    service = TokenService()
    assert service.count_tokens("abc") == 3