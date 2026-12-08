"""HTTP 层：限速 + 重试退避 + 磁盘缓存 + 断点续抓状态。

设计要点
--------
- 全局限速：令牌桶，qps 由 config 控制，默认 1.2（Steam 对高频请求会直接掐连接）
- 缓存：URL 的 sha1 做键，默认永不过期（时效性数据靠 force 参数显式跳过缓存）
- 状态库：sqlite 记录 task_key -> status，用于断点续抓，中途断掉重跑不重抓
"""
from __future__ import annotations

import hashlib
import json
import logging
import random
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import requests

log = logging.getLogger("steamdata.http")


class RateLimiter:
    """简单令牌桶，线程安全。"""

    def __init__(self, qps: float):
        self.min_interval = 1.0 / qps if qps > 0 else 0.0
        self._next = 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        if self.min_interval <= 0:
            return
        with self._lock:
            now = time.monotonic()
            if now < self._next:
                sleep_for = self._next - now
            else:
                sleep_for = 0.0
            self._next = max(now, self._next) + self.min_interval
        if sleep_for > 0:
            time.sleep(sleep_for)


class StateStore:
    """断点续抓状态。task_key 例：`reviews:570:p0`。"""

    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = str(path)
        self._local = threading.local()

    @property
    def conn(self) -> sqlite3.Connection:
        if getattr(self._local, "conn", None) is None:
            c = sqlite3.connect(self.path, timeout=30)
            c.execute("PRAGMA journal_mode=WAL")
            c.execute(
                "CREATE TABLE IF NOT EXISTS tasks ("
                " task_key TEXT PRIMARY KEY,"
                " status TEXT NOT NULL,"
                " rows INTEGER DEFAULT 0,"
                " updated_at REAL NOT NULL,"
                " note TEXT)"
            )
            self._local.conn = c
        return self._local.conn

    def is_done(self, key: str) -> bool:
        row = self.conn.execute("SELECT status FROM tasks WHERE task_key=?", (key,)).fetchone()
        return bool(row and row[0] == "done")

    def mark(self, key: str, status: str, rows: int = 0, note: str = "") -> None:
        self.conn.execute(
            "INSERT INTO tasks(task_key,status,rows,updated_at,note) VALUES(?,?,?,?,?)"
            " ON CONFLICT(task_key) DO UPDATE SET status=excluded.status,"
            " rows=excluded.rows, updated_at=excluded.updated_at, note=excluded.note",
            (key, status, rows, time.time(), note),
        )
        self.conn.commit()

    def summary(self) -> dict[str, int]:
        rows = self.conn.execute("SELECT status, COUNT(*) FROM tasks GROUP BY status").fetchall()
        return {k: v for k, v in rows}


class HttpClient:
    def __init__(self, cfg: dict[str, Any]):
        h = cfg["http"]
        self.timeout = h.get("timeout", 25)
        self.max_retries = h.get("max_retries", 4)
        self.backoff_base = h.get("backoff_base", 1.5)
        self.limiter = RateLimiter(h.get("qps", 1.2))
        self.cache_dir = Path(cfg["cache_dir"])
        self.use_cache = True
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": h["user_agent"],
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                "Accept": "application/json, text/javascript, */*; q=0.01",
            }
        )
        if h.get("proxies"):
            self.session.proxies.update(h["proxies"])

    # ---------- cache ----------
    def _cache_path(self, url: str) -> Path:
        key = hashlib.sha1(url.encode("utf-8")).hexdigest()
        d = self.cache_dir / key[:2]
        d.mkdir(parents=True, exist_ok=True)
        return d / f"{key}.json"

    def get_json(
        self,
        url: str,
        *,
        force: bool = False,
        allow_html: bool = False,
        referer: str | None = None,
    ) -> Any:
        """返回解析后的 JSON；拿不到 JSON 返回 None（不抛异常，交给上层判断）。

        allow_html=False 时，如果响应是 HTML（Steam 在限流/被墙时会返回首页 HTML，
        状态码仍是 200），直接判为失败——这是本机实测踩到的坑。
        """
        cp = self._cache_path(url)
        if self.use_cache and not force and cp.exists():
            try:
                return json.loads(cp.read_text(encoding="utf-8"))
            except Exception:
                pass

        headers = {"Referer": referer} if referer else {}
        last_err: str | None = None
        for attempt in range(self.max_retries):
            self.limiter.wait()
            try:
                r = self.session.get(url, timeout=self.timeout, headers=headers)
                ctype = r.headers.get("Content-Type", "")
                if r.status_code >= 400:
                    last_err = f"HTTP {r.status_code}"
                elif "json" not in ctype and not allow_html:
                    last_err = f"non-json response ({ctype}, {len(r.content)}B)"
                else:
                    data = r.json() if "json" in ctype else {"_text": r.text}
                    cp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                    return data
            except Exception as e:  # noqa: BLE001
                last_err = f"{type(e).__name__}: {e}"
            sleep = self.backoff_base**attempt + random.uniform(0, 0.4)
            log.debug("retry %s/%s after %.1fs (%s) %s", attempt + 1, self.max_retries, sleep, last_err, url)
            if attempt + 1 < self.max_retries:
                time.sleep(sleep)
        log.warning("give up: %s (%s)", url, last_err)
        return None

    # ---------- health ----------
    def probe(self, url: str) -> tuple[bool, str]:
        """单次探测，不打缓存、不重试，用于 doctor。"""
        try:
            self.limiter.wait()
            r = self.session.get(url, timeout=self.timeout)
            ctype = r.headers.get("Content-Type", "")
            ok = r.status_code == 200 and "json" in ctype
            if ok:
                payload = r.json()
                ok = isinstance(payload, (dict, list)) and bool(payload)
                if isinstance(payload, dict):
                    if "success" in payload:
                        ok = ok and bool(payload["success"])
                    if "/api/appdetails?" in url:
                        ok = ok and any(isinstance(v, dict) and v.get("success") for v in payload.values())
            return ok, f"HTTP {r.status_code} {ctype} {len(r.content)}B"
        except Exception as e:  # noqa: BLE001
            return False, f"{type(e).__name__}: {e}"
