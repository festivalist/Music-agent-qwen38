"""Path intake: parse dropped/pasted lines and clipboard text into paths.

Windows Terminal (and most modern terminals) insert the quoted path of a
dragged file/folder at the cursor position, so a dropped line may look like:

    "F:\\Downloads\\My Album"  F:\\other folder

This module turns such lines (or clipboard text) into validated path lists.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

_PATH_RE = re.compile(r'"([^"]+)"|(\S+)')


@dataclass
class IntakeResult:
    existing: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.existing)


def parse_line(line: str) -> list[str]:
    """Extract path tokens from one line (quoted or bare, any mix)."""
    line = line.strip()
    if not line:
        return []
    parts = _PATH_RE.findall(line)
    return [a or b for a, b in parts]


def validate_paths(paths: list[str]) -> IntakeResult:
    """Split paths into existing / missing (deduplicated, order kept)."""
    result = IntakeResult()
    seen: set[str] = set()
    for p in paths:
        # Normalise to a canonical key for de-duplication.
        key = os.path.normcase(os.path.normpath(p))
        if key in seen:
            continue
        seen.add(key)
        (result.existing if os.path.exists(p) else result.missing).append(p)
    return result


def read_clipboard_paths() -> IntakeResult:
    """Read clipboard text and extract all existing file/dir paths.

    Works with plain copies, "Copy as path" output (possibly multiple lines),
    or Explorer multi-selection copies.
    """
    import pyperclip  # imported lazily so the rest of musik works without it

    try:
        text = pyperclip.paste() or ""
    except Exception as exc:  # pyperclip raises on headless/broken clipboards
        raise RuntimeError(f"could not read clipboard: {exc}") from exc

    paths: list[str] = []
    for line in text.splitlines():
        paths.extend(parse_line(line))
    return validate_paths(paths)


def drop_mode_prompt() -> str:
    """Banner shown when entering interactive drop mode."""
    return (
        "musik drop mode - drag & drop folders/files into this window,\n"
        "then press Enter. Each line is imported immediately.\n"
        "(In Windows Terminal, dropping inserts the path at the cursor.)\n"
        "Press Enter on an empty line to quit."
    )
