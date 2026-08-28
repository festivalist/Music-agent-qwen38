"""Beets import orchestration for musik (beets 2.13 API).

Bootstraps beets' global state with the project config, runs imports through
a :class:`MusikImportSession` (a ``TerminalImportSession`` subclass), and
optionally lets an LLM answer ambiguous candidate questions before any human
prompt appears.

Minimal-input defaults (applied only when the user did not set them):
- ``import.default_action: apply``   -> Enter-level confirmation, no re-asking
- ``import.none_rec_action: asis``   -> untaggable tracks import with filename tags
- ``import.quiet_fallback: asis``    -> --quiet imports as-is instead of skipping
  (beets' own quiet default is "skip", which would silently drop untagged files)
- ``import.duplicate_action: keep``  -> duplicates are kept so musik's quality
  engine can decide which copy to trash afterwards
"""
from __future__ import annotations

import builtins
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Sequence

from beets import config as beets_config
from beets import logging as beets_logging
from beets import plugins as beets_plugins
from beets.autotag import Recommendation
from beets.importer import Action
from beets.library import Library
from beets.ui import commands as _ui_commands  # noqa: F401  (ensures import_ pkg loads)
from beets.ui.commands.import_.session import TerminalImportSession

from .config import MusikConfig, raw_config
from .llm import LlmAssist


# ------------------------------------------------------------------ setup


_lib_cache: dict[str, Library] = {}


def setup_beets(cfg: MusikConfig) -> Library:
    """Bootstrap beets global state with ``cfg`` and open the library.

    Mirrors the beets CLI bootstrap (defaults + user config, then the project
    config as highest-priority overlay), loads plugins, and returns an open
    :class:`beets.library.Library`. Idempotent per config path: beets' config
    is process-global, so re-running this would duplicate sources.
    """
    key = str(cfg.config_path)
    if key in _lib_cache:
        return _lib_cache[key]

    # 1) defaults + optional user-level beets config (like the CLI does).
    beets_config.read()
    # 2) project config overlay (highest priority).
    beets_config.set_file(str(cfg.config_path))

    # 3) musik's minimal-input import behaviour. Note: beets' built-in
    #    config_default.yaml always supplies values for these keys, so the
    #    merged view never shows them as unset - we check the user's own
    #    project config file instead and only override what they did not set.
    raw_imp = raw_config(cfg).get("import") or {}
    if not isinstance(raw_imp, dict):
        raw_imp = {}

    def _force(key: str, value: str) -> None:
        if raw_imp.get(key) is None:
            beets_config["import"][key] = value

    _force("default_action", "apply")
    _force("none_rec_action", "asis")
    # beets' own quiet default is "skip": untagged files would vanish.
    _force("quiet_fallback", "asis")
    _force("duplicate_action", "keep")

    # 4) make beets' logger visible on the console.
    logger = beets_logging.getLogger("beets")
    if not logger.handlers:
        handler = beets_logging.StreamHandler()
        handler.setFormatter(beets_logging.Formatter("%(message)s"))
        logger.addHandler(handler)

    # 5) plugins (discogs, fetchart, lastgenre, fromfilename, ...).
    beets_plugins.load_plugins()

    # 6) open the library.
    lib = Library(
        beets_config["library"].as_path(),
        beets_config["directory"].as_filename(),
    )
    lib.get_item(0)  # test the database connection (raises if broken)
    _lib_cache[key] = lib
    return lib


# ------------------------------------------------------------- review log


