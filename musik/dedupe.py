"""Same-track detection, quality scoring and the trash-with-reason engine.

Rules (from Scope.md):
- A worse file is displaced into ``_trash/<reason>/`` only when it is the
  *same track* as a strictly better file already in the library.
- A live/acoustic/instrumental/... version is a *different recording*: it is
  never trashed just because a studio (or otherwise qualified) version exists.
- Nothing is ever deleted from disk; every move is written to
  ``_trash/manifest.csv`` and can be undone with ``musik trash restore``.
"""
from __future__ import annotations

import csv
import os
import re
import shutil
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterable, Iterator

# Unicode dashes that show up in real libraries (e.g. "Lexy & K‐Paul" U+2010).
_DASHES = "‐‑‒–—―−"  # U+2010..U+2015, U+2212

# Qualifier classes that mark a *different recording* (hard stops for trashing).
HARD_QUALIFIERS: dict[str, re.Pattern[str]] = {
    "live": re.compile(r"\blive\b"),
    "acoustic": re.compile(r"\bacoustic\b"),
    "instrumental": re.compile(r"\binstrumental\b"),
    "karaoke": re.compile(r"\bkaraoke\b"),
    "a_cappella": re.compile(r"a\s*capella"),
    "demo": re.compile(r"\bdemo\b"),
    "bootleg": re.compile(r"\bbootleg\b"),
    "remix": re.compile(r"\b(remix|mix)\b"),
    # Normalization turns hyphens into spaces, so match all of:
    # "rerecord", "re-record", "re record".
    "rerecord": re.compile(r"re[\s-]?record"),
}

# Qualifiers that do NOT block an upgrade (same performance, different
# processing/edition): remasters, edits, deluxe/bonus editions. Patterns must
# consume the whole word form ("remastered", not "remaster" + leftover "ed").
SOFT_QUALIFIERS: dict[str, re.Pattern[str]] = {
    "remaster": re.compile(r"re-?master(?:ed|ing)?\b"),
    "edit": re.compile(r"\bedit(?:ed)?\b"),
    "version": re.compile(r"\bversions?\b"),
    "deluxe": re.compile(r"\bdeluxe\b"),
    "bonus": re.compile(r"\bbonuses?\b"),
}

LOSSLESS_FORMATS = {"FLAC", "WAV", "WAVE", "AIFF", "ALAC", "APPLE LOSSLESS"}

AUDIO_EXTENSIONS = {
    ".mp3", ".flac", ".m4a", ".aac", ".ogg", ".oga", ".opus",
    ".wav", ".aiff", ".wma", ".ape", ".m4b",
}

MANIFEST_HEADER = [
    "timestamp", "reason", "original_path", "trashed_to",
    "kept_path", "victim_bps", "kept_bps", "note",
]


# --------------------------------------------------------------------- keys


def normalize(text: str | None) -> str:
    """NFKC-normalise, unify dashes/case/punctuation for *comparison only*.

    On-disk names are never altered by this.
    """
    s = unicodedata.normalize("NFKC", text or "")
    for d in _DASHES:
        s = s.replace(d, "-")
    s = s.lower()
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def track_key(artist: str | None, title: str | None) -> tuple[str, str]:
    return (normalize(artist), normalize(title))


def hard_qualifiers(title: str | None) -> set[str]:
    """Hard qualifier classes present in a title (lowercased text)."""
    t = normalize(title)
    return {name for name, pat in HARD_QUALIFIERS.items() if pat.search(t)}


# Years that accompany soft-qualifier phrases ("Remastered 2019", "Deluxe 2021").
_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")


def core_title(title: str | None) -> str:
    """Normalized title with *soft* qualifiers (and their years) removed.

    ``"Song (Remastered 2019)"`` and ``"Song"`` share the same core, so a
    remaster of an existing track is recognised as the same performance.
    Titles without soft qualifiers are returned unchanged - "Song 2019" vs
    "Song 2020" therefore stay distinct.
    """
    t = normalize(title)
    if any(pat.search(t) for pat in SOFT_QUALIFIERS.values()):
        for pat in SOFT_QUALIFIERS.values():
            t = pat.sub(" ", t)
        t = _YEAR_RE.sub(" ", t)
    return re.sub(r"\s+", " ", t).strip()


def core_key(artist: str | None, title: str | None) -> tuple[str, str]:
    """Grouping key that tolerates soft qualifiers (remaster/deluxe/...)."""
    return (normalize(artist), core_title(title))


# ------------------------------------------------------------- data model


@dataclass
class TrackInfo:
    """Lightweight view of one library item (beets Item or raw file)."""

    path: Path
    artist: str = ""
    title: str = ""
    length: float = 0.0        # seconds; 0 = unknown
    filesize: int = 0
    fmt: str = ""              # e.g. 'MP3', 'FLAC' (beets 'format' field)
    item_id: int | None = None  # beets DB id when tracked

    @property
    def key(self) -> tuple[str, str]:
        return track_key(self.artist, self.title)

    @property
    def core_key(self) -> tuple[str, str]:
        """Key that groups soft-qualifier variants (remasters etc.) together."""
        return core_key(self.artist, self.title)


