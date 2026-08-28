"""End-to-end import through beets (fully offline) + quality dedupe pass.

These tests run a real :class:`beets.library.Library` in a temp directory:
no network, no autotagging (``import.auto: no``), plugins disabled. They
verify the whole pipeline that ``musik import`` uses: setup_beets ->
import_paths -> build_index -> plan_upgrades -> execute_plans -> manifest /
restore.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from musik.config import load_config
from musik.dedupe import (
    PlanContext,
    execute_plans,
    plan_upgrades,
    read_manifest,
    restore_entry,
)
from musik.importer import all_item_ids, build_index, import_paths, setup_beets

from tests.helpers import make_mp3, tag_file

CONFIG_TEMPLATE = """\
directory: {libdir}
library: {dbpath}
statefile: {statefile}
plugins: []
fetchart:
    auto: no
lastgenre:
    auto: no
import:
    auto: no
    copy: yes
    write: yes
    quiet_fallback: asis
"""


@pytest.fixture()
def lib_env(tmp_path):
    """A throwaway beets library + config (fresh per test).

    ``statefile`` is redirected into the temp dir so tests never touch the
    user's real %APPDATA%\\beets state.
    """
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        CONFIG_TEMPLATE.format(
            libdir=tmp_path / "lib",
            dbpath=tmp_path / "beets.db",
            statefile=tmp_path / "state.pickle",
        ),
        encoding="utf-8",
    )
    cfg = load_config(cfg_file)
    lib = setup_beets(cfg)
    return cfg, lib


def _titles(lib) -> set[str]:
    return {str(i.get("title")) for i in lib.items()}


def _import_and_plan(lib, cfg, src: Path):
    """Import ``src`` and run the same dedupe pass cmd_import does."""
    before = all_item_ids(lib)
    import_paths(lib, cfg, [str(src)], quiet=True)
    index = build_index(lib)
    added = [t for g in index.values() for t in g if t.item_id not in before]
    ctx = PlanContext(trash_dir=cfg.trash_dir, library_dir=cfg.library_dir)
    plans = plan_upgrades(added, index, ctx)
    return index, added, ctx, plans


def test_remaster_upgrade_trashes_worse_copy_and_restores(lib_env, tmp_path):
    """A better remaster displaces the worse original (Scope.md rule)."""
    cfg, lib = lib_env

    # 1) Import the original at 128 kbps.
    src = tmp_path / "src"
    p1 = make_mp3(src / "Test Artist" / "Album" / "01 Song.mp3", bitrate=128_000)
    tag_file(p1, artist="Test Artist", title="Song", album="Album", track=1)

    import_paths(lib, cfg, [str(src)], quiet=True)
    assert _titles(lib) == {"Song"}

    # 2) Import the remaster at 320 kbps -> must displace the original.
    src2 = tmp_path / "src2"
    p2 = make_mp3(
        src2 / "Test Artist" / "Album" / "01 Song (Remastered 2019).mp3",
        bitrate=320_000,
    )
    tag_file(p2, artist="Test Artist", title="Song (Remastered 2019)", album="Album", track=1)

    _index, added, ctx, plans = _import_and_plan(lib, cfg, src2)
    assert len(added) == 1
    assert len(plans) == 1
    plan = plans[0]
    assert plan.reason == "better-bitrate"
    # beets may renumber the file on import; match by title, not filename.
    assert plan.victim.title == "Song"

    execute_plans(plans, ctx, lib=lib, log=lambda s: None)

    # Victim moved into _trash/better-bitrate/..., keeper untouched.
    trashed = ctx.destination(plan.victim, plan.reason)
    assert trashed.is_file()
    assert not plan.victim.path.exists()
    assert plan.keeper.path.is_file()

    # DB entry for the victim is gone; only the remaster remains.
    assert _titles(lib) == {"Song (Remastered 2019)"}

    # Manifest recorded the move; restore puts the file back.
    rows = read_manifest(cfg.trash_dir)
    assert len(rows) == 1
    assert rows[0]["reason"] == "better-bitrate"
    restored = restore_entry(cfg.trash_dir, 1)
    assert Path(restored["original_path"]).is_file()
    assert not trashed.exists()


def test_live_version_is_never_trashed(lib_env, tmp_path):
    """A higher-quality live version must NOT displace the studio original."""
    cfg, lib = lib_env

    src = tmp_path / "src"
    p1 = make_mp3(src / "Test Artist" / "Album" / "01 Song.mp3", bitrate=128_000)
    tag_file(p1, artist="Test Artist", title="Song", album="Album", track=1)
    import_paths(lib, cfg, [str(src)], quiet=True)

    # 320 kbps live version: strictly better quality, different recording.
    src2 = tmp_path / "src2"
    p2 = make_mp3(
        src2 / "Test Artist" / "Album" / "02 Song (Live).mp3", bitrate=320_000
    )
    tag_file(p2, artist="Test Artist", title="Song (Live)", album="Album", track=2)

    _index, added, ctx, plans = _import_and_plan(lib, cfg, src2)
    assert len(added) == 1
    assert plans == []  # live is a different recording: never trashed

    # Both versions coexist in the library.
    assert _titles(lib) == {"Song", "Song (Live)"}


def test_equal_quality_does_not_trigger_upgrade(lib_env, tmp_path):
    """Same bitrate remaster: no displacement (needs strictly better)."""
    cfg, lib = lib_env

    src = tmp_path / "src"
    p1 = make_mp3(src / "Test Artist" / "Album" / "01 Song.mp3", bitrate=192_000)
    tag_file(p1, artist="Test Artist", title="Song", album="Album", track=1)
    import_paths(lib, cfg, [str(src)], quiet=True)

    src2 = tmp_path / "src2"
    p2 = make_mp3(
        src2 / "Test Artist" / "Album" / "01 Song (Remastered 2019).mp3",
        bitrate=192_000,
    )
    tag_file(p2, artist="Test Artist", title="Song (Remastered 2019)", album="Album", track=1)

    _index, added, ctx, plans = _import_and_plan(lib, cfg, src2)
    assert len(added) == 1
    assert plans == []
    assert _titles(lib) == {"Song", "Song (Remastered 2019)"}
