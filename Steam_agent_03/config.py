"""Configuration with environment-over-.env precedence, without extra dependencies."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
from urllib.parse import urlparse


ROOT_DIR = Path(__file__).resolve().parent


@dataclass(frozen=True)
class Settings:
    mode: str = "demo"
    api_key: str = field(default="", repr=False)
    model: str = "deepseek-flash"
    base_url: str = "https://api.deepseek.com"
    timeout: float = 30.0
    db_path: Path = ROOT_DIR / "data" / "steam_agent.sqlite3"
    data_path: Path = ROOT_DIR / "data" / "demo_games.json"
    catalogue_source: str = "packages"


def load_settings(env_path: str | Path | None = None) -> Settings:
    path = Path(env_path) if env_path is not None else ROOT_DIR / ".env"
    values: dict[str, str] = {}
    if path.is_file():
        for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
                value = value[1:-1]
            values[key.strip()] = value

    def read(name: str, default: str) -> str:
        return os.environ.get(name, values.get(name, default))

    mode = read("STEAM_AGENT_MODE", "demo").lower()
    if mode not in {"demo", "deepseek"}:
        raise ValueError("STEAM_AGENT_MODE应为demo或deepseek。")
    base_url = read("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
    parsed = urlparse(base_url)
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("DEEPSEEK_BASE_URL必须是有效的HTTPS服务地址。")
    timeout = float(read("DEEPSEEK_TIMEOUT_SECONDS", "30"))
    if not 1 <= timeout <= 120:
        raise ValueError("API超时时间应在1到120秒之间。")

    def resolve_path(name: str, default: str) -> Path:
        candidate = Path(read(name, default)).expanduser()
        return candidate if candidate.is_absolute() else ROOT_DIR / candidate

    data_path = resolve_path("STEAM_AGENT_DATA_PATH", "data/demo_games.json")
    catalogue_source = read("STEAM_AGENT_CATALOGUE_SOURCE", "").strip().lower()
    if not catalogue_source:
        # A custom JSON catalogue predates the source switch. The old sample
        # path in existing .env files must not opt those users out of packages.
        catalogue_source = "packages" if data_path.resolve() == Settings.data_path.resolve() else "demo"
        if env_path is None and catalogue_source == "packages" and (ROOT_DIR / "data/steam_dataset500.sqlite3").is_file():
            catalogue_source = "combined"
    if catalogue_source not in {"combined", "packages", "demo"}:
        raise ValueError("STEAM_AGENT_CATALOGUE_SOURCE 应为 combined、packages 或 demo。")

    return Settings(
        mode=mode, api_key=read("DEEPSEEK_API_KEY", ""),
        model=read("DEEPSEEK_MODEL", "deepseek-flash"), base_url=base_url,
        timeout=timeout,
        db_path=resolve_path("STEAM_AGENT_DB_PATH", "data/steam_agent.sqlite3"),
        data_path=data_path, catalogue_source=catalogue_source,
    )
