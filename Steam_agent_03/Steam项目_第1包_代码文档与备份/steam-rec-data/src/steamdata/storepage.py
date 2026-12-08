"""商店页 HTML 兜底解析：拿"评价等级 / 总数 / 百分比"。

为什么需要这个
--------------
`store/appreviews` 这个 JSON 接口在国内网络经常返回商店首页 HTML（不是超时，
是 HTTP 200 + text/html）。对没有海外服务器的用户来说，不能指望这个接口。

但**商店页本身是通的**，页面上就印着评价信息。所以按能拿到的粒度分三级：

    exact    ← appreviews JSON，精确的好评数/差评数，还能分近30天
    aggregate← 商店页 schema.org 微数据，拿得到 reviewCount + 百分比
    grade    ← 只有"好评如潮 / 特别好评"这类离散等级 + 评论总数
    total    ← 只有 appdetails 里的 recommendations.total

下游必须知道手里是几级数据，否则会把"等级"当"百分比"算权重。
"""
from __future__ import annotations

import logging
import re
from html import unescape
from html.parser import HTMLParser
from typing import Any

log = logging.getLogger("steamdata.storepage")

# Steam 的评价等级 → 好评率区间中位数（用于把离散等级转成可计算的数值）
GRADE_TO_RATIO = {
    "好评如潮": 0.96, "好评如潮 ": 0.96, "Overwhelmingly Positive": 0.96,
    "特别好评": 0.89, "Very Positive": 0.89,
    "好评": 0.82, "Positive": 0.82,
    "多半好评": 0.76, "Mostly Positive": 0.76,
    "褒贬不一": 0.58, "Mixed": 0.58,
    "多半差评": 0.34, "Mostly Negative": 0.34,
    "差评": 0.22, "Negative": 0.22,
    "特别差评": 0.12, "Very Negative": 0.12,
    "差评如潮": 0.08, "Overwhelmingly Negative": 0.08,
}

_RE_REVIEW_COUNT = re.compile(r'itemprop="reviewCount"\s+content="(\d+)"')
_RE_RATING_VALUE = re.compile(r'itemprop="ratingValue"\s+content="([\d.]+)"')
_RE_GRADE = re.compile(r'class="game_review_summary[^"]*"[^>]*>([^<]{2,40})<')
_RE_TOTAL_CN = re.compile(r'([\d,]+)\s*篇用户评测')
_RE_TOTAL_EN = re.compile(r'([\d,]+)\s+user reviews', re.I)


class _AggregateParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scope = ""
        self.depth = 0
        self.parts = []
        self.tooltip = ""

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("itemprop") == "aggregateRating" and not self.scope:
            self.scope = tag
            self.depth = 1
            self.tooltip = unescape(attrs.get("data-tooltip-html", ""))
        elif self.depth and tag == self.scope:
            self.depth += 1
        if self.depth:
            self.parts.append(self.get_starttag_text())

    def handle_endtag(self, tag):
        if self.depth:
            self.parts.append(f"</{tag}>")
            if tag == self.scope:
                self.depth -= 1

    def handle_data(self, data):
        if self.depth:
            self.parts.append(data)


def parse_store_page(html: str) -> dict[str, Any]:
    """从商店页 HTML 抽出评价信息，返回 {} 表示什么都没抽到。"""
    if not html:
        return {}

    parser = _AggregateParser()
    parser.feed(html)
    # Restrict to aggregateRating: the first review block is often recent-only.
    if not parser.parts:
        return {}
    html = "".join(parser.parts)
    out: dict[str, Any] = {"review_scope": "storepage_unspecified"}
    tooltip = parser.tooltip
    percentage = re.search(r"(\d+(?:\.\d+)?)\s*%", tooltip)
    if percentage and 0 <= float(percentage.group(1)) <= 100:
        out["ratio_pct"] = float(percentage.group(1))
    if "您语言" in tooltip or "in your language" in tooltip.lower():
        out["review_scope"] = "storepage_language"
    # ratingValue is Steam's discrete rating grade (e.g. 7/10), not approval %.

    m = _RE_REVIEW_COUNT.search(html)
    if m:
        out["review_count"] = int(m.group(1))
    else:
        for rx in (_RE_TOTAL_CN, _RE_TOTAL_EN):
            mm = rx.search(html)
            if mm:
                out["review_count"] = int(mm.group(1).replace(",", ""))
                break

    m = _RE_GRADE.search(html)
    if m:
        grade = m.group(1).strip()
        grade = re.sub(r"\s+", " ", grade)
        out["grade"] = grade
        if "ratio_pct" not in out:
            if grade in GRADE_TO_RATIO:
                out["ratio_from_grade"] = GRADE_TO_RATIO[grade]

    if "ratio_pct" in out and "review_count" in out:
        out["level"] = "aggregate"
    elif "ratio_from_grade" in out:
        out["level"] = "grade"
    elif "review_count" in out:
        out["level"] = "total"
    else:
        return {}
    return out


def estimate_positive(agg: dict[str, Any]) -> tuple[int, int] | None:
    """把各级数据统一成 (positive, negative) 估计值。

    注意：这是**估计**，不是精确值。exact 级不要走这里。
    """
    total = agg.get("review_count")
    if not total:
        return None
    ratio = agg.get("ratio_pct")
    r = ratio / 100 if ratio is not None else agg.get("ratio_from_grade")
    if r is None:
        return None
    pos = int(round(total * r))
    return pos, max(0, total - pos)
