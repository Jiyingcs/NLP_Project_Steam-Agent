"""编排层 CLI。

用法
----
  python -m steamdata.pipeline doctor                  # 探测各数据源是否可用
  python -m steamdata.pipeline pool   --pages 30       # 建候选池（商店搜索翻页）
  python -m steamdata.pipeline enrich --limit 3000     # 补详情，拿到评论数/标签/类型
  python -m steamdata.pipeline sample                  # 分层抽样 → data/v0.1/sample_list.csv
  python -m steamdata.pipeline crawl                   # 抓正式数据（可断点续抓）
  python -m steamdata.pipeline export                  # 产出 CSV + Parquet
  python -m steamdata.pipeline report                  # 数据质量报告
  python -m steamdata.pipeline demo                    # 用合成数据跑通全流程（不联网）
"""
from __future__ import annotations

import argparse
import json
import logging
import random
import sys
from pathlib import Path

import pandas as pd

from . import export as export_mod
from .build import build_game, build_review, build_snapshot, build_stats
from .clean import bayes_ratio, iso_now
from .config import load_config
from .http import HttpClient, StateStore
from .report import build_report
from .sample import hard_filter, stratified_sample, validate_sample
from .sources import Sources

log = logging.getLogger("steamdata")


def setup_logging(verbose: bool = False) -> None:
    # Windows 控制台默认 GBK，报告里有非 GBK 字符会直接抛异常
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
        datefmt="%H:%M:%S",
    )


# ------------------------------------------------------------------ 上下文
class Ctx:
    def __init__(self, cfg_path: str | None = None, proxy: str | None = None):
        self.cfg = load_config(cfg_path)
        if proxy:
            self.cfg["http"]["proxies"] = {"http": proxy, "https": proxy}
            log.info("使用代理：%s", proxy)
        self.cache = Path(self.cfg["cache_dir"])
        self.raw = self.cache / "raw"
        self.raw.mkdir(parents=True, exist_ok=True)
        self.state = StateStore(self.cfg["state_db"])
        self.http = HttpClient(self.cfg)
        self.src = Sources(self.cfg, self.http)


# ------------------------------------------------------------------ pool
def cmd_pool(ctx: Ctx, pages: int, tagid: int | None) -> None:
    rows = ctx.src.list_apps_by_search(max_pages=pages, tagid=tagid)
    if not rows:
        raise SystemExit("候选池为空：请运行 doctor 检查商店搜索接口；未覆盖已有候选池。")
    df = pd.DataFrame(rows).drop_duplicates("appid")
    out = ctx.cache / "pool.parquet"
    df.to_parquet(out, index=False)
    log.info("pool: %s appids -> %s", len(df), out)


# ------------------------------------------------------------------ enrich
def cmd_enrich(ctx: Ctx, limit: int | None) -> None:
    pool_pq = ctx.cache / "pool.parquet"
    if not pool_pq.exists():
        raise SystemExit("先跑 pool")
    pool = pd.read_parquet(pool_pq)
    done_pq = ctx.cache / "candidates.parquet"
    done = pd.read_parquet(done_pq) if done_pq.exists() else pd.DataFrame(columns=["appid"])
    successful = done
    if "unavailable" in done:
        successful = done[~done["unavailable"].fillna(True).astype(bool)]
    todo = pool[~pool["appid"].isin(successful["appid"])]
    if limit:
        todo = todo.head(limit)
    log.info("enrich: %s to go (%s already done)", len(todo), len(done))

    rows: list[dict] = []
    tag_map = {v: k for k, v in ctx.src.popular_tags().items()}
    for i, candidate in enumerate(todo.itertuples(), 1):
        appid = int(candidate.appid)
        d = ctx.src.appdetails(appid)
        if not d:
            rows.append({"appid": appid, "unavailable": True})
            continue
        d = dict(d)
        if not d.get("tags"):
            d["tags"] = {tag_map[int(t)]: 1 for t in getattr(candidate, "tagids", [])
                         if int(t) in tag_map}
        g = build_game(appid, d)
        rows.append({
            "appid": appid,
            "name": g["name"],
            "type": g["type"],
            "review_count": (d.get("recommendations") or {}).get("total") or 0,
            "tag_count": g["tag_count"],
            "tag_names": g["tag_names"],
            "tags": g["tags"],
            "is_adult": g["is_adult"],
            "is_vr": g["is_vr"],
            "has_schinese": g["has_schinese"],
            "price_cny": g["price_cny"],
            "genres": g["genres"],
            "unavailable": False,
        })
        if i % 20 == 0:
            pd.concat([done, pd.DataFrame(rows)], ignore_index=True).to_parquet(done_pq, index=False)
            log.info("  %s/%s", i, len(todo))
    allc = pd.concat([done, pd.DataFrame(rows)], ignore_index=True).drop_duplicates("appid", keep="last")
    allc.to_parquet(done_pq, index=False)
    log.info("candidates: %s -> %s", len(allc), done_pq)


