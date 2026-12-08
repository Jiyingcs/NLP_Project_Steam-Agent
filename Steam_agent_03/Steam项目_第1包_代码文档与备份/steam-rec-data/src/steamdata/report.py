"""数据质量报告：交付证据。下游排名结果异常时，第一件事就是看这个。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd

FILL_KEYS = ["games", "game_stats", "reviews", "review_snapshot"]


def field_fill_rate(series: pd.Series) -> float:
    """Blank text is missing; zero and False remain valid observations."""
    if series.empty:
        return 0.0
    return float((series.notna() & series.astype("string").str.strip().ne("").fillna(False)).mean())


def _read(d: Path, name: str) -> pd.DataFrame | None:
    pq = d / f"{name}.parquet"
    return pd.read_parquet(pq) if pq.exists() else None


def build_report(ctx: Any, d: Path) -> str:
    cfg = ctx.cfg
    lines: list[str] = []
    add = lines.append

    add(f"# 数据质量报告 · {cfg['dataset_version']}")
    add("")
    add(f"- 生成时间：{pd.Timestamp.utcnow().strftime('%Y-%m-%d %H:%M UTC')}")
    add(f"- 样本目标：{cfg['sample']['target_n']} 个游戏")
    add(f"- 语言/地区口径：cc={cfg['locale']['cc']}, l={cfg['locale']['l']}")
    add("")

    games = _read(d, "games")
    if games is not None and "name" in games and games["name"].str.startswith("Sample Game ").any():
        add("**演示数据：包含离线合成记录，不能用于真实偏好、采集成功率或推荐效果评估。**")
        add("")
    stats = _read(d, "game_stats")
    reviews = _read(d, "reviews")
    snaps = _read(d, "review_snapshot")
    tags = _read(d, "tag_stats")

    add("## 1. 规模概览")
    add("")
    add("| 表 | 行数 |")
    add("|---|---|")
    for name, df in [("games", games), ("game_stats", stats), ("reviews", reviews),
                     ("review_snapshot", snaps), ("tag_stats", tags)]:
        add(f"| {name} | {0 if df is None else len(df):,} |")
    add("")

    # ---------- 抽样配额 ----------
    qf = d / "sample_quota_check.csv"
    if qf.exists():
        q = pd.read_csv(qf)
        add("## 2. 抽样配额校验")
        add("")
        add("计划 = 设计配额；实际 = 真实抽到的数量。偏差过大说明候选池不够（通常是某个品类太稀）。")
        add("")
        add("| 层级 | 键 | 计划 | 实际 | 占比 | 偏差 |")
        add("|---|---|---|---|---|---|")
        for r in q.itertuples():
            add(f"| {r.level} | {r.key} | {r.planned} | {r.actual} | {r.share:.2%} | {r.delta:+d} |")
        add("")
        lt = q[(q["level"] == "health")]
        if not lt.empty:
            add(f"**长尾占比（评论数 < 200）：{lt.iloc[0]['share']:.1%}** —— 设计值 45%，这是刻意拉高的，"
                f"不是自然分布。")
            add("")
        add("> tag 层的 `实际` = 通过该标签层被选中的游戏数；`占比` = 样本中带该标签的覆盖率。"
            "一个游戏可带多个标签，所以占比之和不会等于 100%。")
        add("")

    # ---------- 剔除 ----------
    ef = d / "sample_excluded.json"
    if ef.exists():
        ex = json.loads(ef.read_text(encoding="utf-8"))
        add("## 3. 硬过滤剔除清单")
        add("")
        add("| 原因 | 数量 |")
        add("|---|---|")
        for r in ex:
            add(f"| {r['reason']} | {r['count']:,} |")
        add("")
        add("> `kept` 是过滤后保留数；其余为剔除数。")
        add("")

    # ---------- 字段填充率 ----------
    add("## 4. 字段填充率")
    add("")
    add("**低于 60% 的字段已标 (!)，下游取用该字段做权重前请先确认。**")
    add("")
    for name, df in [("games", games), ("game_stats", stats), ("reviews", reviews)]:
        if df is None or df.empty:
            continue
        add(f"### {name}")
        add("")
        add("| 字段 | 填充率 |")
        add("|---|---|")
        for c in df.columns:
            rate = field_fill_rate(df[c])
            flag = " (!)" if rate < 0.6 else ""
            add(f"| {c} | {rate:.1%}{flag} |")
        add("")

    # ---------- 源失败 ----------
    if stats is not None and "sources_failed" in stats.columns:
        add("## 5. 数据源失败统计")
        add("")
        fail = (stats["sources_failed"].fillna("").str.split("|").explode()
                .replace("", pd.NA).dropna().value_counts())
        if len(fail):
            add("| 源 | 失败次数 |")
            add("|---|---|")
            for k, v in fail.items():
                add(f"| {k} | {v} |")
        else:
            add("全部成功。")
        add("")

    # ---------- 评论数据粒度 ----------
    if stats is not None and "review_agg_level" in stats.columns:
        add("## 5.1 评论数据粒度（重要）")
        add("")
        add("同一个字段，不同游戏的获取精度可能不同。`exact` 才是精确值，"
            "`grade`/`total` 是估算或缺失，下游做权重时必须分开处理。")
        add("")
        add("| 粒度 | 含义 | 数量 | 占比 |")
        add("|---|---|---|---|")
        meaning = {
            "exact": "精确好评/差评数，有近30天口径",
            "aggregate": "商店页百分比 + 总数（估算）",
            "grade": "只有「特别好评」这类等级（估算）",
            "total": "只有评论总数，无好评率",
            "none": "完全没拿到",
        }
        vc = stats["review_agg_level"].fillna("none").value_counts()
        for lvl, cnt in vc.items():
            add(f"| {lvl} | {meaning.get(lvl, '')} | {cnt} | {cnt / len(stats):.1%} |")
        add("")
        if "review_ratio_estimated" in stats.columns:
            est = int(stats["review_ratio_estimated"].fillna(True).sum())
            add(f"**好评率为估算值的游戏：{est} / {len(stats)}（{est / len(stats):.1%}）**")
            add("")

    # ---------- 用户画像 ----------
    pm = _read(d, "profile_meta")
    prof = _read(d, "user_profile")
    if pm is not None and not pm.empty:
        r = pm.iloc[0]
        add("## 6. 用户画像")
        add("")
        add(f"- 拥有游戏：{r.get('n_owned')} 个，命中 catalog：{r.get('n_covered')} 个")
        add(f"- 覆盖率：{float(r.get('coverage') or 0):.1%}　置信度：{float(r.get('confidence') or 0):.2f}")
        add(f"- 总游玩时长：{float(r.get('total_hours') or 0):.1f} 小时")
        add(f"- 判定：{r.get('note')}")
        add("")
        if prof is not None and not prof.empty:
            add("Top 标签（已做相对时长 / 票数分摊 / IDF 三处校正）：")
            add("")
            add("| 标签 | 权重 | 近两周权重 | 涉及游戏数 |")
            add("|---|---|---|---|")
            for row in prof.head(12).itertuples():
                add(f"| {row.tag} | {row.weight:.4f} | {row.weight_recent:.4f} | {row.n_games} |")
            add("")
        add("> 覆盖率低于 30% 或置信度低于 0.3 时，不要把这个画像当强信号用。")
        add("")

    # ---------- 已知偏差 ----------
    add("## 7. 已知偏差声明（重要）")
    add("")
    add("1. **长尾被人为放大**：样本中评论数 < 200 的占约 45%，全站自然比例远低于此。"
        "本样本适合验证召回与排序逻辑，**不能用来推断全站热度分布**。")
    add("2. **评论是抽样不是全量**：热门游戏每款最多取 "
        f"{cfg['crawl']['reviews_max_pages_deep'] * 100} 条（filter=recent），"
        "好评率请以 `game_stats` 的汇总字段为准，不要用 `reviews` 表重算。")
    add("3. **SteamSpy 的 owners 是区间估算**，误差可达数倍，只适合做分档，不要当精确销量。")
    add("4. **中文区不等于全球**：`reviews.language` 已保留语言字段，"
        "分别统计；全球好评率不代表中国大陆玩家体验。")
    add("5. **早退 / 免费 / 成人内容**已按配置过滤（见剔除清单），"
        "但少量漏网可能通过标签缺失进入样本。")
    add("6. **抓取时刻固定**：评论数会持续变化，`fetched_at` 已记录；"
        "趋势必须靠 `review_snapshot` 多日累积，单日快照无法算趋势。")
    add("7. **评论数据粒度不统一**：`review_agg_level` 不是 `exact` 的游戏，好评率是估算值"
        "（由评价等级或商店页百分比换算），误差可能达到数个百分点，不能和 exact 级混算。")
    add("8. **用户画像只覆盖 catalog 内的游戏**：`coverage` 字段给出命中率，"
        "低于 30% 时画像代表性不足，不代表用户的真实偏好分布。")
    add("")
    return "\n".join(lines)
