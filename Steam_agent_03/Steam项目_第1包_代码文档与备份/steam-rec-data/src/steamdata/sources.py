"""四个数据源的抓取封装 + 可用性自检。

本机实测（2026-11，中国大陆网络）：
  ✅ store.steampowered.com/api/appdetails         商店详情
  ✅ store.steampowered.com/search/results?json=1  可深翻页，返回 appid + tagids
  ✅ store.steampowered.com/tagdata/populartags    标签字典（含 tagid）
  ❌ store.steampowered.com/appreviews             返回商店首页 HTML（不是 JSON）
  ❌ steamspy.com/api.php                          403
  ❌ api.steampowered.com                          TCP 超时（GetAppList / CCU 均不可用）
  ⚠️ 连续请求数十次后整体开始超时 → 必须限速 + 退避，别裸跑

因此每个源都要有 fallback，跑之前先 doctor 一遍。
"""
from __future__ import annotations

import logging
from typing import Any

from .http import HttpClient
from .storepage import estimate_positive as parse_store_page_estimate

log = logging.getLogger("steamdata.sources")

BASE_STORE = "https://store.steampowered.com"
BASE_API = "https://api.steampowered.com"
BASE_SPY = "https://steamspy.com"

# 标签 → tagid 的映射在运行时由 popular_tags() 填充，用于按标签翻页拉全量 appid
_TAG_IDS: dict[str, int] = {}


