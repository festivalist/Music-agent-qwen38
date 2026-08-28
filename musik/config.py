"""Configuration loading for musik.

Reads the beets YAML config (which also carries the ``musik:`` application
section) and exposes it as a small typed object. The real config file is
gitignored; only ``config.example.yaml`` is committed.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

APP_NAME = "musik"

# Candidate locations for config.yaml, in priority order.
DEFAULT_CONFIG_CANDIDATES = (
    Path("config.yaml"),  # current working directory
    Path(__file__).resolve().parent.parent / "config.yaml",  # repo root
)


class ConfigError(RuntimeError):
    """Raised when the configuration is missing or unusable."""


@dataclass
class LlmConfig:
    enabled: bool = False
    base_url: str = "https://api.deepseek.com/v1"
    model: str = "deepseek-chat"
    api_key_env: str = "MUSIK_LLM_API_KEY"

    @property
    def api_key(self) -> str | None:
        key = os.environ.get(self.api_key_env, "").strip()
        return key or None


@dataclass
class MusikConfig:
    config_path: Path
    library_dir: Path
    db_path: Path
    trash_dir: Path
    llm: LlmConfig = field(default_factory=LlmConfig)

    @property
    def app_data_dir(self) -> Path:
        """Per-library runtime data (review log, lock file)."""
        return self.library_dir / ".musik"

    @property
    def review_path(self) -> Path:
        return self.app_data_dir / "review.jsonl"

    @property
    def manifest_path(self) -> Path:
        return self.trash_dir / "manifest.csv"

    @property
    def lock_path(self) -> Path:
        return self.app_data_dir / "import.lock"


def find_config(explicit: str | os.PathLike | None = None) -> Path:
    """Locate the config file. Raises ConfigError if none is usable."""
    if explicit:
        path = Path(explicit)
        if not path.is_file():
            raise ConfigError(f"config file not found: {path}")
        return path.resolve()
    for cand in DEFAULT_CONFIG_CANDIDATES:
        p = cand.resolve()
        if p.is_file():
            return p
    raise ConfigError(
        "no config.yaml found (looked in CWD and repo root). "
        "Copy config.example.yaml to config.yaml first."
    )


def _get(mapping, key, default=None):
    """Safe dict access for possibly-missing YAML sections."""
    if not isinstance(mapping, dict):
        return default
    val = mapping.get(key)
    return default if val is None else val


def load_config(path: str | os.PathLike | Path) -> MusikConfig:
    """Parse the YAML config into a :class:`MusikConfig`."""
    path = Path(path)
    with open(path, "r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}

    library_dir = Path(str(_get(raw, "directory", "F:\\Musik")))
    db_path = Path(str(_get(raw, "library", str(library_dir / "beets-library.db"))))

    app = _get(raw, APP_NAME, {}) or {}
    trash_dir = Path(str(_get(app, "trash_dir", str(library_dir / "_trash"))))

    llm_raw = _get(app, "llm", {}) or {}
    llm = LlmConfig(
        enabled=bool(_get(llm_raw, "enabled", False)),
        base_url=str(_get(llm_raw, "base_url", "https://api.deepseek.com/v1")).rstrip("/"),
        model=str(_get(llm_raw, "model", "deepseek-chat")),
        api_key_env=str(_get(llm_raw, "api_key_env", "MUSIK_LLM_API_KEY")),
    )

    return MusikConfig(
        config_path=path.resolve(),
        library_dir=library_dir,
        db_path=db_path,
        trash_dir=trash_dir,
        llm=llm,
    )


def raw_config(cfg: MusikConfig) -> dict:
    """Return the raw YAML dict (used to hand beets its config path)."""
    with open(cfg.config_path, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def discogs_token(cfg: MusikConfig) -> str | None:
    """Discogs access token: DISCOGS_TOKEN env var wins over config file."""
    env = os.environ.get("DISCOGS_TOKEN", "").strip()
    if env:
        return env
    raw = raw_config(cfg)
    token = str(_get(_get(raw, "discogs", {}), "token", "")).strip()
    if not token or "PASTE" in token.upper():
        return None
    return token