def make_review_writer(cfg: MusikConfig) -> Callable[[dict], None]:
    """Append-only JSONL audit trail of every import decision."""

    def write(record: dict) -> None:
        try:
            cfg.app_data_dir.mkdir(parents=True, exist_ok=True)
            with open(cfg.review_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            pass  # auditing must never break an import

    return write


# --------------------------------------------------------------- session


class MusikImportSession(TerminalImportSession):
    """Terminal import session with optional LLM-assisted candidate choice.

    When an LLM is configured and available, ambiguous album/track matching
    questions are answered by the LLM (with a fail-soft fallback to the
    normal interactive prompt). Every decision - LLM, automatic or human -
    is recorded through ``review_log``.
    """

    def __init__(self, lib, loghandler, paths, query, llm=None, review_log=None):
        super().__init__(lib, loghandler, paths, query)
        self.llm = llm
        self.review_log = review_log or (lambda record: None)

    # ------------------------------------------------------------ decisions

    def choose_match(self, task):
        if self._llm_enabled():
            decision = self._decide_with_llm(task, is_album=True)
            if decision is not None:
                return decision
        return self._with_human_review(super().choose_match, task)

    def choose_item(self, task):
        if self._llm_enabled():
            decision = self._decide_with_llm(task, is_album=False)
            if decision is not None:
                return decision
        return self._with_human_review(super().choose_item, task)

    def _llm_enabled(self) -> bool:
        # In quiet mode beets decides deterministically; no LLM involved.
        return (
            self.llm is not None
            and self.llm.available
            and not bool(beets_config["import"]["quiet"])
        )

    def _decide_with_llm(self, task, is_album: bool):
        """Ask the LLM to pick a candidate; returns an Action/match or None."""
        candidates = list(task.candidates or [])
        if not candidates:
            return None  # "no match" flow (none_rec_action) stays with beets

        cur_artist, cur_name = self._current_tags(task, is_album)
        context = {
            "ts": time.time(),
            "kind": "llm",
            "type": "album" if is_album else "item",
            "task": f"{cur_artist} - {cur_name}",
        }

        if task.rec == Recommendation.strong:
            context.update(decision="apply", reason="strong recommendation")
            self.review_log(context)
            return candidates[0]

        lines = [
            f"Importing {'album' if is_album else 'track'} currently tagged as: "
            f"{cur_artist} - {cur_name}",
            "Candidates:",
        ]
        for i, match in enumerate(candidates[:5], start=1):
            info = match.info
            artist = getattr(info, "artist", "") or ""
            name = (
                getattr(info, "name", None)
                or getattr(info, "title", None)
                or ""
            )
            year = getattr(info, "year", "") or ""
            dist = getattr(getattr(match, "distance", None), "string", "?")
            lines.append(f"{i}. {artist} - {name} ({year}) [distance: {dist}]")
            disambig = getattr(match, "disambig_string", "")
            if disambig:
                lines.append(f"   {disambig}")

        prompt = "\n".join(lines) + "\nWhich candidate should be applied?"
        answer = self.llm.try_answer(prompt, recent_output="\n".join(lines))
        if answer is None:
            return None  # fall back to the interactive prompt

        if answer == "skip":
            context.update(decision="skip", reason="llm")
            self.review_log(context)
            return Action.SKIP

        if not answer.isdigit():
            return None
        idx = int(answer) - 1
        if not 0 <= idx < len(candidates):
            return None
        match = candidates[idx]
        context.update(
            decision=f"candidate-{answer}",
            reason=getattr(match, "disambig_string", "") or "",
        )
        self.review_log(context)
        return match

    @staticmethod
    def _current_tags(task, is_album: bool) -> tuple[str, str]:
        if is_album:
            return (
                getattr(task, "cur_artist", "") or "",
                getattr(task, "cur_album", "") or "",
            )
        item = task.item
        return (str(item.get("artist", "")), str(item.get("title", "")))

    # ------------------------------------------------------- human prompts

    def _with_human_review(self, func, *args):
        """Run a beets decision function, auditing every human prompt."""
        import beets.ui as beets_ui

        records: list[dict] = []
        real_input_ = beets_ui.input_
        real_input_yn = beets_ui.input_yn
        real_input_options = beets_ui.input_options

        def guarded_input_(prompt=None):
            answer = real_input_(prompt)
            records.append(
                {
                    "ts": time.time(),
                    "kind": "human",
                    "prompt": str(prompt or ""),
                    "answer": str(answer),
                }
            )
            return answer

        def guarded_input_yn(prompt, require=False):
            answer = real_input_yn(prompt, require)
            records.append(
                {
                    "ts": time.time(),
                    "kind": "human",
                    "prompt": f"Y/N: {prompt}",
                    "answer": str(answer),
                }
            )
            return answer

        def guarded_input_options(options, *a, **k):
            answer = real_input_options(options, *a, **k)
            records.append(
                {
                    "ts": time.time(),
                    "kind": "human",
                    "prompt": f"options: {[str(o) for o in options]}",
                    "answer": str(answer),
                }
            )
            return answer

        beets_ui.input_ = guarded_input_
        beets_ui.input_yn = guarded_input_yn
        beets_ui.input_options = guarded_input_options
        try:
            result = func(*args)
        finally:
            beets_ui.input_ = real_input_
            beets_ui.input_yn = real_input_yn
            beets_ui.input_options = real_input_options
        for record in records:
            self.review_log(record)
        return result


# -------------------------------------------------------------- execution


@dataclass
class ImportSummary:
    imported_paths: int = 0
    new_item_ids: set[int] = field(default_factory=set)
    llm_answers: int = 0
    human_prompts: int = 0

    def record(self, review_record: dict) -> None:
        if review_record.get("kind") == "llm":
            self.llm_answers += 1
        elif review_record.get("kind") == "human":
            self.human_prompts += 1


def all_item_ids(lib: Library) -> set[int]:
    """All item ids in the library (fast path via direct SQL, fallback to API)."""
    try:
        db = lib._db  # noqa: SLF001 - private but stable; avoids loading 13k Items
        return {row[0] for row in db.get("select id from items")}
    except Exception:
        return {item.id for item in lib.items()}


def import_paths(
    lib: Library,
    cfg: MusikConfig,
    paths: Sequence[str],
    llm: LlmAssist | None = None,
    quiet: bool = False,
    singletons: bool = False,
) -> ImportSummary:
    """Import ``paths`` into the library through a :class:`MusikImportSession`."""
    summary = ImportSummary(imported_paths=len(paths))
    review_writer = make_review_writer(cfg)

    def review(record: dict) -> None:
        summary.record(record)
        review_writer(record)

    byte_paths = [os.fsencode(p) for p in paths]
    session = MusikImportSession(
        lib, None, byte_paths, None, llm=llm, review_log=review
    )

    saved_quiet = bool(beets_config["import"]["quiet"])
    saved_singletons = bool(beets_config["import"]["singletons"])
    if quiet:
        beets_config["import"]["quiet"] = True
    if singletons:
        beets_config["import"]["singletons"] = True
    try:
        session.run()
    finally:
        beets_config["import"]["quiet"] = saved_quiet
        beets_config["import"]["singletons"] = saved_singletons

    beets_plugins.send("import", lib=lib, paths=byte_paths)
    return summary


# --------------------------------------------------------------- indexing


def build_index(lib: Library) -> dict[tuple[str, str], list]:
    """Index all library items by *core* (artist, title).

    The core key groups soft-qualifier variants ("Song" and "Song
    (Remastered 2019)") together so the quality engine can compare them;
    hard qualifiers are still enforced pairwise during planning. Returns a
    mapping to lightweight :class:`~musik.dedupe.TrackInfo` lists.
    """
    from .dedupe import TrackInfo, core_key

    index: dict[tuple[str, str], list[TrackInfo]] = {}
    for item in lib.items():
        path = item.path
        if isinstance(path, bytes):
            path = os.fsdecode(path)
        info = TrackInfo(
            path=Path(path),
            artist=str(item.get("artist", "")),
            title=str(item.get("title", "")),
            length=float(item.get("length", 0) or 0),
            filesize=int(item.get("filesize", 0) or 0),
            fmt=str(item.get("format", "") or ""),
            item_id=item.id,
        )
        index.setdefault(core_key(info.artist, info.title), []).append(info)
    return index


def new_items(lib: Library, before_ids: set[int]) -> list:
    """TrackInfo objects for items added since ``before_ids`` was taken."""
    from .dedupe import TrackInfo

    out = []
    for item in lib.items():
        if item.id in before_ids:
            continue
        path = item.path
        if isinstance(path, bytes):
            path = os.fsdecode(path)
        out.append(
            TrackInfo(
                path=Path(path),
                artist=str(item.get("artist", "")),
                title=str(item.get("title", "")),
                length=float(item.get("length", 0) or 0),
                filesize=int(item.get("filesize", 0) or 0),
                fmt=str(item.get("format", "") or ""),
                item_id=item.id,
            )
        )
    return out