class Sources:
    def __init__(self, cfg: dict[str, Any], http: HttpClient):
        self.cfg = cfg
        self.http = http
        self.cc = cfg["locale"]["cc"]
        self.l = cfg["locale"]["l"]

    # ------------------------------------------------ 标签字典
    def popular_tags(self, force: bool = False) -> dict[str, int]:
        # Sampling uses canonical English tags independently of storefront locale.
        data = self.http.get_json(f"{BASE_STORE}/tagdata/populartags/english", force=force)
        if isinstance(data, list):
            for item in data:
                _TAG_IDS[item.get("name", "")] = item.get("tagid")
        return dict(_TAG_IDS)

    # ------------------------------------------------ 名单
    def list_apps_by_search(self, max_pages: int = 200, count: int = 100,
                            tagid: int | None = None) -> list[dict]:
        """按商店搜索结果翻页拿 appid。返回 [{appid, name, tagids}]。

        比 GetAppList 更好：顺带拿到 tagids，省掉一轮请求。
        """
        out: list[dict] = []
        total = None
        for page in range(max_pages):
            start = page * count
            url = f"{BASE_STORE}/search/results/?query&start={start}&count={count}&json=1&infinite=1"
            if tagid:
                url += f"&tags={tagid}"
            js = self.http.get_json(url)
            if not js or not js.get("success"):
                log.warning("search page %s failed, stop", start)
                break
            total = js.get("total_count", total)
            html = js.get("results_html", "") or ""
            import re
            for m in re.finditer(r'data-ds-appid="(\d+)"[^>]*?data-ds-tagids="\[([^\]]*)\]"', html):
                appid = int(m.group(1))
                tids = [int(x) for x in m.group(2).split(",") if x.strip().isdigit()]
                out.append({"appid": appid, "tagids": tids})
            for m in re.finditer(r'data-ds-appid="(\d+)"', html):
                appid = int(m.group(1))
                if not any(a["appid"] == appid for a in out[-count:]):
                    out.append({"appid": appid, "tagids": []})
            if total and start + count >= total:
                break
        log.info("list_apps_by_search: %s appids (total_count=%s)", len(out), total)
        return out

    def list_apps_official(self) -> list[dict]:
        """官方 GetAppList。api.steampowered.com 在本机不可用，留作备用/海外环境。"""
        js = self.http.get_json(f"{BASE_API}/ISteamApps/GetAppList/v2/")
        if not js:
            return []
        apps = js.get("applist", {}).get("apps", [])
        return [{"appid": a["appid"], "name": a.get("name", ""), "tagids": []} for a in apps]

    # ------------------------------------------------ 商店详情
    def appdetails(self, appid: int) -> dict | None:
        url = f"{BASE_STORE}/api/appdetails?appids={appid}&cc={self.cc}&l={self.l}"
        js = self.http.get_json(url)
        if not js:
            return None
        node = js.get(str(appid))
        if not node or not node.get("success"):
            return None
        return node.get("data")

    # ------------------------------------------------ 评论
    def reviews_summary(self, appid: int) -> dict | None:
        """只取汇总（num_per_page=0），一次请求拿到总好评/差评，最省流量。"""
        url = (f"{BASE_STORE}/appreviews/{appid}?json=1&num_per_page=0"
               f"&language=all&purchase_type=all&filter=all&day_range=9223372036854775807")
        js = self.http.get_json(url, referer=f"{BASE_STORE}/app/{appid}/")
        if not js or js.get("success") != 1:
            return None
        return js.get("query_summary", {})

    def reviews_recent_summary(self, appid: int) -> dict | None:
        """近 30 天口径，用来算口碑趋势。"""
        url = (f"{BASE_STORE}/appreviews/{appid}?json=1&num_per_page=0"
               f"&language=all&purchase_type=all&filter=recent&day_range=30")
        js = self.http.get_json(url, referer=f"{BASE_STORE}/app/{appid}/")
        if not js or js.get("success") != 1:
            return None
        return js.get("query_summary", {})

    def store_page(self, appid: int) -> str | None:
        """商店页 HTML。评论接口不通时靠它兜底（页面上印着评价等级和数量）。"""
        url = f"{BASE_STORE}/app/{appid}/?l={self.l}&cc={self.cc}"
        js = self.http.get_json(url, allow_html=True)
        if not js:
            return None
        return js.get("_text")

    def review_aggregates(self, appid: int, total_hint: int | None = None) -> dict:
        """按可用性降级拿评论聚合数据，并如实标注粒度。

        exact → aggregate → grade → total → none
        下游必须看 `level`，不能把 grade 当精确百分比。
        """
        # L1 精确：官方 JSON
        s = self.reviews_summary(appid)
        if s and (s.get("total_positive") is not None):
            recent = self.reviews_recent_summary(appid) or {}
            return {
                "level": "exact", "source": "appreviews", "estimated": False,
                "review_scope": "all_languages",
                "positive": int(s.get("total_positive") or 0),
                "negative": int(s.get("total_negative") or 0),
                "total": int(s.get("total_reviews") or 0) or
                         (int(s.get("total_positive") or 0) + int(s.get("total_negative") or 0)),
                "recent_positive": int(recent.get("total_positive") or 0) if recent else None,
                "recent_negative": int(recent.get("total_negative") or 0) if recent else None,
                "grade": None, "ratio_pct": None,
            }

        # L2/L3 商店页：可能是精确百分比，也可能只有等级
        html = self.store_page(appid)
        if html:
            from .storepage import parse_store_page
            agg = parse_store_page(html)
            if agg:
                est = parse_store_page_estimate(agg)
                return {
                    "level": agg.get("level", "grade"), "source": "storepage", "estimated": True,
                    "review_scope": agg.get("review_scope", "storepage_unspecified"),
                    "positive": est[0] if est else None,
                    "negative": est[1] if est else None,
                    "total": agg.get("review_count"),
                    "recent_positive": None, "recent_negative": None,
                    "grade": agg.get("grade"), "ratio_pct": agg.get("ratio_pct"),
                }

        # L4 只有总数
        if total_hint:
            return {
                "level": "total", "source": "appdetails", "estimated": True,
                "positive": None, "negative": None, "total": int(total_hint),
                "recent_positive": None, "recent_negative": None,
                "grade": None, "ratio_pct": None,
            }
        return {"level": "none", "source": "none", "estimated": True, "positive": None,
                "negative": None, "total": None, "recent_positive": None,
                "recent_negative": None, "grade": None, "ratio_pct": None}

    def reviews_page(self, appid: int, max_pages: int = 5, language: str = "all") -> list[dict]:
        """按 cursor 翻页抓正文。cursor 上限约几千条，深翻要按时间窗口切。"""
        from urllib.parse import quote
        out: list[dict] = []
        seen_ids = set()
        cursor = "*"
        for page in range(max_pages):
            url = (f"{BASE_STORE}/appreviews/{appid}?json=1&num_per_page=100"
                   f"&language={language}&purchase_type=all&filter=recent&cursor={quote(cursor, safe='')}")
            js = self.http.get_json(url, referer=f"{BASE_STORE}/app/{appid}/")
            if not js or js.get("success") != 1:
                break
            batch = js.get("reviews", []) or []
            for r in batch:
                r["_appid"] = appid
            for r in batch:
                key = r.get("recommendationid")
                if key not in seen_ids:
                    out.append(r)
                    seen_ids.add(key)
            next_cursor = js.get("cursor", "") or ""
            if not next_cursor or next_cursor == cursor or len(batch) == 0:
                break
            cursor = next_cursor
        return out

    # ------------------------------------------------ SteamSpy
    def steamspy(self, appid: int) -> dict | None:
        return self.http.get_json(f"{BASE_SPY}/api.php?request=appdetails&appid={appid}",
                                  referer="https://steamspy.com/")

    def steamspy_all_page(self, page: int = 0) -> dict | None:
        return self.http.get_json(f"{BASE_SPY}/api.php?request=all&page={page}",
                                  referer="https://steamspy.com/")

    # ------------------------------------------------ CCU
    def ccu(self, appid: int) -> int | None:
        js = self.http.get_json(
            f"{BASE_API}/ISteamUserStats/GetNumberOfCurrentPlayers/v1/?appid={appid}")
        if not js:
            return None
        return (js.get("response") or {}).get("player_count")

    # ------------------------------------------------ 自检
    def doctor(self) -> list[dict]:
        checks = [
            ("store.appdetails", f"{BASE_STORE}/api/appdetails?appids=570&cc={self.cc}&l={self.l}"),
            ("store.search_json", f"{BASE_STORE}/search/results/?query&start=0&count=5&json=1&infinite=1"),
            ("store.tags", f"{BASE_STORE}/tagdata/populartags/english"),
            ("store.appreviews", f"{BASE_STORE}/appreviews/570?json=1&num_per_page=0&language=all"),
            ("steamspy.appdetails", f"{BASE_SPY}/api.php?request=appdetails&appid=570"),
            ("api.applist", f"{BASE_API}/ISteamApps/GetAppList/v2/"),
            ("api.ccu", f"{BASE_API}/ISteamUserStats/GetNumberOfCurrentPlayers/v1/?appid=570"),
        ]
        rows = []
        for name, url in checks:
            ok, note = self.http.probe(url)
            rows.append({"source": name, "ok": ok, "note": note})
            log.info("doctor %-20s %s  %s", name, "OK  " if ok else "FAIL", note)
        return rows
