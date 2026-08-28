"""Playlist parsing, resolution and m3u8 writing."""
import os

from musik.dedupe import TrackInfo, track_key
from musik.playlists import (
    parse_playlist,
    resolve_entries,
    write_m3u8,
)
from tests.helpers import make_mp3

# Mirrors the real file in F:\Musik\Playlists (mixed comma / dash EXTINF).
M3U8 = """#EXTM3U
# ERGEBNIS: 99/100 Titel verfuegbar
#EXTINF:386,Quincy Jones, Dune - Ai No Corrida
..\\Singles\\Quincy Jones, Dune\\Ai No Corrida.mp3
#EXTINF:234,Donna Summer - Bad Girls
..\\Donna Summer\\1983 - Walk Away_ Collector's Edition (The Best of 1977-1980)\\01 Bad Girls.mp3
# MISSING: Some Artist - Unavailable Song
"""


def write_m3u8_file(tmp_path, name="pl.m3u8"):
    p = tmp_path / "Playlists" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(M3U8, encoding="utf-8")
    return p


def test_parse_m3u8_comma_and_dash(tmp_path):
    p = write_m3u8_file(tmp_path)
    entries = parse_playlist(p)
    assert len(entries) == 2  # the "# MISSING:" comment line is skipped
    e1, e2 = entries
    assert (e1.artist, e1.title) == ("Quincy Jones, Dune", "Ai No Corrida")
    assert e1.length == 386.0
    assert e1.path == r"..\Singles\Quincy Jones, Dune\Ai No Corrida.mp3"
    assert (e2.artist, e2.title) == ("Donna Summer", "Bad Girls")


def test_parse_txt_playlist(tmp_path):
    p = tmp_path / "list.txt"
    p.write_text("Artist A - Song One\nArtist B - Song Two\n\n# comment\nBare Title\n", encoding="utf-8")
    entries = parse_playlist(p)
    assert [(e.artist, e.title) for e in entries] == [
        ("Artist A", "Song One"),
        ("Artist B", "Song Two"),
        ("", "Bare Title"),
    ]


def test_resolve_by_path_and_by_key(tmp_path):
    p = write_m3u8_file(tmp_path)
    # Create the first file on disk (relative to Playlists dir).
    target = tmp_path / "Singles" / "Quincy Jones, Dune" / "Ai No Corrida.mp3"
    make_mp3(target)

    index = {
        track_key("Donna Summer", "Bad Girls"): [
            TrackInfo(path=tmp_path / "x" / "bad girls.mp3", artist="Donna Summer",
                      title="Bad Girls", length=234.0, filesize=1_000_000, fmt="MP3")
        ]
    }
    resolved = resolve_entries(parse_playlist(p), index, p.parent)
    assert len(resolved) == 2
    assert resolved[0].found  # via explicit relative path
    assert resolved[1].found  # via artist+title key


def test_write_m3u8_roundtrip(tmp_path):
    p = write_m3u8_file(tmp_path)
    target = tmp_path / "Singles" / "Quincy Jones, Dune" / "Ai No Corrida.mp3"
    make_mp3(target)
    index = {
        track_key("Donna Summer", "Bad Girls"): [
            TrackInfo(path=tmp_path / "Donna Summer" / "01 Bad Girls.mp3",
                      artist="Donna Summer", title="Bad Girls",
                      length=234.0, filesize=1_000_000, fmt="MP3")
        ]
    }
    resolved = resolve_entries(parse_playlist(p), index, p.parent)
    out = tmp_path / "Playlists" / "out.m3u8"
    found, total = write_m3u8(out, resolved, out.parent)
    assert (found, total) == (2, 2)

    text = out.read_text(encoding="utf-8")
    assert text.startswith("#EXTM3U")
    assert "#EXTINF:234,Donna Summer - Bad Girls" in text
    # relative path from Playlists dir to the file
    rel = os.path.relpath(str(target), str(out.parent)).replace(os.sep, "\\")
    assert rel in text


def test_write_m3u8_missing_as_comment(tmp_path):
    p = write_m3u8_file(tmp_path)
    resolved = resolve_entries(parse_playlist(p), {}, p.parent)  # nothing resolves
    out = tmp_path / "Playlists" / "out.m3u8"
    found, total = write_m3u8(out, resolved, out.parent)
    assert found == 0 and total == 2
    text = out.read_text(encoding="utf-8")
    assert "# MISSING: Some Artist - Unavailable Song" not in text  # that line was a comment in input
    assert text.count("# MISSING:") == 2