@dataclass
class QualityScore:
    score: float
    bps: int
    lossless: bool


def quality(info: TrackInfo) -> QualityScore:
    """Score a file: lossless class first, then effective bitrate."""
    fmt = (info.fmt or "").upper()
    lossless = fmt in LOSSLESS_FORMATS
    if info.length > 0 and info.filesize > 0:
        bps = int(info.filesize / info.length * 8)
    else:
        bps = 0
    score = (10_000.0 if lossless else 0.0) + float(bps)
    return QualityScore(score=score, bps=bps, lossless=lossless)


def same_track(a: TrackInfo, b: TrackInfo) -> bool:
    """True when two items are the *same recording* (upgrade candidates).

    Titles are compared by their *core* (soft qualifiers like "Remastered
    2019" or "Deluxe" do not change the performance), while hard qualifiers
    (live, remix, ...) must match exactly.
    """
    if a.core_key != b.core_key:
        return False
    # Hard qualifiers must match exactly: live vs studio = different tracks.
    if hard_qualifiers(a.title) != hard_qualifiers(b.title):
        return False
    # Duration sanity: same performance => close length (tolerate 10 %).
    if a.length > 0 and b.length > 0:
        lo, hi = min(a.length, b.length), max(a.length, b.length)
        if hi - lo > 0.10 * hi:
            return False
    return True


def upgrade_decision(old: TrackInfo, new: TrackInfo) -> tuple[bool, str]:
    """Decide whether ``new`` should displace ``old``; returns (yes, reason)."""
    qo, qn = quality(old), quality(new)
    if qn.lossless and not qo.lossless:
        return True, "lossless-upgrade"
    if qn.score > 0 and qn.score > qo.score * 1.05:
        return True, "better-bitrate"
    return False, ""


# ------------------------------------------------------- planning (pure)


@dataclass
class TrashPlan:
    victim: TrackInfo
    keeper: TrackInfo
    reason: str
    note: str = ""

    @property
    def trashed_to(self) -> Path:
        return self._trashed_to  # set by executor context when planning w/ cfg


@dataclass
class PlanContext:
    """Holds the trash dir so plans can expose concrete destination paths."""

    trash_dir: Path
    library_dir: Path

    def destination(self, victim: TrackInfo, reason: str) -> Path:
        rel = os.path.relpath(str(victim.path), str(self.library_dir))
        return self.trash_dir / reason / rel


def plan_upgrades(
    new_items: Iterable[TrackInfo],
    index: dict[tuple[str, str], list[TrackInfo]],
    ctx: PlanContext,
) -> list[TrashPlan]:
    """Pure planning function: which existing items get displaced by new ones.

    ``index`` maps *core* track key -> all library items (including the new
    ones), so soft-qualifier variants (remasters) share a group; hard
    qualifiers are still enforced pairwise via :func:`same_track`. Only
    strictly better files win.
    """
    plans: list[TrashPlan] = []
    for item in new_items:
        group = index.get(item.core_key, [])
        best_keeper = item
        for other in group:
            if other.item_id == item.item_id or other.path == item.path:
                continue
            if not same_track(item, other):
                continue
            # The newcomer only wins if it is strictly better than the other.
            yes, _ = upgrade_decision(other, item)
            if yes:
                best_keeper = item
                break  # one winner per new item is enough for planning

        if best_keeper is not item:
            continue

        # ``item`` beats at least one existing member -> displace the losers.
        for other in group:
            if other.item_id == item.item_id or other.path == item.path:
                continue
            if not same_track(item, other):
                continue
            yes, reason = upgrade_decision(other, item)
            if yes:
                qo, qi = quality(other), quality(item)
                note = (
                    f"victim {qo.bps} bps {other.fmt or '?'} "
                    f"-> keeper {qi.bps} bps {item.fmt or '?'}"
                )
                plans.append(TrashPlan(victim=other, keeper=item, reason=reason, note=note))

    # A victim can be planned by several winners (A > B > C): keep one plan.
    seen: set[str] = set()
    unique: list[TrashPlan] = []
    for plan in plans:
        key = os.path.normcase(str(plan.victim.path))
        if key in seen:
            continue
        seen.add(key)
        unique.append(plan)
    return unique


# ------------------------------------------------------------ corruption


def iter_audio_files(library_dir: Path) -> Iterator[Path]:
    for root, _dirs, files in os.walk(library_dir):
        # Skip trash and runtime data.
        if "_trash" in Path(root).parts or ".musik" in Path(root).parts:
            continue
        for name in files:
            if Path(name).suffix.lower() in AUDIO_EXTENSIONS:
                yield Path(root) / name


