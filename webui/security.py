"""Local deployment safety helpers."""
import re
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_FILENAME_RE = re.compile(r"^environment_[A-Za-z0-9_-]+\.json$")


def env_file_path(file_name: str) -> Path:
    """Resolve an environment filename while keeping it inside the project root."""
    if not isinstance(file_name, str) or not ENV_FILENAME_RE.fullmatch(file_name):
        raise ValueError("无效的环境文件名")

    path = (PROJECT_ROOT / file_name).resolve()
    if path.parent != PROJECT_ROOT:
        raise ValueError("无效的环境文件名")
    return path


def existing_env_file_path(file_name: str) -> Path:
    """Return an existing, validated environment file path."""
    if not file_name:
        raise ValueError("缺少文件名参数")

    path = env_file_path(file_name)
    if not path.is_file():
        raise FileNotFoundError("环境文件不存在")
    return path