# ------------------------------------------------------------------ sample
def cmd_sample(ctx: Ctx) -> None:
    cand_pq = ctx.cache / "candidates.parquet"
    if not cand_pq.exists():
        raise SystemExit("先跑 enrich")
    cand = pd.read_parquet(cand_pq)
    kept, reasons = hard_filter(cand, ctx.cfg)
    if kept.empty:
        raise SystemExit("过滤后没有可用候选游戏，请检查详情接口和候选池。")
    sample = stratified_sample(kept, ctx.cfg)
    val = validate_sample(sample, ctx.cfg)

    d = Path(ctx.cfg["out_dir"]) / ctx.cfg["dataset_version"]
    d.mkdir(parents=True, exist_ok=True)
    sample.to_csv(d / "sample_list.csv", index=False, encoding="utf-8-sig")
    sample.to_parquet(d / "sample_list.parquet", index=False)
    val.to_csv(d / "sample_quota_check.csv", index=False, encoding="utf-8-sig")
    with open(d / "sample_excluded.json", "w", encoding="utf-8") as f:
        json.dump(reasons, f, ensure_ascii=False, indent=2)
    log.info("sample: %s games, long-tail share %.1f%%",
             len(sample),
             100 * sample["review_bucket"].isin(["1-9", "10-49", "50-199"]).mean())


# ------------------------------------------------------------------ crawl
def cmd_crawl(ctx: Ctx, limit: int | None) -> None:
    d = Path(ctx.cfg["out_dir"]) / ctx.cfg["dataset_version"]
    sl = d / "sample_list.parquet"
    if not sl.exists():
        raise SystemExit("先跑 sample")
    sample = pd.read_parquet(sl)
    if limit:
        sample = sample.head(limit)
    deep_th = ctx.cfg["crawl"]["deep_review_threshold"]

    for i, row in enumerate(sample.itertuples(), 1):
        appid = int(row.appid)
        fp = ctx.raw / f"{appid}.json"
        if fp.exists() and ctx.state.is_done(f"crawl:{appid}"):
            continue
        rec: dict = {"appid": appid, "fetched_at": iso_now()}
        d0 = ctx.src.appdetails(appid)
        if not d0:
            ctx.state.mark(f"crawl:{appid}", "failed", note="appdetails unavailable; retry on next run")
            continue
        d0 = dict(d0)
        if not d0.get("tags"):
            d0["tags"] = {t: 1 for t in str(getattr(row, "tag_names", "")).split("|") if t}
        game = build_game(appid, d0) if d0 else None
        rec["game"] = game
        total_reviews = int(((d0 or {}).get("recommendations") or {}).get("total") or 0)

        # 按可用性降级拿评论聚合：exact → aggregate → grade → total
        agg = ctx.src.review_aggregates(appid, total_hint=total_reviews or None)
        rec["agg"] = agg
        spy = ctx.src.steamspy(appid) if ctx.cfg["crawl"]["steamspy_enabled"] else None
        ccu = ctx.src.ccu(appid) if ctx.cfg["crawl"]["ccu_enabled"] else None
        rec["stats"] = build_stats(appid, agg, spy, ccu, game)
        rec["snapshot"] = build_snapshot(appid, agg)

        n_rev = rec["stats"]["review_total"] or 0
        pages = ctx.cfg["crawl"]["reviews_max_pages_deep"] if n_rev >= deep_th \
            else ctx.cfg["crawl"]["reviews_max_pages_shallow"]
        if n_rev and agg["level"] == "exact":
            rec["reviews"] = [build_review(r) for r in ctx.src.reviews_page(appid, max_pages=pages)]
        else:
            rec["reviews"] = []   # 正文只走 JSON 接口，不可用时不硬凑
        # 小样本游戏全抓；大游戏抽样，如实记录
        rec["review_coverage"] = round(len(rec["reviews"]) / n_rev, 4) if n_rev else 0.0

        temporary = fp.with_suffix(".tmp")
        temporary.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        temporary.replace(fp)
        ctx.state.mark(f"crawl:{appid}", "done", len(rec["reviews"]))
        if i % 10 == 0:
            log.info("crawl %s/%s  (last appid=%s, reviews=%s)", i, len(sample), appid, len(rec["reviews"]))


