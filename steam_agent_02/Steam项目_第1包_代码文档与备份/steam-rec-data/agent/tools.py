"""Agent 能力层（function calling）。

Agent 只做决策，不做搬运：每个 tool 都是确定性函数，Agent 负责选择调用顺序、
决定抓取深度、处理异常分支、生成报告。不要用 LLM 逐条解析 JSON 字段。

把 TOOLS 直接喂给模型的 tools 参数，dispatch() 作为执行器。
"""
from __future__ import annotations

import json
from typing import Any

from steamdata.config import load_config


# ---------------------------------------------------------------- 工具定义
TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "doctor",
            "description": "探测各数据源当前是否可用。任何抓取任务开始前必须先调用，"
                           "根据返回结果决定降级策略（本机实测 appreviews / steamspy / "
                           "api.steampowered.com 常不可用）。",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "build_pool",
            "description": "用商店搜索接口翻页建立候选池，得到 appid 与标签 id 列表。",
            "parameters": {
                "type": "object",
                "properties": {
                    "pages": {"type": "integer", "description": "翻页数，每页 100 个。建议 30~60"},
                    "tagid": {"type": "integer", "description": "可选，只抓某个标签下的游戏"},
                },
                "required": ["pages"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "enrich_candidates",
            "description": "对候选池补详情（评论数/标签/类型/价格/是否成人/是否 VR），"
                           "抽样必须依赖此结果。耗时约 1.2 请求/秒。",
            "parameters": {
                "type": "object",
                "properties": {"limit": {"type": "integer", "description": "最多处理多少个"}},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sample_games",
            "description": "分层抽样：硬过滤 + 品类定向层 + 热度分档层，产出 500~1000 的测试集。",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "crawl",
            "description": "抓取正式数据：商店详情 + 评论汇总 + 近 30 天汇总 + 评论正文 + "
                           "SteamSpy + CCU，可断点续抓。",
            "parameters": {
                "type": "object",
                "properties": {"limit": {"type": "integer", "description": "最多抓多少个游戏"}},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "export_tables",
            "description": "把缓存里的原始记录整理成 5 张表，同时输出 CSV 和 Parquet。",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_library",
            "description": "读取用户 Steam 游戏库（含每个游戏的游玩时长）。优先读本机 "
                           "localconfig.vdf，完全不需要网络；有 API key 时走官方接口。"
                           "读取前必须确认用户已同意。",
            "parameters": {
                "type": "object",
                "properties": {
                    "steamid": {"type": "string", "description": "64 位 SteamID，配合 api_key"},
                    "api_key": {"type": "string", "description": "可选，有则走 Web API"},
                    "vdf": {"type": "string", "description": "可选，指定 localconfig.vdf 路径"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "build_profile",
            "description": "由游戏库 + catalog 构建用户标签画像，输出权重与置信度。"
                           "置信度低于 0.3 时画像不可信，应退回全局多样策略。",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "quality_report",
            "description": "生成数据质量报告（抽样配额、剔除清单、字段填充率、评论粒度分布、"
                           "用户画像结论、已知偏差声明）。",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
]


# ---------------------------------------------------------------- 执行器
def dispatch(name: str, args: dict[str, Any], cfg_path: str | None = None) -> dict[str, Any]:
    """把 tool 调用转成 pipeline 的具体动作，返回给模型的可读结果。"""
    from steamdata import pipeline

    cfg = load_config(cfg_path)
    ctx = pipeline.Ctx(cfg_path)

    if name == "doctor":
        rows = ctx.src.doctor()
        return {
            "sources": rows,
            "usable": [r["source"] for r in rows if r["ok"]],
            "broken": [r["source"] for r in rows if not r["ok"]],
            "advice": _advice(rows),
        }
    if name == "build_pool":
        pipeline.cmd_pool(ctx, int(args.get("pages", 30)), args.get("tagid"))
        return {"ok": True, "pool_size": _pool_size(ctx)}
    if name == "enrich_candidates":
        pipeline.cmd_enrich(ctx, args.get("limit"))
        return {"ok": True, "candidates": _candidates(ctx)}
    if name == "sample_games":
        pipeline.cmd_sample(ctx)
        return {"ok": True, "sample_list": str(_data_dir(cfg) / "sample_list.csv")}
    if name == "crawl":
        pipeline.cmd_crawl(ctx, args.get("limit"))
        return {"ok": True, "raw_records": len(list(ctx.raw.glob("*.json")))}
    if name == "export_tables":
        pipeline.cmd_export(ctx)
        return {"ok": True, "dir": str(_data_dir(cfg))}
    if name == "read_library":
        pipeline.cmd_library(ctx, args.get("steamid"), args.get("api_key"), args.get("vdf"))
        return {"ok": True, "library": str(ctx.cache / "library.parquet")}
    if name == "build_profile":
        pipeline.cmd_profile(ctx)
        pm = _data_dir(cfg) / "profile_meta.parquet"
        if pm.exists():
            import pandas as pd
            r = pd.read_parquet(pm).iloc[0]
            return {"ok": True, "coverage": float(r["coverage"]),
                    "confidence": float(r["confidence"]), "note": str(r["note"]),
                    "top_tags": str(r["top_tags"]).split("|")}
        return {"ok": True}
    if name == "quality_report":
        pipeline.cmd_report(ctx)
        return {"ok": True, "report": str(_data_dir(cfg) / "数据质量报告.md")}
    return {"ok": False, "error": f"unknown tool: {name}"}


def _advice(rows: list[dict]) -> str:
    broken = {r["source"] for r in rows if not r["ok"]}
    tips = []
    if "store.appreviews" in broken:
        tips.append("评论接口不可用：先跑抽样和详情，评论数据换网络/代理后再补，"
                    "或用 steamcommunity.com/app/{appid}/reviews 页面作为兜底。")
    if "steamspy.appdetails" in broken:
        tips.append("SteamSpy 403：跳过销量与中位时长，改用评论里的 playtime 估中位时长。")
    if "api.applist" in broken:
        tips.append("官方 GetAppList 不可用：改用商店搜索接口翻页建池（默认方案）。")
    if "api.ccu" in broken:
        tips.append("实时 CCU 不可用：ccu_now 置空，热度用评论总量代理。")
    return " ".join(tips) or "全部可用，直接按顺序执行。"


def _pool_size(ctx) -> int:
    import pandas as pd
    p = ctx.cache / "pool.parquet"
    return len(pd.read_parquet(p)) if p.exists() else 0


def _candidates(ctx) -> int:
    import pandas as pd
    p = ctx.cache / "candidates.parquet"
    return len(pd.read_parquet(p)) if p.exists() else 0


def _data_dir(cfg):
    from pathlib import Path
    return Path(cfg["out_dir"]) / cfg["dataset_version"]


if __name__ == "__main__":
    print(json.dumps(TOOLS, ensure_ascii=False, indent=2))
