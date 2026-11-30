"""Where the CLI keeps its login (~/.config/puretalk/config.json, readable by you only)."""

import json
import os
from pathlib import Path

DEFAULT_URL = "https://puretalk.chat"


def config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return Path(base) / "puretalk" / "config.json"


def load() -> dict:
    try:
        return json.loads(config_path().read_text())
    except (OSError, ValueError):
        return {}


def save(data: dict) -> None:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def resolve(url=None, token=None):
    """URL and token from arguments, then PURETALK_URL / PURETALK_TOKEN, then the saved login."""
    cfg = load()
    url = url or os.environ.get("PURETALK_URL") or cfg.get("url") or DEFAULT_URL
    token = token or os.environ.get("PURETALK_TOKEN") or cfg.get("token")
    return url.rstrip("/"), token
