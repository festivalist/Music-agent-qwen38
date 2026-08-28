"""musik command line interface."""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

from rich.console import Console
from rich.table import Table

from . import __version__
from .config import ConfigError, MusikConfig, find_config, load_config
from .dedupe import (
    AUDIO_EXTENSIONS,
    PlanContext,
    execute_plans,
    find_corrupt_files,
    plan_upgrades,
    read_manifest,
    restore_entry,
    trash_corrupt_files,
)
from .intake import drop_mode_prompt, parse_line, read_clipboard_paths, validate_paths
from .llm import LlmAssist
from .playlists import (
    parse_playlist,
    playlist_dir_for,
    refresh_all_playlists,
    resolve_entries,
    write_m3u8,
)

console = Console()


# ------------------------------------------------------------------ helpers


def _load(args) -> MusikConfig:
    try:
        return load_config(find_config(getattr(args, "config", None)))
    except ConfigError as exc:
        console.print(f"[red]config error:[/red] {exc}")
        raise SystemExit(2) from exc


def _llm(cfg: MusikConfig, enabled_by_flag: bool) -> LlmAssist | None:
    if not (enabled_by_flag or cfg.llm.enabled):
        return None
    assist = LlmAssist(cfg.llm)
    if not assist.available:
        console.print(
            f"[yellow]warning:[/yellow] LLM requested but no API key in "
            f"${cfg.llm.api_key_env} - continuing without LLM."
        )
        return None
    return assist


def _partition_paths(paths: list[str]) -> tuple[list[str], list[str]]:
    """Split paths into (importable audio, playlist files)."""
    audio: list[str] = []
    playlists: list[str] = []
    for p in paths:
        path = Path(p)
        if path.is_file():
            if path.suffix.lower() in {".m3u", ".m3u8", ".txt"}:
                playlists.append(p)
            elif path.suffix.lower() in AUDIO_EXTENSIONS:
                audio.append(p)
            else:
                console.print(f"[yellow]skipping non-audio file:[/yellow] {p}")
        elif path.is_dir():
            audio.append(p)
        else:
            console.print(f"[yellow]skipping (does not exist):[/yellow] {p}")
    return audio, playlists


class _Lock:
    """Simple stale-aware lockfile preventing concurrent imports."""

    STALE_SECONDS = 24 * 3600

    def __init__(self, cfg: MusikConfig):
        self.path = cfg.lock_path

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            age = time.time() - self.path.stat().st_mtime
            if age < self.STALE_SECONDS:
                raise SystemExit(
                    f"another musik import appears to be running "
                    f"(lock {self.path}, {int(age // 60)} min old). "
                    "If it is stale, delete the lock file."
                )
            console.print("[yellow]removing stale lock file[/yellow]")
            self.path.unlink(missing_ok=True)
        self.path.write_text(f"{os.getpid()} {time.time()}\n", encoding="utf-8")

    def release(self) -> None:
        self.path.unlink(missing_ok=True)


# ---------------------------------------------------------------- commands


def cmd_import(args) -> int:
    cfg = _load(args)
    llm = _llm(cfg, args.llm)

    # 1) Collect paths.
    batches: list[list[str]] = []
    if args.paths:
        result = validate_paths(list(args.paths))
        for missing in result.missing:
            console.print(f"[yellow]skipping (does not exist):[/yellow] {missing}")
        batches.append(result.existing)
    elif args.clipboard:
        try:
            result = read_clipboard_paths()
        except RuntimeError as exc:
            console.print(f"[red]{exc}[/red]")
            return 2
        if result.missing:
            for m in result.missing:
                console.print(f"[yellow]skipping (does not exist):[/yellow] {m}")
        batches.append(result.existing)
    else:
        # Drop mode.
        console.print(drop_mode_prompt())
        while True:
            try:
                line = input("musik> ")
            except (EOFError, KeyboardInterrupt):
                break
            paths = parse_line(line)
            if not paths:
                if line.strip():
                    console.print("[yellow]no valid paths in that line[/yellow]")
                    continue
                break  # empty line quits drop mode
            result = validate_paths(paths)
            for m in result.missing:
                console.print(f"[yellow]skipping (does not exist):[/yellow] {m}")
            if result.existing:
                batches.append(result.existing)

    real_batches = [b for b in batches if b]
    if not real_batches:
        console.print("[yellow]nothing to import.[/yellow]")
        return 0

    # 2) Open beets + library once.
    from .importer import (
        all_item_ids,
        build_index,
        import_paths,
        setup_beets,
    )

    lock = _Lock(cfg)
    lock.acquire()
    exit_code = 0
    try:
        console.print(f"[cyan]opening library[/cyan] {cfg.db_path}")
        lib = setup_beets(cfg)

        ctx = PlanContext(trash_dir=cfg.trash_dir, library_dir=cfg.library_dir)

        for batch in real_batches:
            audio, playlist_files = _partition_paths(batch)
            before_ids = all_item_ids(lib)

            if audio:
                console.print(
                    f"[cyan]importing[/cyan] {len(audio)} path(s) "
                    f"({'LLM assist on' if llm else 'no LLM'})..."
                )
                summary = import_paths(
                    lib, cfg, audio, llm=llm, quiet=args.quiet, singletons=args.singletons
                )

                # 3) Quality dedupe pass over the newly imported items.
                index = build_index(lib)
                added = [t for group in index.values() for t in group
                         if t.item_id not in before_ids]
                plans = plan_upgrades(added, index, ctx)
                if plans:
                    console.print(f"[magenta]{len(plans)} lower-quality duplicate(s) found:[/magenta]")
                    execute_plans(plans, ctx, lib=lib, log=lambda s: console.print("  " + s))

                # 4) Refresh playlists so newly imported tracks resolve.
                refresh_all_playlists(cfg.library_dir, index, log=lambda s: console.print(f"  {s}"))

                if args.playlist:
                    _write_batch_playlist(cfg, added, args.playlist)

                _print_import_summary(summary, len(added), plans)
            else:
                console.print("[yellow]no audio files in this batch.[/yellow]")

            # Playlist files dropped alongside audio.
            for pf in playlist_files:
                resolve_playlist_file(pf, cfg, write=False, lib=lib)
    except SystemExit:
        raise
    except Exception as exc:
        console.print(f"[red]import failed:[/red] {type(exc).__name__}: {exc}")
        if args.verbose:
            raise
        exit_code = 1
    finally:
        lock.release()
    return exit_code


