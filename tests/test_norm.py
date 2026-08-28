"""Normalization, version guards and quality decisions (pure logic)."""
from pathlib import Path

import pytest

from musik.dedupe import (
    TrackInfo,
    hard_qualifiers,
    normalize,
    quality,
    same_track,
    track_key,
    upgrade_decision,
)


def t(artist, title, length=200.0, bps=192_000, fmt="MP3", path="x.mp3"):
    filesize = int(bps * length / 8)
    return TrackInfo(
        path=Path(path), artist=artist, title=title,
        length=length, filesize=filesize, fmt=fmt,
    )


# ---------------------------------------------------------------- normalize


def test_normalize_unifies_unicode_dashes():
    # U+2010 hyphen vs ASCII hyphen (real case: "Lexy & K‐Paul").
    assert normalize("Lexy & K\u2010Paul") == normalize("Lexy & K-Paul")
    assert track_key("A\u2014B", "C") == track_key("A-B", "c")


def test_normalize_case_and_punctuation():
    assert normalize("Hello, World! (2020)") == "hello world 2020"
    assert normalize(None) == ""


# ------------------------------------------------------------ qualifiers


def test_live_is_hard_qualifier():
    assert hard_qualifiers("Bohemian Rhapsody (Live)") == {"live"}
    assert hard_qualifiers("Bohemian Rhapsody") == set()


def test_remix_and_rerecord_are_hard():
    assert "remix" in hard_qualifiers("Blue Moon (Remix)")
    # Real library case: re-recorded/remastered is a different recording.
    qs = hard_qualifiers("Boogie Oogie Oogie (Re-Recorded / Remastered)")
    assert "rerecord" in qs


def test_remaster_is_soft_not_hard():
    assert "remaster" not in hard_qualifiers("Album (Remastered 2019)")


# ------------------------------------------------------------- same_track


def test_live_vs_studio_never_same_track():
    a = t("Queen", "Bohemian Rhapsody")
    b = t("Queen", "Bohemian Rhapsody (Live at Wembley)")
    assert not same_track(a, b)


def test_remix_vs_original_never_same_track():
    a = t("Disco Maniacs", "Blue Moon")
    b = t("Disco Maniacs", "Blue Moon (Remix)")
    assert not same_track(a, b)


def test_remaster_of_same_performance_is_same_track():
    a = t("Artist", "Song (Remastered 2019)")
    b = t("Artist", "Song")
    assert same_track(a, b)


def test_duration_mismatch_blocks_same_track():
    a = t("Artist", "Song", length=200.0)
    b = t("Artist", "Song", length=300.0)
    assert not same_track(a, b)
    c = t("Artist", "Song", length=210.0)  # within 10 %
    assert same_track(a, c)


def test_unknown_duration_does_not_block():
    a = t("Artist", "Song", length=0.0)
    b = t("Artist", "Song")
    assert same_track(a, b)


# --------------------------------------------------------- upgrade_decision


def test_higher_bitrate_wins():
    old = t("A", "S", bps=192_000)
    new = t("A", "S", bps=320_000)
    assert upgrade_decision(old, new) == (True, "better-bitrate")


def test_equal_bitrate_does_not_trigger():
    old = t("A", "S", bps=192_000)
    new = t("A", "S", bps=192_000)
    assert upgrade_decision(old, new) == (False, "")


def test_small_bitrate_delta_does_not_trigger():
    old = t("A", "S", bps=192_000)
    new = t("A", "S", bps=200_000)  # +4.2 % < 5 % threshold
    assert upgrade_decision(old, new) == (False, "")


def test_lossless_beats_any_lossy():
    old = t("A", "S", bps=320_000, fmt="MP3")
    new = t("A", "S", bps=900_000, fmt="FLAC")
    assert upgrade_decision(old, new) == (True, "lossless-upgrade")


def test_wav_is_lossless():
    info = t("A", "S", bps=705_600, fmt="WAVE")
    assert quality(info).lossless
