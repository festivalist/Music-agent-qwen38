"""Environment validation: ``musik doctor``.

Runs a series of PASS/FAIL checks and exits non-zero if any hard check
fails. Safe to run repeatedly; it does not modify the library except for
beets' own one-time database migration (the same any beets command would do).
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""
    hard: bool = True  # hard failures make doctor exit non-zero


def run_doctor(cfg, verbose: bool = False) -> list[Check]:
    checks: list[Check] = []

    def add(name: str, ok: bool, detail: str = "", hard: bool = True):
        checks.append(Check(name, bool(ok), detail or "", hard))

    # 1) Python version.
    py = sys.version_info
    add("python", py >= (3, 9), f"{py.major}.{py.minor}.{py.micro}")

    # 2) beets importable + version.
    try:
        import beets  # noqa: F401

        add("beets", True, f"beets {beets.__version__}")
    except Exception as exc:
        add("beets", False, str(exc))
        return checks  # nothing else can work without beets

    # 3) plugin dependencies.
    missing = []
    for mod in ("discogs_client", "mutagen", "requests", "pyperclip"):
        try:
            __import__(mod)
        except Exception:
            missing.append(mod)
    add("plugin-deps", not missing, ", ".join(missing) or "all present")

    # 4) config file + token.
    from .config import discogs_token

    token = discogs_token(cfg)
    if token:
        looks_like_access_token = len(token) == 32
        add(
            "discogs-token",
            True,
            "present" + ("" if looks_like_access_token else " (not a 32-char access token - check!)"),
        )
    else:
        add("discogs-token", False, "missing/placeholder - set discogs.token in config.yaml or DISCOGS_TOKEN env")

    # 5) Discogs API reachable with the token.
    if token:
        try:
            import discogs_client

            db = discogs_client.Client("musik", token=token)
            user = db.user()
            add("discogs-api", True, f"authenticated as {getattr(user, 'username', '?')}")
        except Exception as exc:
            add("discogs-api", False, f"{type(exc).__name__}: {exc}")
    else:
        add("discogs-api", False, "skipped (no token)", hard=False)

    # 6) library directory.
    lib_dir = Path(cfg.library_dir)
    writable = lib_dir.is_dir() and os.access(lib_dir, os.W_OK)
    add("library-dir", writable, str(lib_dir))

    # 7) database opens (and migrates if needed).
    db_file = Path(cfg.db_path)
    if not db_file.exists():
        add("database", False, f"not found: {db_file}", hard=False)
    else:
        try:
            from beets import config as beets_config
            from beets.library import Library

            beets_config.read()
            beets_config.set_file(str(cfg.config_path))
            lib = Library(beets_config["library"].as_path(), beets_config["directory"].as_filename())
            count = 0
            try:
                db = lib._db  # noqa: SLF001
                count = db.get("select count(*) from items")[0][0]
            except Exception:
                pass
            lib._close()  # noqa: SLF001
            add("database", True, f"{db_file} opens ({count} items)" if count else f"{db_file} opens")
        except Exception as exc:
            add("database", False, f"{type(exc).__name__}: {exc}")

    # 8) trash dir creatable.
    try:
        Path(cfg.trash_dir).mkdir(parents=True, exist_ok=True)
        add("trash-dir", True, str(cfg.trash_dir))
    except Exception as exc:
        add("trash-dir", False, str(exc))

    # 9) LLM (informational only).
    if cfg.llm.enabled or os.environ.get(cfg.llm.api_key_env):
        key = cfg.llm.api_key
        add(
            "llm",
            bool(key),
            f"{cfg.llm.base_url} / {cfg.llm.model}" + ("" if key else f" - set ${cfg.llm.api_key_env}"),
            hard=False,
        )

    return checks


def print_report(checks: list[Check]) -> int:
    from rich.console import Console
    from rich.table import Table

    console = Console()
    table = Table(show_header=True, header_style="bold")
    table.add_column("check", style="cyan")
    table.add_column("status")
    table.add_column("detail")
    for c in checks:
        status = "[green]PASS[/green]" if c.ok else ("[red]FAIL[/red]" if c.hard else "[yellow]warn[/yellow]")
        table.add_row(c.name, status, c.detail)
    console.print(table)

    failed = [c for c in checks if not c.ok and c.hard]
    if failed:
        console.print(f"\n[red]{len(failed)} check(s) failed.[/red]")
        return 1
    console.print("\n[green]All hard checks passed.[/green]")
    return 0
