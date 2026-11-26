"""Where Agent Swarm keeps its code and where it keeps each person's data.

- App dir (`APP_DIR`): code, built-in prompts, `config/defaults/`, `web/dist`.
  An installer replaces it on every update.
- Home dir (`home_dir()`): `config/`, `data/`, `projects/` and the prompts a person
  edited (`prompts/`). Updates never touch it.

`AGENT_SWARM_HOME` sets the home dir. Without it, a git checkout (dev mode) uses
the checkout itself, as before, and an installed copy uses
`%LOCALAPPDATA%\\AgentSwarm\\home`.
"""

from __future__ import annotations

import os
from pathlib import Path

from engine import ROOT_DIR

APP_DIR = ROOT_DIR
HOME_ENV = "AGENT_SWARM_HOME"
DB_NAME = "agent_hq.db"


def is_dev_checkout() -> bool:
    return (APP_DIR / ".git").exists()


def default_installed_home() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "AgentSwarm" / "home"


def home_dir() -> Path:
    env = os.environ.get(HOME_ENV, "").strip()
    if env:
        return Path(env)
    return APP_DIR if is_dev_checkout() else default_installed_home()


def config_dir() -> Path:
    return home_dir() / "config"


def data_dir() -> Path:
    return home_dir() / "data"


def db_path() -> Path:
    return data_dir() / DB_NAME


def web_dist_dir() -> Path:
    return APP_DIR / "web" / "dist"


def prompt_file(home: Path | str, rel: str | Path) -> Path:
    """The prompt a person edited in their home dir, else the built-in one."""
    own = Path(home) / rel
    if own.exists():
        return own
    builtin = APP_DIR / rel
    return builtin if builtin.exists() else own