def find_corrupt_files(library_dir: Path) -> list[Path]:
    """Files that mutagen cannot parse or that contain no audio data."""
    from mutagen import File  # local import keeps module import cheap

    corrupt: list[Path] = []
    for path in iter_audio_files(library_dir):
        try:
            f = File(str(path))
            if f is None:
                corrupt.append(path)
                continue
            length = getattr(f.info, "length", 0) or 0
            if length <= 0:
                corrupt.append(path)
        except Exception:
            corrupt.append(path)
    return corrupt


# ------------------------------------------------------------- execution


def _append_manifest(cfg_trash_dir: Path, row: dict) -> None:
    manifest = cfg_trash_dir / "manifest.csv"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    new_file = not manifest.exists()
    with open(manifest, "a", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=MANIFEST_HEADER)
        if new_file:
            writer.writeheader()
        writer.writerow(row)


def execute_plans(
    plans: list[TrashPlan],
    ctx: PlanContext,
    lib=None,  # beets Library (optional; removes DB entries for tracked items)
    dry_run: bool = False,
    log=print,
) -> list[dict]:
    """Move planned victims into the trash dir; record every move."""
    results: list[dict] = []
    for plan in plans:
        src = Path(plan.victim.path)
        dst = ctx.destination(plan.victim, plan.reason)
        row = {
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "reason": plan.reason,
            "original_path": str(src),
            "trashed_to": str(dst),
            "kept_path": str(plan.keeper.path),
            "victim_bps": quality(plan.victim).bps,
            "kept_bps": quality(plan.keeper).bps,
            "note": plan.note,
        }
        if dry_run:
            log(f"[dry-run] would trash {src} -> {dst} ({plan.reason})")
            results.append(row)
            continue

        if not src.exists():
            log(f"warning: victim missing, skipping: {src}")
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():  # an older trashed copy at the same path: replace it
            dst.unlink()
        shutil.move(str(src), str(dst))
        _append_manifest(ctx.trash_dir, row)
        if lib is not None and plan.victim.item_id is not None:
            try:
                # beets 2.x API: per-model removal (no bulk Library.remove).
                for item in lib.items(f"id:{plan.victim.item_id}"):
                    item.remove(delete=False)
            except Exception as exc:  # keep going; file move already succeeded
                log(f"warning: could not remove DB entry for {src}: {exc}")
        log(f"trashed {src.name} -> {dst.relative_to(ctx.trash_dir)} ({plan.reason})")
        results.append(row)
    return results


def trash_corrupt_files(
    files: list[Path],
    ctx: PlanContext,
    lib=None,
    dry_run: bool = False,
    log=print,
) -> list[dict]:
    """Move unparseable/empty audio files into ``_trash/corrupt-no-audio/``."""
    results: list[dict] = []
    for src in files:
        dst = ctx.destination(TrackInfo(path=src), "corrupt-no-audio")
        row = {
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "reason": "corrupt-no-audio",
            "original_path": str(src),
            "trashed_to": str(dst),
            "kept_path": "",
            "victim_bps": 0,
            "kept_bps": 0,
            "note": "mutagen could not parse file or no audio data",
        }
        if dry_run:
            log(f"[dry-run] would trash corrupt {src}")
            results.append(row)
            continue
        if not src.exists():
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            dst.unlink()
        shutil.move(str(src), str(dst))
        _append_manifest(ctx.trash_dir, row)
        # If the file was tracked in beets, drop the DB entry too.
        if lib is not None:
            try:
                target = os.path.normcase(os.path.normpath(str(src)))
                for item in lib.items():
                    if (
                        os.path.normcase(
                            os.path.normpath(os.fsdecode(item.path))
                        )
                        == target
                    ):
                        item.remove(delete=False)  # beets 2.x per-model API
            except Exception:
                pass
        log(f"trashed corrupt {src.name}")
        results.append(row)
    return results


# --------------------------------------------------------------- restore


def read_manifest(trash_dir: Path) -> list[dict]:
    manifest = trash_dir / "manifest.csv"
    if not manifest.exists():
        return []
    with open(manifest, "r", newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def restore_entry(trash_dir: Path, index: int) -> dict:
    """Move one manifest entry back to its original path.

    ``index`` is 1-based (as printed by ``musik trash list``). The file must
    be re-added to the beets DB by the caller (see cli.trash_restore).
    """
    rows = read_manifest(trash_dir)
    if not 1 <= index <= len(rows):
        raise ValueError(f"no manifest entry #{index} (have {len(rows)})")
    row = rows[index - 1]
    src = Path(row["trashed_to"])
    dst = Path(row["original_path"])
    if not src.exists():
        raise FileNotFoundError(f"trashed file no longer exists: {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))
    return row
