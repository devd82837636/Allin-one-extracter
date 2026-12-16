from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "y", "on"}


def _int(name: str, default: int) -> int:
    raw = os.getenv(name)
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return default


def _float(name: str, default: float) -> float:
    raw = os.getenv(name)
    try:
        return float(str(raw).strip())
    except (TypeError, ValueError):
        return default


@dataclass
class Config:
    token: str
    admin_ids: set[int]
    data_dir: Path
    db_path: Path
    tmp_dir: Path
    recipes_dir: Path
    max_upload_mb: int
    default_daily_extracts: int
    default_daily_sends: int
    max_items_per_batch: int
    require_approval: bool
    public_mode: bool
    send_delay: float
    download_timeout: int
    ffmpeg_bin: str
    log_level: str
    drop_pending_updates: bool
    # Big files: cut them into ordered parts instead of skipping them.
    # A file is always downloaded first (up to max_download_mb), then split to fit
    # the upload limit — otherwise "too big" would mean "never split".
    split_large: bool = True
    max_split_parts: int = 30
    max_download_mb: int = 900
    user_recipes_dir: Path = field(default_factory=lambda: Path("./data/recipes"))

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def max_download_bytes(self) -> int:
        return max(self.max_upload_bytes, self.max_download_mb * 1024 * 1024)


def load_config() -> Config:
    token = (os.getenv("BOT_TOKEN") or "").strip()
    if not token:
        raise SystemExit("BOT_TOKEN is missing. Copy .env.example to .env and fill it in.")

    admins: set[int] = set()
    for chunk in (os.getenv("ADMIN_IDS") or "").replace(";", ",").split(","):
        chunk = chunk.strip()
        if chunk.lstrip("-").isdigit():
            admins.add(int(chunk))
    if not admins:
        raise SystemExit("ADMIN_IDS is missing. Put your Telegram numeric id there (use /myid to find it).")

    data_dir = Path(os.getenv("DATA_DIR") or "./data").expanduser()
    tmp_dir = data_dir / "tmp"
    data_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)

    return Config(
        token=token,
        admin_ids=admins,
        data_dir=data_dir,
        db_path=data_dir / "batchx.sqlite3",
        tmp_dir=tmp_dir,
        recipes_dir=Path(os.getenv("RECIPES_DIR") or "./app/adapters/recipes"),
        max_upload_mb=max(1, _int("MAX_UPLOAD_MB", 49)),
        default_daily_extracts=max(0, _int("DEFAULT_DAILY_EXTRACTS", 10)),
        default_daily_sends=max(0, _int("DEFAULT_DAILY_SENDS", 30)),
        max_items_per_batch=max(1, _int("MAX_ITEMS_PER_BATCH", 500)),
        require_approval=_bool("REQUIRE_APPROVAL", True),
        public_mode=_bool("PUBLIC_MODE", True),
        send_delay=max(0.0, _float("SEND_DELAY", 1.2)),
        download_timeout=max(10, _int("DOWNLOAD_TIMEOUT", 60)),
        ffmpeg_bin=os.getenv("FFMPEG_BIN") or "ffmpeg",
        log_level=(os.getenv("LOG_LEVEL") or "INFO").upper(),
        # On a host that sleeps (e.g. Render free) keep the offline backlog:
        # messages sent while the instance was asleep are processed on wake-up.
        drop_pending_updates=_bool("DROP_PENDING_UPDATES", True),
        split_large=_bool("SPLIT_LARGE_FILES", True),
        max_split_parts=max(2, _int("MAX_SPLIT_PARTS", 30)),
        max_download_mb=max(1, _int("MAX_DOWNLOAD_MB", 900)),
        user_recipes_dir=data_dir / "recipes",
    )
