"""Trash execution, manifest and restore (plain file operations)."""
from pathlib import Path

from musik.dedupe import (
    PlanContext,
    TrashPlan,
    TrackInfo,
    execute_plans,
    find_corrupt_files,
    read_manifest,
    restore_entry,
)
from tests.helpers import make_corrupt_mp3, make_mp3


def t(path, artist="A", title="S", bps=192_000, fmt="MP3"):
    return TrackInfo(
        path=Path(path), artist=artist, title=title,
        length=100.0, filesize=int(bps * 100 / 8), fmt=fmt,
    )


def test_execute_plan_moves_and_records(tmp_path):
    libdir = tmp_path / "lib"
    victim_file = libdir / "Artist" / "01 S.mp3"
    make_mp3(victim_file)
    keeper_file = tmp_path / "better" / "S.wav"
    make_mp3(keeper_file)  # content irrelevant here

    ctx = PlanContext(trash_dir=tmp_path / "_trash", library_dir=libdir)
    plan = TrashPlan(victim=t(str(victim_file)), keeper=t(str(keeper_file), bps=900_000, fmt="FLAC"),
                     reason="lossless-upgrade", note="test")

    logs = []
    execute_plans([plan], ctx, lib=None, log=logs.append)

    dst = tmp_path / "_trash" / "lossless-upgrade" / "Artist" / "01 S.mp3"
    assert dst.is_file()
    assert not victim_file.exists()
    rows = read_manifest(tmp_path / "_trash")
    assert len(rows) == 1
    assert rows[0]["reason"] == "lossless-upgrade"
    assert rows[0]["original_path"] == str(victim_file)


def test_execute_plan_dry_run_moves_nothing(tmp_path):
    libdir = tmp_path / "lib"
    victim_file = libdir / "Artist" / "01 S.mp3"
    make_mp3(victim_file)

    ctx = PlanContext(trash_dir=tmp_path / "_trash", library_dir=libdir)
    plan = TrashPlan(victim=t(str(victim_file)), keeper=t(tmp_path / "k.wav"),
                     reason="better-bitrate")
    execute_plans([plan], ctx, lib=None, dry_run=True, log=lambda s: None)

    assert victim_file.exists()  # untouched
    assert not (tmp_path / "_trash").exists()


def test_restore_roundtrip(tmp_path):
    libdir = tmp_path / "lib"
    victim_file = libdir / "Artist" / "01 S.mp3"
    make_mp3(victim_file)
    ctx = PlanContext(trash_dir=tmp_path / "_trash", library_dir=libdir)
    plan = TrashPlan(victim=t(str(victim_file)), keeper=t(tmp_path / "k.wav"),
                     reason="better-bitrate")
    execute_plans([plan], ctx, lib=None, log=lambda s: None)

    row = restore_entry(tmp_path / "_trash", 1)
    assert victim_file.exists()
    assert not Path(row["trashed_to"]).exists()


def test_find_corrupt_files(tmp_path):
    good = make_mp3(tmp_path / "good" / "ok.mp3")
    bad = make_corrupt_mp3(tmp_path / "bad" / "junk.mp3")
    corrupt = find_corrupt_files(tmp_path)
    assert [str(p) for p in corrupt] == [str(bad)]
