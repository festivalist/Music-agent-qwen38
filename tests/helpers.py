"""Fixture generators for tests: tiny but *valid* audio files."""
from __future__ import annotations

import wave
from pathlib import Path

# MPEG-1 Layer III frame header: sync + version/layer/protection + bitrate/samplerate.
# Bitrate index values for 44.1 kHz (MPEG-1 Layer III table).
_MP3_BITRATE_INDEX = {128_000: 9, 160_000: 10, 192_000: 11, 256_000: 13, 320_000: 14}


def _mp3_header(bitrate: int = 128_000) -> bytes:
    index = _MP3_BITRATE_INDEX[bitrate]
    return bytes([0xFF, 0xFB, (index << 4), 0xC8])


def mp3_frame_size(bitrate: int = 128_000, samplerate: int = 44_100) -> int:
    return int(144 * bitrate / samplerate)  # 417 for 128k/44.1k


def make_mp3(path: str | Path, frames: int = 100, bitrate: int = 128_000) -> Path:
    """Write a minimal valid silent MP3 (MPEG-1 Layer III).

    ``bitrate`` must be one of the supported MPEG-1 Layer III values; it is
    encoded in every frame header so mutagen/beets report that bitrate.
    """
    path = Path(path)
    header = _mp3_header(bitrate)
    frame = header + b"\x00" * (mp3_frame_size(bitrate) - len(header))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(frame * frames)
    return path


def make_wav(path: str | Path, samples: int = 100 * 1152, samplerate: int = 44_100) -> Path:
    """Write a silent mono 16-bit WAV with the given sample count."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(samplerate)
        w.writeframes(b"\x00\x00" * samples)
    return path


def tag_file(
    path: str | Path,
    artist: str,
    title: str,
    album: str | None = None,
    albumartist: str | None = None,
    track: int | None = None,
) -> Path:
    """Write basic tags (ID3 for MP3, INFO for WAV).

    Optional ``album``/``albumartist``/``track`` make the file importable as
    a proper beets album item.
    """
    from mutagen import File

    f = File(str(path))
    if f.tags is None:
        f.add_tags()

    values = {"TPE1": artist, "TIT2": title}
    if album is not None:
        values["TALB"] = album
    if albumartist is not None:
        values["TPE2"] = albumartist
    if track is not None:
        values["TRCK"] = str(track)

    from mutagen.id3 import ID3, TALB, TIT2, TPE1, TPE2, TRCK

    # Modern mutagen requires Frame instances for ID3 tags; each key needs
    # its concrete class (a bare TextFrame has no frame_name and corrupts
    # the tag on save).
    frames = {
        "TPE1": TPE1,
        "TIT2": TIT2,
        "TALB": TALB,
        "TPE2": TPE2,
        "TRCK": TRCK,
    }

    if isinstance(f.tags, ID3):
        for key, value in values.items():
            f.tags[key] = frames[key](encoding=3, text=[value])
    else:  # e.g. WAV INFO tags accept plain strings
        for key, value in values.items():
            f.tags[key] = value
    f.save()
    return path


def make_corrupt_mp3(path: str | Path) -> Path:
    """An .mp3 that looks like ID3 but has no valid MPEG frames."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\x00" * 1150)
    return path
