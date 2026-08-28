"""Playlist handling: parse .m3u/.m3u8/.txt, resolve entries against the
library, and (re)write m3u8 files in the format already used in
``F:\\Musik\\Playlists``.

Example input (real file from the library)::

    #EXTM3U
    # ERGEBNIS: 99/100 Titel verfuegbar
    #EXTINF:386,Quincy Jones, Dune - Ai No Corrida
    ..\\Singles\\Quincy Jones, Dune\\Ai No Corrida.mp3

Entries resolve either by their (relative) file path or by artist+title
search in the beets library. Missing entries are reported as a shopping
list and written back as ``# MISSING:`` comment lines.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from .dedupe import TrackInfo, core_key

_EXTINF_RE = re.compile(r"^#EXTINF:\s*(\d+)?\s*,?\s*(.*)$")


@dataclass
class PlaylistEntry:
    artist: str = ""
    title: str = ""
    length: float = 0.0
    path: str | None = None  # raw path as written in the file

    @property
    def label(self) -> str:
        return f"{self.artist} - {self.title}" if self.artist else self.title


@dataclass
class ResolvedEntry:
    entry: PlaylistEntry
    found: bool
    track: TrackInfo | None = None  # matching library item (if any)


# ------------------------------------------------------------------ parsing


def _split_artist_title(meta: str) -> tuple[str, str]:
    """Split an EXTINF meta string into (artist, title).

    The library convention is "Artist - Title" where the artist may itself
    contain commas ("Quincy Jones, Dune - Ai No Corrida"), so the dash wins;
    a bare comma is only used when no dash is present.
    """
    meta = meta.strip()
    if " - " in meta:
        artist, _, title = meta.partition(" - ")
        return artist.strip(), title.strip()
    if "," in meta:
        artist, _, title = meta.partition(",")
        return artist.strip(), title.strip()
    return "", meta


def parse_playlist(path: str | Path) -> list[PlaylistEntry]:
    """Parse an .m3u/.m3u8/.txt playlist file into entries."""
    path = Path(path)
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = [ln.rstrip("\n") for ln in text.splitlines()]

    entries: list[PlaylistEntry] = []
    pending: PlaylistEntry | None = None

    def flush(p: PlaylistEntry | None) -> None:
        nonlocal pending
        if p is not None and (p.artist or p.title):
            entries.append(p)
        pending = None

    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#EXTM3U"):
            continue
        m = _EXTINF_RE.match(stripped)
        if m:
            flush(pending)
            length = float(m.group(1)) if m.group(1) else 0.0
            artist, title = _split_artist_title(m.group(2))
            pending = PlaylistEntry(artist=artist, title=title, length=length)
            continue
        if stripped.startswith("#"):
            # Comment (e.g. "# MISSING: ..." or the ERGEBNIS line): skip.
            continue
        # A path line.
        if pending is not None:
            pending.path = stripped
            flush(pending)
        else:
            # Plain text playlist: "Artist - Title" per line (or bare title).
            artist, title = _split_artist_title(stripped)
            entries.append(PlaylistEntry(artist=artist, title=title))
    flush(pending)
    return entries


# ---------------------------------------------------------------- resolving


def resolve_entries(
    entries: list[PlaylistEntry],
    index: dict[tuple[str, str], list[TrackInfo]],
    base_dir: Path,
) -> list[ResolvedEntry]:
    """Resolve each entry against the library index and/or disk.

    ``base_dir`` is the directory containing the playlist file (relative
    paths inside it are resolved against that).
    """
    resolved: list[ResolvedEntry] = []
    for entry in entries:
        track: TrackInfo | None = None
        found = False

        # 1) Try the explicit path first.
        if entry.path:
            cand = Path(entry.path)
            if not cand.is_absolute():
                cand = (base_dir / cand).resolve()
            if cand.is_file():
                found = True
                # Attach DB info when we can match it by core key.
                for t in index.get(core_key(
                    _artist_from_path(cand), entry.title), []):
                    track = t
                    break

        # 2) Fall back to artist+title lookup.
        if not found:
            for t in index.get(core_key(entry.artist, entry.title), []):
                track = t
                found = True
                break

        resolved.append(ResolvedEntry(entry=entry, found=found, track=track))
    return resolved


def _artist_from_path(path: Path) -> str:
    """Best-effort artist from a path like ...\\Artist\\Album\\01 Title.mp3."""
    parts = [p for p in path.parts if p not in (".", "..")]
    # Heuristic: second-to-last directory is usually the album, third the artist.
    if len(parts) >= 3:
        return parts[-3]
    return ""


# ------------------------------------------------------------------- writing


def write_m3u8(
    out_path: str | Path,
    resolved: list[ResolvedEntry],
    playlist_dir: Path,
) -> tuple[int, int]:
    """Write an m3u8 in the library's existing format. Returns (found, total)."""
    out_path = Path(out_path)
    lines = ["#EXTM3U"]
    found = sum(1 for r in resolved if r.found)
    lines.append(f"# musik: {found}/{len(resolved)} tracks resolved")

    for r in resolved:
        if r.found and r.track is not None:
            target = Path(r.track.path)
        elif r.found and r.entry.path:
            cand = Path(r.entry.path)
            target = cand if cand.is_absolute() else (playlist_dir / cand).resolve()
        else:
            lines.append(f"# MISSING: {r.entry.label}")
            continue
        rel = os.path.relpath(str(target), str(playlist_dir))
        length = int(r.track.length if r.track and r.track.length else r.entry.length)
        artist = (r.track.artist if r.track and r.track.artist else r.entry.artist)
        title = (r.track.title if r.track and r.track.title else r.entry.title)
        lines.append(f"#EXTINF:{length},{artist} - {title}")
        lines.append(rel.replace(os.sep, "\\"))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return found, len(resolved)


def playlist_dir_for(library_dir: Path) -> Path:
    return library_dir / "Playlists"


def refresh_all_playlists(
    library_dir: Path,
    index: dict[tuple[str, str], list[TrackInfo]],
    log=print,
) -> list[tuple[Path, int, int]]:
    """Re-resolve and rewrite every .m3u8 in the Playlists folder."""
    pdir = playlist_dir_for(library_dir)
    results: list[tuple[Path, int, int]] = []
    if not pdir.is_dir():
        return results
    for m3u8 in sorted(pdir.glob("*.m3u8")) + sorted(pdir.glob("*.m3u")):
        try:
            entries = parse_playlist(m3u8)
            resolved = resolve_entries(entries, index, m3u8.parent)
            found, total = write_m3u8(m3u8, resolved, m3u8.parent)
            results.append((m3u8, found, total))
            log(f"playlist {m3u8.name}: {found}/{total} tracks resolved")
        except Exception as exc:
            log(f"warning: could not refresh playlist {m3u8.name}: {exc}")
    return results
