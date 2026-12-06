"""Per-user settings: Anthropic key, SEC contact string, workspace folder.

Order of precedence: environment variable, then ~/.config/supply-ladder-report/config.json (written by `ladder init`).
"""

import json
import os
from pathlib import Path

CONFIG_PATH = Path(os.environ.get("LADDER_CONFIG", "~/.config/supply-ladder-report/config.json")).expanduser()
ENV = {"anthropic_api_key": "ANTHROPIC_API_KEY", "sec_user_agent": "SEC_USER_AGENT", "home": "LADDER_HOME",
       "extract_model": "LADDER_EXTRACT_MODEL", "verify_model": "LADDER_VERIFY_MODEL"}
DEFAULTS = {"home": "~/supply-ladder", "extract_model": "claude-haiku-5-5", "verify_model": "claude-sonnet-5-5"}


def load() -> dict:
    try:
        return json.loads(CONFIG_PATH.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save(cfg: dict) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=1))
    CONFIG_PATH.chmod(0o600)          # holds an API key


def get(key: str, required: bool = False) -> str | None:
    val = os.environ.get(ENV[key]) or load().get(key) or DEFAULTS.get(key)
    if required and not val:
        raise SystemExit(f"{key} is not set. Run `ladder init` (or set {ENV[key]}).")
    return val