# ------------------------------------------------------------------ library
def cmd_library(ctx: Ctx, steamid: str | None, api_key: str | None, vdf: str | None) -> None:
    """读取用户游戏库。默认走本地（不需要联网），有 key 时才走 Web API。"""
    from .library import read_all_local, read_local_library, read_web_library

    src = ""
    if vdf:
        df = read_local_library(vdf)
        src = "local_vdf"
    elif api_key and steamid:
        df = read_web_library(api_key, steamid)
        src = "web_api"
    else:
        df = read_all_local()
        src = "local_vdf"
    if df.empty:
        raise SystemExit(
            "没读到游戏库。排查：① Steam 是否装在本机 ② 该账号是否登录过 Steam 客户端\n"
            "       ③ 有 Web API key 时可改用 --api-key 和 --steamid"
        )
    df = df.copy()
    df["steamid"] = steamid or "local"
    df["source"] = src
    out = ctx.cache / "library.parquet"
    df.to_parquet(out, index=False)
    log.info("library: %s 个游戏（%s, 总时长 %.1f 小时）-> %s",
             len(df), src, df["playtime_forever"].sum() / 60, out)


# ------------------------------------------------------------------ profile
def cmd_profile(ctx: Ctx) -> None:
    """从游戏库 + catalog 构建标签画像，输出 user_profile / profile_meta。"""
    from .profile import build_profile, idf_from_tag_stats

    lib_pq = ctx.cache / "library.parquet"
    if not lib_pq.exists():
        raise SystemExit("先跑 library")
    d = Path(ctx.cfg["out_dir"]) / ctx.cfg["dataset_version"]
    games_pq, stats_pq = d / "games.parquet", d / "game_stats.parquet"
    if not games_pq.exists():
        raise SystemExit("先跑 export（画像要对着已抓的 catalog 算）")

    lib = pd.read_parquet(lib_pq)
    games = pd.read_parquet(games_pq)
    stats = pd.read_parquet(stats_pq)
    tags_pq = d / "tag_stats.parquet"
    idf = idf_from_tag_stats(pd.read_parquet(tags_pq)) if tags_pq.exists() else {}

    have = set(games["appid"].astype(int))
    lib["in_catalog"] = lib["appid"].astype(int).isin(have)

    prof, meta = build_profile(lib, games, stats, idf)
    steamid = str(lib["steamid"].iloc[0]) if not lib.empty else "local"
    prof.insert(0, "steamid", steamid)
    prof["coverage"] = meta["coverage"]
    prof["confidence"] = meta["confidence"]
    meta_row = {"steamid": steamid, **{k: meta[k] for k in
                ("n_owned", "n_covered", "coverage", "confidence", "total_hours", "note")},
                "top_tags": "|".join(meta.get("top_tags") or [])}

    export_mod.write_table(lib.drop(columns=["in_catalog"]).assign(in_catalog=lib["in_catalog"]),
                           "user_library", ctx.cfg["out_dir"], ctx.cfg["dataset_version"])
    export_mod.write_table(prof, "user_profile", ctx.cfg["out_dir"], ctx.cfg["dataset_version"])
    export_mod.write_table(pd.DataFrame([meta_row]), "profile_meta",
                           ctx.cfg["out_dir"], ctx.cfg["dataset_version"])
    log.info("profile 覆盖率 %.1f%%  置信度 %.2f  top: %s",
             meta["coverage"] * 100, meta["confidence"], ", ".join(meta.get("top_tags") or []))
    if meta["confidence"] < 0.3:
        log.warning("置信度偏低：%s", meta["note"])


