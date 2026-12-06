"""用户游戏库读取：三级降级，让"没有海外服务器"的用户也能用。

    L1  Steam Web API    需要 API key + 资料公开 + api.steampowered.com 可达
    L2  本地 Steam 客户端 读 localconfig.vdf，**完全离线**，不需要任何网络
    L3  手动勾选标签      一次性问卷，兜底

L2 是最重要的一级：面向所有使用者的应用，通常就跑在用户的 Windows 机器上，
而 Steam 客户端会把每个游戏的游玩时长明文存在本地。这条路对国内用户零门槛。

隐私：L2 只读本机文件、不联网。任何读取前都应让用户明确同意。
"""
from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any

import pandas as pd

log = logging.getLogger("steamdata.library")

# ------------------------------------------------------------------ VDF 解析
_TOKEN_RE = re.compile(r'"((?:[^"\\]|\\.)*)"|([{}])|//[^\n]*', re.S)


def parse_vdf(text: str) -> dict:
    """极简 Valve KeyValues 解析器。够读 localconfig.vdf，不追求覆盖全部语法。"""
    tokens: list[tuple[str, str]] = []
    for m in _TOKEN_RE.finditer(text):
        if m.group(1) is not None:
            tokens.append(("str", m.group(1)))
        elif m.group(2) is not None:
            tokens.append(("brace", m.group(2)))

    pos = 0

    def parse_block() -> dict:
        nonlocal pos
        out: dict[str, Any] = {}
        while pos < len(tokens):
            kind, val = tokens[pos]
            if kind == "brace" and val == "}":
                pos += 1
                return out
            if kind == "brace" and val == "{":
                pos += 1
                continue
            if kind != "str":
                pos += 1
                continue
            key = val
            pos += 1
            if pos >= len(tokens):
                break
            nkind, nval = tokens[pos]
            if nkind == "brace" and nval == "{":
                pos += 1
                out[key] = parse_block()
            elif nkind == "str":
                out[key] = nval
                pos += 1
            else:
                pos += 1
        return out

    return parse_block()


# ------------------------------------------------------------------ 路径发现
def find_steam_root() -> Path | None:
    """在 Windows 上找 Steam 安装目录。"""
    candidates: list[Path] = []
    try:
        import winreg  # type: ignore

        for hive, key in [
            (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam"),
        ]:
            try:
                with winreg.OpenKey(hive, key) as k:
                    for name in ("SteamPath", "InstallPath"):
                        try:
                            v, _ = winreg.QueryValueEx(k, name)
                            candidates.append(Path(str(v)))
                        except OSError:
                            pass
            except OSError:
                pass
    except ImportError:
        pass

    for p in (
        Path(os.environ.get("PROGRAMFILES(X86)", "C:/Program Files (x86)")) / "Steam",
        Path(os.environ.get("PROGRAMFILES", "C:/Program Files")) / "Steam",
        Path("C:/Steam"),
    ):
        candidates.append(p)

    for c in candidates:
        if (c / "userdata").is_dir():
            return c
    return None


def find_localconfigs(root: Path) -> list[Path]:
    """返回所有 {steam32id}/config/localconfig.vdf。"""
    out = []
    ud = root / "userdata"
    if not ud.is_dir():
        return out
    for d in ud.iterdir():
        if not d.is_dir() or not d.name.isdigit():
            continue
        for name in ("localconfig.vdf", "config/localconfig.vdf"):
            p = d / name
            if p.is_file():
                out.append(p)
                break
    return out


# ------------------------------------------------------------------ L2 本地读取
def read_local_library(vdf_path: str | Path) -> pd.DataFrame:
    """从 localconfig.vdf 读出 [{appid, playtime_forever(分钟), playtime_2wks, last_played}]。"""
    text = Path(vdf_path).read_text(encoding="utf-8", errors="replace")
    data = parse_vdf(text)

    apps: dict = {}
    try:
        apps = (data.get("UserLocalConfigStore", {})
                .get("Software", {})
                .get("Valve", {})
                .get("Steam", {})
                .get("apps", {})) or {}
    except AttributeError:
        log.warning("localconfig 结构异常：%s", vdf_path)
        return pd.DataFrame(columns=["appid", "playtime_forever", "playtime_2wks", "last_played"])

    rows = []
    for appid, node in apps.items():
        if not str(appid).isdigit() or not isinstance(node, dict):
            continue
        def _i(k: str) -> int | None:
            v = node.get(k)
            try:
                return int(v)
            except (TypeError, ValueError):
                return None
        pt = _i("Playtime")
        if pt is None:
            continue
        rows.append({
            "appid": int(appid),
            "playtime_forever": pt,
            "playtime_2wks": _i("Playtime2wks") or 0,
            "last_played": _i("LastPlayed"),
        })
    df = pd.DataFrame(rows)
    log.info("localconfig: %s 个已拥有游戏（%s）", len(df), Path(vdf_path).parent.parent.name)
    return df


def read_all_local(root: Path | None = None) -> pd.DataFrame:
    root = root or find_steam_root()
    if not root:
        log.warning("没找到 Steam 安装目录")
        return pd.DataFrame(columns=["appid", "playtime_forever", "playtime_2wks", "last_played"])
    frames = [read_local_library(p) for p in find_localconfigs(root)]
    frames = [f for f in frames if not f.empty]
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(
        columns=["appid", "playtime_forever", "playtime_2wks", "last_played"])


# ------------------------------------------------------------------ L1 Web API
def read_web_library(api_key: str, steamid: str, timeout: int = 20) -> pd.DataFrame:
    """官方 GetOwnedGames。需要 key + 资料「游戏详情」设为公开。"""
    import requests

    url = ("https://api.steampowered.com/IPlayerService/GetOwnedGames/v1/"
           f"?key={api_key}&steamid={steamid}&include_appinfo=0"
           "&include_played_free_games=1&format=json")
    try:
        js = requests.get(url, timeout=timeout).json()
    except Exception as e:  # noqa: BLE001
        log.warning("GetOwnedGames 失败：%s", e)
        return pd.DataFrame(columns=["appid", "playtime_forever", "playtime_2wks", "last_played"])
    games = (js.get("response") or {}).get("games") or []
    rows = [{
        "appid": g.get("appid"),
        "playtime_forever": g.get("playtime_forever", 0),
        "playtime_2wks": g.get("playtime_2weeks", 0),
        "last_played": None,
    } for g in games]
    return pd.DataFrame(rows)


def read_recent_web(api_key: str, steamid: str, timeout: int = 20) -> pd.DataFrame:
    """近两周游玩记录，用于"当下兴趣"。"""
    import requests

    url = ("https://api.steampowered.com/IPlayerService/GetRecentlyPlayedGames/v1/"
           f"?key={api_key}&steamid={steamid}&format=json")
    try:
        js = requests.get(url, timeout=timeout).json()
    except Exception as e:  # noqa: BLE001
        log.warning("GetRecentlyPlayedGames 失败：%s", e)
        return pd.DataFrame(columns=["appid", "playtime_2wks"])
    games = (js.get("response") or {}).get("games") or []
    return pd.DataFrame([{"appid": g.get("appid"), "playtime_2wks": g.get("playtime_2weeks", 0)}
                         for g in games])