def _write_batch_playlist(cfg: MusikConfig, added_items: list, name: str) -> None:
    """Write an m3u8 for a freshly imported batch (e.g. a top-100 folder)."""
    from .dedupe import TrackInfo
    from .playlists import ResolvedEntry

    pdir = playlist_dir_for(cfg.library_dir)
    out = pdir / f"{name}.m3u8"
    resolved = [
        ResolvedEntry(
            entry=_entry_from_track(t), found=True, track=t
        )
        for t in added_items
    ]
    found, total = write_m3u8(out, resolved, pdir)
    console.print(f"[green]wrote playlist[/green] {out} ({found}/{total} tracks)")


def _entry_from_track(track: "TrackInfo"):  # local import avoids cycle at module load
    from .playlists import PlaylistEntry

    return PlaylistEntry(artist=track.artist, title=track.title, length=track.length)


def _print_import_summary(summary, added_count: int, plans: list) -> None:
    table = Table(title="import summary", show_header=False)
    table.add_column("what")
    table.add_column("count", justify="right")
    table.add_row("new items in library", str(added_count))
    table.add_row("LLM-answered questions", str(summary.llm_answers))
    table.add_row("human prompts", str(summary.human_prompts))
    table.add_row("files trashed (quality upgrade)", str(len(plans)))
    console.print(table)


def cmd_playlist(args) -> int:
    cfg = _load(args)
    return resolve_playlist_file(args.file, cfg, write=args.write, name=args.name)


def resolve_playlist_file(
    file: str,
    cfg: MusikConfig,
    write: bool = False,
    name: str | None = None,
    lib=None,
) -> int:
    """Resolve one playlist file against the library; optionally rewrite it.

    ``lib`` may be a pre-opened Library (e.g. from an import session); when
    omitted, beets is bootstrapped and the library opened here.
    """
    from .importer import build_index, setup_beets

    path = Path(file)
    if not path.is_file():
        console.print(f"[red]playlist file not found:[/red] {path}")
        return 2

    if lib is None:
        lib = setup_beets(cfg)
    index = build_index(lib)
    entries = parse_playlist(path)
    resolved = resolve_entries(entries, index, path.parent)
    found = sum(1 for r in resolved if r.found)

    table = Table(title=f"playlist: {path.name}")
    table.add_column("#", justify="right")
    table.add_column("track")
    table.add_column("status")
    for i, r in enumerate(resolved, start=1):
        status = "[green]ok[/green]" if r.found else "[red]MISSING[/red]"
        table.add_row(str(i), r.entry.label, status)
    console.print(table)
    console.print(f"[cyan]{found}/{len(resolved)} tracks resolved.[/cyan]")

    missing = [r.entry for r in resolved if not r.found]
    if missing:
        console.print(
            f"[yellow]{len(missing)} track(s) missing - drop the audio files and "
            "re-run; the playlist refreshes automatically after imports.[/yellow]"
        )

    if write:
        out = path if name is None else path.parent / f"{name}.m3u8"
        write_m3u8(out, resolved, path.parent)
        console.print(f"[green]wrote[/green] {out}")
    return 0


