"""Persist the open tournament tabs across page refreshes/sessions."""

import json
from pathlib import Path

STATE_PATH = Path(__file__).parent / "tournaments.json"


def load_tournaments(default_season):
    if STATE_PATH.exists():
        try:
            data = json.loads(STATE_PATH.read_text())
            if data:
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return [{"id": 1, "label": "Tournament 1", "season": default_season, "event_code": "", "loaded": False}]


def save_tournaments(tournaments):
    try:
        STATE_PATH.write_text(json.dumps(tournaments, indent=2))
    except OSError:
        pass