# ------------------------------------------------------------------ export
def cmd_export(ctx: Ctx) -> None:
    files = sorted(ctx.raw.glob("*.json"))
    sample_path = Path(ctx.cfg["out_dir"]) / ctx.cfg["dataset_version"] / "sample_list.parquet"
    if sample_path.exists():
        selected = set(pd.read_parquet(sample_path)["appid"].astype(int))
        files = [p for p in files if int(p.stem) in selected]
    if not files:
        raise SystemExit("raw 目录为空，先跑 crawl")
    games, stats, reviews, snaps = [], [], [], []
    for fp in files:
        rec = json.loads(fp.read_text(encoding="utf-8"))
        if rec.get("game"):
            games.append(rec["game"])
        if rec.get("stats"):
            stats.append(rec["stats"])
        if rec.get("snapshot"):
            snaps.append(rec["snapshot"])
        for r in rec.get("reviews") or []:
            r["appid"] = rec["appid"]
            reviews.append(r)

    games_df = pd.DataFrame(games)
    stats_df = pd.DataFrame(stats)
    reviews_df = pd.DataFrame(reviews)
    snaps_df = pd.DataFrame(snaps)

    # 分层贝叶斯：先验取「同标签」均值，冷门品类不被全站均值压死
    if not games_df.empty and not stats_df.empty:
        stats_df = backfill_bayes(stats_df, games_df)
    tag_stats, cooc = build_tag_views(games_df)

    data = {
        "games": games_df, "game_stats": stats_df, "reviews": reviews_df,
        "review_snapshot": snaps_df, "tag_cooccur": cooc,
        "tag_stats": tag_stats, "tag_alias": pd.DataFrame(
            columns=["alias", "canonical", "lang"]),
    }
    # 用户侧表只在读过游戏库时才输出，避免给下游一堆空表
    lib_pq = ctx.cache / "library.parquet"
    if lib_pq.exists():
        lib = pd.read_parquet(lib_pq)
        have = set(games_df["appid"].astype(int)) if not games_df.empty else set()
        lib["in_catalog"] = lib["appid"].astype(int).isin(have)
        data["user_library"] = lib
    written = export_mod.write_all(data, ctx.cfg)
    for w in written:
        log.info("  %-16s %6s rows  %s", w["table"], w["rows"], Path(w["parquet"]).name)


def backfill_bayes(stats_df: pd.DataFrame, games_df: pd.DataFrame, prior_weight: float = 50.0) -> pd.DataFrame:
    """bayes_ratio 的计算：先验均值 = 该游戏 top1 标签下的平均好评率。"""
    g = games_df[["appid", "tag_top1"]].dropna()
    m = stats_df.merge(g, on="appid", how="left")
    ratios = m["review_ratio"].astype(float)
    # Do not mix exact review counts with estimates when estimating priors.
    grouping = ["review_agg_level", "review_scope"]
    prior = m.groupby(grouping + ["tag_top1"])["review_ratio"].transform("mean")
    fallback = m.groupby(grouping)["review_ratio"].transform("mean")
    prior = prior.fillna(fallback).fillna(0.8)
    m["bayes_ratio"] = [
        bayes_ratio(p_, t_, float(pr), prior_weight)
        if (p_ is not None and t_) else float("nan")
        for p_, t_, pr in zip([_int_or_none(x) for x in m["review_positive"]],
                              [_int_or_none(x) for x in m["review_total"]],
                              prior)
    ]
    return m.drop(columns=["tag_top1"])


def _int_or_none(v) -> int | None:
    try:
        if v is None:
            return None
        f = float(v)
        return None if f != f else int(f)
    except (TypeError, ValueError):
        return None


