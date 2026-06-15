import os
from pathlib import Path

from dotenv import load_dotenv

ENV_PATH = Path(__file__).parent / ".env"
load_dotenv(ENV_PATH)


def get_credentials():
    return os.environ.get("FTC_API_USERNAME", ""), os.environ.get("FTC_API_KEY", "")


def save_credentials(username: str, api_key: str):
    """Persist credentials to the local .env file (overwrites any existing values)."""
    lines = []
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text().splitlines():
            if line.startswith("FTC_API_USERNAME=") or line.startswith("FTC_API_KEY="):
                continue
            lines.append(line)
    lines.append(f"FTC_API_USERNAME={username}")
    lines.append(f"FTC_API_KEY={api_key}")
    ENV_PATH.write_text("\n".join(lines) + "\n")
    os.environ["FTC_API_USERNAME"] = username
    os.environ["FTC_API_KEY"] = api_key
