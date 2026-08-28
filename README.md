# musik — drag-and-drop beets music library importer

`musik` wraps [beets](https://beets.io/) 2.x in a small CLI built for one workflow:
**drag & drop folders of music into a PowerShell window (or desktop shortcut) and get them
into a clean, deduplicated library with minimal input.** It is tuned for rock and electronic
music libraries that mix albums, EPs, discographies, compilations, Spotify playlist exports
and "Top 100" file dumps.

## Features

- **Drag & drop import** — drop files/folders into the PowerShell window (or use
  `--clipboard` / explicit paths). Strong metadata matches are applied automatically; you are
  only asked about genuinely ambiguous ones. `--quiet` never prompts at all (skip untaggable,
  apply strong matches) for fast bulk imports of large libraries.
- **Quality dedupe with trash-with-reason** — if the same track already exists in better
  quality, the worse file is *moved* into `_trash/<reason>/…` (never deleted), a row is appended
  to an audit manifest, and the victim's beets DB entry is removed. See
  [Dedupe rules](#dedupe-rules).
- **Live tracks are safe** — `live`, `acoustic`, `instrumental`, `karaoke`, `a cappella`,
  `demo`, `bootleg`, `remix` and re-recordings count as *different recordings*: a better studio
  version never trashes your live take (and vice versa). Remasters/deluxe editions are the same
  performance, so they *can* be upgraded.
- **Playlists** — resolve `.m3u8`/`.txt` playlist files against the library
  (`musik playlist`), and write any imported batch to `Playlists\<NAME>.m3u8` with
  `--playlist NAME`.
- **Optional LLM assist** — an OpenAI-compatible chat model (DeepSeek by default) can answer
  ambiguous matching questions. Entirely opt-in per run (`--llm`) and fail-soft: no key, network
  error or bad response just falls back to normal prompting.
- **`musik doctor`** — validates environment, config and tokens before you import anything.

## Requirements

- Windows with PowerShell (5.1+), Python 3.9+ (developed on 3.11)
- Network access during imports for metadata (MusicBrainz/Discogs/Last.fm); a Discogs token is
  strongly recommended, an LLM API key only if you use `--llm`
- A target library directory (the example config uses `F:\Musik`)

## Quick start

```powershell
git clone <this repo> musik
cd musik
powershell -NoProfile -ExecutionPolicy Bypass -File setup.ps1
.venv\Scripts\python.exe -m musik doctor
```

`setup.ps1` does the following:

1. Creates `.venv` (falls back to `uv venv` if `ensurepip` is broken).
2. Installs beets + plugins — fast path via `uv pip install -e ".[dev]"`, standard path via
   `pip install -e ".[dev]"`, and a last-resort dependency-only install with a `.pth` link plus
   a `.venv\Scripts\musik.ps1` shim for sandboxes that block PEP 660 builds.
3. Copies `config.example.yaml` → `config.yaml` (only if missing) and injects your Discogs token
   from `discogs_token.json` while the config still holds the placeholder.
4. Creates two desktop shortcuts: **Musik Import** (plain) and **Musik Import + LLM**.

Then import by dragging folders into either shortcut's window, or run:

```powershell
.venv\Scripts\python.exe -m musik import <folder> [more paths...]
# or, after a normal install where the console script exists:
musik import <folder>
```

## Usage

| Command | What it does |
| --- | --- |
| `musik import [paths…]` | Import dropped/pasted files & folders. Options: `--clipboard`, `--quiet`, `--llm`, `--singletons`, `--playlist NAME`, `--config PATH`, `-v`. |
| `musik playlist <file>` | Resolve a `.m3u8`/`.txt` playlist against the library; reports matches and missing entries. |
| `musik upgrade [--full] [--dry-run]` | Quality-dedupe pass over the whole library. `--full` also scans for corrupt/unparseable files and trashes them (`corrupt-no-audio`). `--dry-run` prints planned moves only. |
| `musik trash list` / `musik trash restore <index>` | List manifest entries (1-based index) or move one back to its original path; the restored file is re-added to the beets DB. |
| `musik doctor` | Validate environment, config and tokens. |

Every command accepts `--config PATH` to point at an alternate `config.yaml`.

### Typical session

```powershell
# 1) verify setup once
.venv\Scripts\python.exe -m musik doctor

# 2) drop a folder of rips into the "Musik Import" shortcut window, press Enter
#    (or: .venv\Scripts\python.exe -m musik import D:\Downloads\new-rips)

# 3) later, sweep the whole library for duplicates / corrupt files
.venv\Scripts\python.exe -m musik upgrade --full --dry-run   # preview
.venv\Scripts\python.exe -m musik upgrade --full             # apply

# 4) audit what was trashed and undo a single entry if needed
.venv\Scripts\python.exe -m musik trash list
.venv\Scripts\python.exe -m musik trash restore 7
```

## Dedupe rules

Two library items are upgrade candidates only when they are the **same recording**:

1. **Core key match** — artist + title after NFKC normalization, dash unification (U+2010…U+2212),
   case/punctuation folding, and removal of *soft* qualifiers: `remaster(ed/ing)`, `edit(ed)`,
   `version(s)`, `deluxe`, `bonus(es)` — including the year that accompanies them
   (`"Song (Remastered 2019)"` ≡ `"Song"`). Titles without soft qualifiers are compared verbatim,
   so `"Song 2019"` and `"Song 2020"` stay distinct.
2. **Hard qualifier match** — `live`, `acoustic`, `instrumental`, `karaoke`, `a cappella`,
   `demo`, `bootleg`, `remix`/`mix`, re-record must be present in *both* or *neither*. A live take
   and its studio original are different tracks, full stop.
3. **Duration sanity** — when both lengths are known they must agree within 10 %.

Quality is scored as *lossless class first, then effective bitrate* (file size ÷ duration):
FLAC/WAV/AIFF/ALAC beat any lossy file; otherwise higher bps wins. An upgrade happens when the
newer file is lossless and the older isn't (reason `lossless-upgrade`), or when its score exceeds
the old one by more than 5 % (reason `better-bitrate`). Equal quality never triggers a move.

On an upgrade, the victim file is moved to `_trash/<reason>/<original relative path>`, a row is
appended to `_trash/manifest.csv` (`timestamp, reason, original_path, trashed_to, kept_path,
victim_bps, kept_bps, note`), and the victim's beets DB entry is removed. Nothing is ever hard
deleted — `musik trash restore <index>` undoes any single entry.

## LLM assist (optional)

- Any **OpenAI-compatible** chat-completions endpoint; defaults to DeepSeek
  (`https://api.deepseek.com/v1`, model `deepseek-chat`).
- The API key is read from the environment variable named by
  `musik.llm.api_key_env` in your config (default: `MUSIK_LLM_API_KEY`):

  ```powershell
  setx MUSIK_LLM_API_KEY "sk-..."   # new terminals only; or $env:MUSIK_LLM_API_KEY per session
  ```

- The LLM is consulted **only** when you pass `--llm` *and* the key exists. It answers ambiguous
  matching questions (e.g. which of two candidate albums a track belongs to). Any failure — no
  key, network error, malformed response — degrades gracefully to normal prompting; imports never
  block on the LLM.

## Configuration reference

`config.yaml` is your local beets config plus a `musik:` section (see `config.example.yaml`;
the example targets `F:\Musik`). Key parts:

```yaml
directory: F:\Musik                 # library root
library: F:\Musik\beets-library.db  # beets SQLite DB

plugins:
    musicbrainz: {}
    discogs:
        token: PASTE_DISCOGS_TOKEN_HERE   # env DISCOGS_TOKEN takes precedence
    lastgenre:
        auto: yes
        source: album
        count: 3
        prefer_specific: yes
        canonical: yes
        force: no
    chroma: {}
    fromfilename: {}
    duplicates: {}
    fetchart:
        auto: yes
        sources: [filesystem, coverart, itunes, amazon, albumart]
        minwidth: 500
        maxwidth: 1500
        enforce_ratio: yes

import:
    copy: no      # move files instead of copying (set true to keep originals)
    write: yes    # write tags into the files
    move: yes     # move into the library layout after import

paths:            # beets path format strings
  default:   "$albumartist/$original_year - $album%aunique{}/%if{$multidisc,$disc-}$track $title"
  singleton: "Singles/$artist - $title%aunique{}"
  comp:      "Compilations/$album%aunique{}/$track $title"

musik:
    trash_dir: F:\Musik\_trash   # where trashed files go (per-reason subfolders + manifest.csv)
    llm:
        enabled: false           # informational; the real gate is --llm + API key env var
        base_url: https://api.deepseek.com/v1
        model: deepseek-chat
        api_key_env: MUSIK_LLM_API_KEY
```

Notes:

- `config.yaml` and `discogs_token.json` are **gitignored** — never commit tokens.
- The Discogs token can live in the config *or* the `DISCOGS_TOKEN` environment variable; the
  env var wins.
- `import.copy: no` + `move: yes` means dropped files are moved into the library layout (the
  drag-and-drop workflow). Set `copy: true` if you want to keep your originals in place.

## Development

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[dev]"
.venv\Scripts\python.exe -m pytest tests -q     # fully offline, ~40 tests
```

The test suite is **offline by default**: integration tests build synthetic MP3s with mutagen,
run a real beets `Library` against a temp config (`plugins: []`) and temp library/statefile, and
exercise the full import → dedupe → trash → restore path. Tests that need network access are
marked `network` and skipped unless you opt in.

### Project layout

```
musik/            package (cli, importer, dedupe, llm, config, playlists)
tests/            offline unit + integration tests (synthetic MP3 helpers in tests/helpers.py)
shortcuts/        import.ps1 / import-llm.ps1 — the desktop-shortcut entry scripts
setup.ps1         one-shot installer (venv, deps, config bootstrap, shortcuts)
config.example.yaml
```

## License

MIT