def build_tag_views(games_df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """标签频次/IDF + 共现矩阵（供下游做品类邻近与探索）。"""
    import itertools
    import math

    if games_df.empty:
        return pd.DataFrame(columns=["tag", "n_games", "idf", "n_games_in_sample"]), pd.DataFrame(
            columns=["tag_a", "tag_b", "cooc", "n_a", "n_b", "pmi", "jaccard"])
    tag_lists = []
    for s in games_df["tag_names"].fillna(""):
        tag_lists.append([x for x in str(s).split("|") if x])
    N = len(tag_lists)
    counts: dict[str, int] = {}
    pair: dict[tuple[str, str], int] = {}
    for tags in tag_lists:
        for t in set(tags):
            counts[t] = counts.get(t, 0) + 1
        for a, b in itertools.combinations(sorted(set(tags)), 2):
            pair[(a, b)] = pair.get((a, b), 0) + 1
    ts = pd.DataFrame(
        [{"tag": t, "n_games": n, "idf": round(math.log(N / n), 4) if n else None,
          "n_games_in_sample": n} for t, n in sorted(counts.items(), key=lambda x: -x[1])])
    co = pd.DataFrame(
        [{"tag_a": a, "tag_b": b, "cooc": c, "n_a": counts.get(a, 0), "n_b": counts.get(b, 0),
          "pmi": round(math.log((c * N) / (counts[a] * counts[b])), 4) if counts.get(a) and counts.get(b) else None,
          "jaccard": round(c / (counts[a] + counts[b] - c), 4)}
         for (a, b), c in pair.items()])
    return ts, co


# ------------------------------------------------------------------ report
def cmd_report(ctx: Ctx) -> None:
    d = Path(ctx.cfg["out_dir"]) / ctx.cfg["dataset_version"]
    text = build_report(ctx, d)
    fp = d / "数据质量报告.md"
    fp.write_text(text, encoding="utf-8")
    log.info("report -> %s", fp)
    print(text)


# ------------------------------------------------------------------ demo
def cmd_demo(ctx: Ctx, n: int) -> None:
    """合成一批数据，验证 schema / 导出 / 报告链路，不联网。"""
    import copy

    from .demo import make_record, synth

    # 按 --n 等比缩放配额，让 demo 也能跑 800 以外的规模
    if n < 1:
        raise SystemExit("--n 必须大于 0")
    cfg = copy.deepcopy(ctx.cfg)
    # Demo never shares production output or raw records, even on repeated runs.
    cfg["dataset_version"] = f"demo-{n}"
    cfg["cache_dir"] = str(Path(cfg["cache_dir"]) / f"demo-{n}")
    cfg["state_db"] = str(Path(cfg["cache_dir"]) / "state.sqlite")
    ctx.cache = Path(cfg["cache_dir"])
    ctx.raw = ctx.cache / "raw"
    ctx.raw.mkdir(parents=True, exist_ok=True)
    ctx.state = StateStore(cfg["state_db"])
    scale = n / max(1, cfg["sample"]["target_n"])
    cfg["sample"]["target_n"] = n
    for b in cfg["sample"]["review_buckets"]:
        b["quota"] = max(1, int(round(b["quota"] * scale)))
    cfg["sample"]["per_tag_quota"] = max(1, int(round(cfg["sample"]["per_tag_quota"] * scale)))
    ctx.cfg = cfg

    rng = random.Random(ctx.cfg["seed"])
    cand, details = synth(ctx.cfg, rng, n_pool=n * 4, n_sample=n)
    kept, reasons = hard_filter(cand, ctx.cfg)
    sample = stratified_sample(kept, ctx.cfg)
    val = validate_sample(sample, ctx.cfg)
    d = Path(ctx.cfg["out_dir"]) / ctx.cfg["dataset_version"]
    d.mkdir(parents=True, exist_ok=True)
    sample.to_csv(d / "sample_list.csv", index=False, encoding="utf-8-sig")
    sample.to_parquet(d / "sample_list.parquet", index=False)
    val.to_csv(d / "sample_quota_check.csv", index=False, encoding="utf-8-sig")
    with open(d / "sample_excluded.json", "w", encoding="utf-8") as f:
        json.dump(reasons, f, ensure_ascii=False, indent=2)

    # 只为抽中的游戏生成原始记录，保证 sample_list 与各表行数一致
    for appid in sample["appid"].astype(int):
        if appid in details:
            rec = make_record(details, appid, ctx.cfg["seed"])
            (ctx.raw / f"{appid}.json").write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    cmd_export(ctx)

    # 顺便合成一份用户游戏库并算画像，让 demo 覆盖用户侧链路
    lib_rows = []
    for appid in sample["appid"].astype(int):
        if lib_rows and rng.random() < 0.35:
            continue
        lib_rows.append({
            "steamid": "demo",
            "appid": appid,
            "playtime_forever": int(abs(rng.gauss(300, 600))),
            "playtime_2wks": int(abs(rng.gauss(60, 120))) if rng.random() < 0.3 else 0,
            "last_played": None,
            "source": "demo",
        })
    pd.DataFrame(lib_rows).to_parquet(ctx.cache / "library.parquet", index=False)
    log.info("demo library: %s 个游戏", len(lib_rows))
    cmd_profile(ctx)
    cmd_report(ctx)


# ------------------------------------------------------------------ main
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="steamdata", description="Steam 数据采集层")
    ap.add_argument("-c", "--config", default=None)
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--proxy", dest="proxy_a", default=None,
                    help="HTTP 代理，例 http://127.0.0.1:7890。用于 A/B 测试直连 vs 代理")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add_sub(name: str):
        # 子命令后面也要能写 --proxy，否则 run.py doctor --proxy ... 会报错
        p = sub.add_parser(name)
        p.add_argument("--proxy", dest="proxy_b", default=None)
        return p

    add_sub("doctor")
    p = add_sub("pool")
    p.add_argument("--pages", type=int, default=30)
    p.add_argument("--tagid", type=int, default=None)
    p = add_sub("enrich"); p.add_argument("--limit", type=int, default=None)
    add_sub("sample")
    p = add_sub("crawl"); p.add_argument("--limit", type=int, default=None)
    add_sub("export")
    add_sub("report")
    p = add_sub("library")
    p.add_argument("--steamid", default=None, help="64 位 SteamID，配合 --api-key 使用")
    p.add_argument("--api-key", default=None, help="Steam Web API key（可选，有则走官方接口）")
    p.add_argument("--vdf", default=None, help="指定 localconfig.vdf 路径（默认自动找）")
    add_sub("profile")
    p = add_sub("demo"); p.add_argument("--n", type=int, default=900)

    a = ap.parse_args(argv)
    setup_logging(a.verbose)
    proxy = getattr(a, "proxy_a", None) or getattr(a, "proxy_b", None)
    ctx = Ctx(a.config, proxy)

    if a.cmd == "doctor":
        rows = ctx.src.doctor()
        for r in rows:
            print(f"{'OK  ' if r['ok'] else 'FAIL'} {r['source']:<22} {r['note']}")
        ok = sum(1 for r in rows if r["ok"])
        print(f"\n可用 {ok}/{len(rows)}。不可用的源会自动降级，见 sources.py 顶部说明。")
        if ok < len(rows):
            print("排查顺序：① 换手机热点 ② 加 --proxy 走代理 ③ 海外 VPS 跑同一份代码。")
            print("注意：Steam 客户端加速器多数只接管游戏进程流量，python 脚本不一定吃到。")
        return 0 if ok == len(rows) else 1
    elif a.cmd == "pool":
        cmd_pool(ctx, a.pages, a.tagid)
    elif a.cmd == "enrich":
        cmd_enrich(ctx, a.limit)
    elif a.cmd == "sample":
        cmd_sample(ctx)
    elif a.cmd == "crawl":
        cmd_crawl(ctx, a.limit)
    elif a.cmd == "export":
        cmd_export(ctx)
    elif a.cmd == "report":
        cmd_report(ctx)
    elif a.cmd == "library":
        cmd_library(ctx, a.steamid, a.api_key, a.vdf)
    elif a.cmd == "profile":
        cmd_profile(ctx)
    elif a.cmd == "demo":
        cmd_demo(ctx, a.n)
    return 0


if __name__ == "__main__":
    sys.exit(main())
