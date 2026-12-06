"""Where reports live: LADDER_HOME/TICKER/{ladder,charts}. Default LADDER_HOME is ~/supply-ladder."""

from pathlib import Path

from .config import get


def home() -> Path:
    return Path(get("home")).expanduser()


def company_dir(ticker: str) -> Path:
    return home() / ticker.upper()
