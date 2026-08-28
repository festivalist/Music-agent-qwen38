"""Optional LLM assist for ambiguous beets import prompts.

Speaks the OpenAI-compatible ``/chat/completions`` API (DeepSeek, OpenAI,
Ollama, ...). The LLM is *only* consulted for candidate-selection questions
("Which is correct?") and always fails soft: any error falls back to asking
the human. It can never trigger file moves on its own.
"""
from __future__ import annotations

import json
import logging
import re

import requests

from .config import LlmConfig

log = logging.getLogger("musik.llm")

SYSTEM_PROMPT = (
    "You are a music-metadata assistant inside a beets import session.\n"
    "Beets shows numbered candidate matches (with artist, title, year and a "
    "distance/similarity score) and asks which one is correct.\n"
    "Rules:\n"
    "- If exactly one candidate clearly matches the imported album/track "
    "(artist + title, ideally year), answer with that candidate's number.\n"
    "- If several are plausible, pick the best distance and say so in reason.\n"
    "- If no candidate is a good match, answer \"skip\".\n"
    "- Reply with ONLY JSON: {\"choice\": \"<number or skip>\", "
    "\"reason\": \"<one short sentence>\"}"
)

_ANSWER_RE = re.compile(r"\d+|skip", re.IGNORECASE)


class LlmAssist:
    """Wraps the chat API behind a single ``try_answer`` entry point."""

    def __init__(self, cfg: LlmConfig):
        self.cfg = cfg
        self.calls = 0

    @property
    def available(self) -> bool:
        return bool(self.cfg.api_key)

    # ------------------------------------------------------------------ API

    def try_answer(self, prompt: str, recent_output: str) -> str | None:
        """Return an answer for a beets prompt, or ``None`` to ask the human.

        ``recent_output`` is the tail of captured console output and contains
        the candidate table beets printed before asking.
        """
        if not self.available:
            return None
        if not self._gate(prompt, recent_output):
            return None

        payload = {
            "model": self.cfg.model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": (
                        f"Recent console output:\n{recent_output[-6000:]}\n\n"
                        f"Question: {prompt}"
                    ),
                },
            ],
            "temperature": 0,
        }
        try:
            resp = requests.post(
                f"{self.cfg.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.cfg.api_key}"},
                json=payload,
                timeout=30,
            )
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
            data = self._parse_json(content)
            choice = str(data.get("choice", "")).strip()
            if not _ANSWER_RE.fullmatch(choice):
                log.warning("LLM returned unusable choice: %r", choice)
                return None
            self.calls += 1
            log.info(
                "LLM answered %r -> %s (%s)", prompt, choice, data.get("reason", "")
            )
            return choice.lower()
        except Exception as exc:
            log.warning("LLM assist failed, falling back to human: %s", exc)
            return None

    # ------------------------------------------------------------- internals

    @staticmethod
    def _gate(prompt: str, recent_output: str) -> bool:
        """Engage only for candidate-selection questions with visible candidates."""
        p = prompt.lower()
        # Never auto-answer destructive/one-time questions.
        if any(w in p for w in ("duplicate", "apply changes", "move files", "copy files")):
            return False
        if not re.search(r"\b(which|number|select|choose)\b", p):
            return False
        # Require numbered candidate lines in the recent output. Candidate
        # lines look like "1. Artist - Name (year) [distance: ...]" (the dot
        # after the number is optional).
        return bool(re.search(r"^\s*\d+[.)]?\s+[\w'’]", recent_output, re.MULTILINE))

    @staticmethod
    def _parse_json(text: str) -> dict:
        text = (text or "").strip()
        if text.startswith("```"):
            text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", text).strip()
        match = re.search(r"\{.*\}", text, re.DOTALL)
        return json.loads(match.group(0) if match else text)