def cmd_upgrade(args) -> int:
    cfg = _load(args)
    from .importer import build_index, setup_beets

    lib = setup_beets(cfg)
    ctx = PlanContext(trash_dir=cfg.trash_dir, library_dir=cfg.library_dir)

    if args.full:
        console.print("[cyan]scanning library for corrupt files...[/cyan]")
        corrupt = find_corrupt_files(cfg.library_dir)
        if corrupt:
            console.print(f"[magenta]{len(corrupt)} corrupt file(s):[/magenta]")
            trash_corrupt_files(
                corrupt, ctx, lib=lib, dry_run=args.dry_run,
                log=lambda s: console.print("  " + s),
            )
        else:
            console.print("[green]no corrupt files found.[/green]")

    # Re-run the upgrade pass over the whole library (all items as "new").
    index = build_index(lib)
    all_items = [t for group in index.values() for t in group]
    plans = plan_upgrades(all_items, index, ctx)
    if plans:
        console.print(f"[magenta]{len(plans)} lower-quality duplicate(s):[/magenta]")
        execute_plans(
            plans, ctx, lib=lib, dry_run=args.dry_run,
            log=lambda s: console.print("  " + s),
        )
    else:
        console.print("[green]no quality upgrades needed.[/green]")
    return 0


def cmd_trash(args) -> int:
    cfg = _load(args)

    if args.action == "restore":
        if not args.index:
            console.print("[red]usage: musik trash restore <n>[/red]")
            return 2
        row = restore_entry(cfg.trash_dir, args.index)
        console.print(f"[green]restored[/green] {row['trashed_to']} -> {row['original_path']}")
        console.print(
            "[yellow]note:[/yellow] the file is back on disk but NOT in the beets DB. "
            "Re-import it (drag the folder) or run: beet import <path>"
        )
        return 0

    # default: list
    rows = read_manifest(cfg.trash_dir)
    if not rows:
        console.print(f"[yellow]trash manifest is empty ({cfg.manifest_path}).[/yellow]")
        return 0
    table = Table(title=f"trash manifest ({len(rows)} entries)")
    table.add_column("#", justify="right")
    table.add_column("time")
    table.add_column("reason")
    table.add_column("file")
    for i, row in enumerate(rows, start=1):
        table.add_row(
            str(i),
            row.get("timestamp", "")[:19],
            row.get("reason", ""),
            Path(row.get("original_path", "")).name,
        )
    console.print(table)
    console.print("[dim]restore with: musik trash restore <#>[/dim]")
    return 0


def cmd_doctor(args) -> int:
    from .doctor import print_report, run_doctor

    cfg = _load(args)
    checks = run_doctor(cfg, verbose=args.verbose)
    return print_report(checks)


# -------------------------------------------------------------------- main


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="musik",
        description="Drag-and-drop beets music library importer "
        "(quality dedupe + trash-with-reason + playlists).",
    )
    parser.add_argument("--version", action="version", version=f"musik {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("import", help="import dropped/pasted folders & files")
    p.add_argument("paths", nargs="*", help="files/folders to import (or drop them)")
    p.add_argument("--clipboard", action="store_true",
                   help="read paths from the clipboard instead of dropping")
    p.add_argument("--quiet", action="store_true",
                   help="never prompt: skip untaggable, apply strong matches")
    p.add_argument("--llm", action="store_true",
                   help="let the LLM answer ambiguous matching questions")
    p.add_argument("--singletons", action="store_true",
                   help="import every file as an individual track")
    p.add_argument("--playlist", metavar="NAME",
                   help="also write the imported batch to Playlists\\NAME.m3u8")
    p.add_argument("--config", metavar="PATH", help="path to config.yaml")
    p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(func=cmd_import)

    p = sub.add_parser("playlist", help="resolve a playlist file against the library")
    p.add_argument("file", help=".m3u/.m3u8/.txt playlist file")
    p.add_argument("--write", action="store_true", help="rewrite the m3u8 with resolved paths")
    p.add_argument("--name", metavar="NAME", help="output name (with --write)")
    p.add_argument("--config", metavar="PATH")
    p.set_defaults(func=cmd_playlist)

    p = sub.add_parser("upgrade", help="quality dedupe pass over the whole library")
    p.add_argument("--full", action="store_true",
                   help="also scan for corrupt/unparseable files and trash them")
    p.add_argument("--dry-run", action="store_true", help="print planned moves only")
    p.add_argument("--config", metavar="PATH")
    p.set_defaults(func=cmd_upgrade)

    p = sub.add_parser("trash", help="list or restore trashed files")
    p.add_argument("action", nargs="?", default="list", choices=["list", "restore"])
    p.add_argument("index", nargs="?", type=int, help="manifest entry # to restore")
    p.add_argument("--config", metavar="PATH")
    p.set_defaults(func=cmd_trash)

    p = sub.add_parser("doctor", help="validate environment, config and token")
    p.add_argument("--config", metavar="PATH")
    p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(func=cmd_doctor)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args) or 0
    except KeyboardInterrupt:
        console.print("\n[yellow]interrupted.[/yellow]")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
