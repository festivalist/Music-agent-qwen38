"""LLM gating and answer parsing (no network involved)."""
import os

from musik.config import LlmConfig
from musik.llm import LlmAssist


def cfg_with_key(monkeypatch, key="sk-test"):
    monkeypatch.setenv("TEST_LLM_KEY", key)
    return LlmConfig(api_key_env="TEST_LLM_KEY")


def cfg_without_key():
    return LlmConfig(api_key_env="MUSIK_LLM_API_KEY_UNSET_XYZ")


CANDIDATES = (
    "1. Queen, A Day At The Races (1975) [distance: 0.03]\n"
    "2. Queen, News (1977) [distance: 0.41]"
)


def test_gate_engages_on_candidate_question():
    assert LlmAssist._gate("Which is correct? ", CANDIDATES)


def test_gate_rejects_non_selection_prompts():
    assert not LlmAssist._gate("Apply changes? ", CANDIDATES)
    assert not LlmAssist._gate("Duplicate: keep both? ", CANDIDATES)
    assert not LlmAssist._gate("Move files automatically? ", CANDIDATES)


def test_gate_rejects_without_candidates():
    assert not LlmAssist._gate("Which is correct? ", "no numbered lines here")


def test_parse_json_plain():
    assert LlmAssist._parse_json('{"choice": "2", "reason": "year matches"}')["choice"] == "2"


def test_parse_json_fenced_and_prose():
    text = 'Sure! Here is my answer:\n```json\n{"choice": "skip", "reason": "no match"}\n```\nDone.'
    assert LlmAssist._parse_json(text)["choice"] == "skip"


def test_try_answer_none_without_key(monkeypatch):
    assist = LlmAssist(cfg_without_key())
    assert not assist.available
    assert assist.try_answer("Which is correct? ", CANDIDATES) is None


def test_try_answer_unusable_choice_returns_none(monkeypatch):
    import musik.llm as llm_mod

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": '{"choice": "banana"}'}}]}

    monkeypatch.setattr(llm_mod.requests, "post", lambda *a, **k: FakeResponse())
    assist = LlmAssist(cfg_with_key(monkeypatch))
    assert assist.try_answer("Which is correct? ", CANDIDATES) is None


def test_try_answer_valid_choice(monkeypatch):
    import musik.llm as llm_mod

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": '{"choice": "1", "reason": "best"}'}}]}

    monkeypatch.setattr(llm_mod.requests, "post", lambda *a, **k: FakeResponse())
    assist = LlmAssist(cfg_with_key(monkeypatch))
    assert assist.try_answer("Which is correct? ", CANDIDATES) == "1"
    assert assist.calls == 1
