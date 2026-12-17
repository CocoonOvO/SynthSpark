from pathlib import Path

from ..config import get_settings


def get_upload_dir() -> Path:
    upload_dir = Path(get_settings().UPLOAD_DIR)
    upload_dir.mkdir(parents=True, exist_ok=True)
    return upload_dir
