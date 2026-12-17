from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = BASE_DIR / "data" / "wasool.db"


def _normalize_sqlite_url(value: str) -> str:
    # Accept both relative sqlite URLs and plain filesystem paths.
    if value.startswith("sqlite:///"):
        raw = value.removeprefix("sqlite:///")
        if raw.startswith("./"):
            return f"sqlite:///{(BASE_DIR / raw[2:]).as_posix()}"
        if raw in {"", ":memory:"}:
            return value
        # Preserve absolute Windows/posix paths.
        return f"sqlite:///{Path(raw).as_posix()}"
    return f"sqlite:///{Path(value).as_posix()}"


@dataclass(frozen=True)
class Settings:
    groq_api_key: str
    groq_model: str
    hindsight_api_key: str
    hindsight_base_url: str | None
    secret_key: str
    database_url: str
    demo_mode: bool

    @property
    def database_path(self) -> Path | None:
        prefix = "sqlite:///"
        if not self.database_url.startswith(prefix):
            return None
        raw = self.database_url.removeprefix(prefix)
        if raw == ":memory:":
            return None
        return Path(raw)


def load_settings(*, require_external_apis: bool = False) -> Settings:
    """Load settings from environment/.env.

    Core app settings are always validated. External API settings are validated
    only when required (e.g., agent/memory workflows) so DB-first workflows and
    tests can run without fake credentials.
    """
    load_dotenv(BASE_DIR / ".env")

    missing: list[str] = []
    required_core = ["SECRET_KEY"]
    required_external = ["GROQ_API_KEY", "GROQ_MODEL", "HINDSIGHT_API_KEY"]
    for name in required_core:
        if not os.getenv(name):
            missing.append(name)
    if require_external_apis:
        for name in required_external:
            if not os.getenv(name):
                missing.append(name)
    if missing:
        raise RuntimeError(
            "Missing required environment variable(s): " + ", ".join(sorted(missing))
        )

    database_url = os.getenv("DATABASE_URL") or f"sqlite:///{DEFAULT_DB_PATH.as_posix()}"
    database_url = _normalize_sqlite_url(database_url)

    demo_mode_raw = os.getenv("DEMO_MODE", "true").strip().lower()
    demo_mode = demo_mode_raw in {"1", "true", "yes", "on"}

    return Settings(
        groq_api_key=os.getenv("GROQ_API_KEY", ""),
        groq_model=os.getenv("GROQ_MODEL", ""),
        hindsight_api_key=os.getenv("HINDSIGHT_API_KEY", ""),
        hindsight_base_url=(os.getenv("HINDSIGHT_BASE_URL") or "https://api.hindsight.ai").rstrip("/"),
        secret_key=os.environ["SECRET_KEY"],
        database_url=database_url,
        demo_mode=demo_mode,
    )


def get_settings(*, require_external_apis: bool = False) -> Settings:
    return load_settings(require_external_apis=require_external_apis)
