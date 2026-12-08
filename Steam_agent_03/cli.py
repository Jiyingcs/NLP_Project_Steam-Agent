"""Run the same Agent without a web interface or third-party dependencies."""

from __future__ import annotations

import argparse
from dataclasses import replace
import json
import sys

from agent import SteamAgent
from config import load_settings


DEMO_MESSAGES = [
    "预算150元，需要中文和单机，喜欢探索，不想重复刷资源。",
    "预算改成100元，不要经营类。",
    "预算改成120元，需要塔防游戏。",
]


def main() -> int:
    parser = argparse.ArgumentParser(description="Steam Agent本地命令行")
    parser.add_argument("--demo", action="store_true", help="使用离线解析运行三轮预设需求，保留配置的目录来源")
    parser.add_argument("--message", action="append", help="选购需求，可重复提供以测试多轮对话")
    parser.add_argument("--mode", choices=["demo", "deepseek"], help="需求理解模式")
    parser.add_argument("--catalogue-source", choices=["combined", "packages", "demo"], help="推荐目录：合并真实目录、原始交付目录或演示库")
    parser.add_argument("--task-id", help="继续已有的任务")
    parser.add_argument("--user-id", default="cli-local", help="本地用户标识")
    parser.add_argument("--db-path", help="覆盖SQLite路径")
    parser.add_argument("--json", action="store_true", help="输出结构化结果")
    args = parser.parse_args()
    if args.demo and args.message:
        parser.error("--demo与--message请选一种。")
    settings = load_settings()
    mode = "demo" if args.demo else (args.mode or settings.mode)
    effective = replace(settings, mode=mode, catalogue_source=args.catalogue_source or settings.catalogue_source)
    engine = SteamAgent(settings=effective, db_path=args.db_path)
    if engine.catalogue_warning:
        print(f"目录加载提示：{engine.catalogue_warning}", file=sys.stderr)
    messages = DEMO_MESSAGES if args.demo else (args.message or [])
    task_id = args.task_id

    def send(message: str) -> bool:
        nonlocal task_id
        response = engine.run(message, user_id=args.user_id, task_id=task_id)
        task_id = response.state.task_id
        if args.json:
            print(json.dumps(response.to_dict(), ensure_ascii=False, indent=2))
        else:
            print(f"\n你：{message}\n助手：{response.message}")
            print(f"状态：{response.status} | 任务：{task_id} | 版本：{response.state.version}")
            if response.intent != "dataset_qa":
                source = {
                    "steam_test100": "Steam 真实 100 游戏数据库",
                    "steam_combined": "Steam 合并游戏数据库",
                    "custom_catalogue": "外部游戏目录",
                    "legacy_packages": "旧项目数据包中的真实采集快照",
                    "demo": "旧版虚构演示库",
                }[engine.catalogue_dataset]
                print(f"目录：{source}；价格和评论均非实时Steam查询。")
                labels = {"snapshot": "真实采集快照", "dataset_demo": "数据包模拟样本", "demo": "旧版虚构演示样本"}
                for game in response.candidates:
                    kind = labels.get(game.get("source_kind"), "来源待确认")
                    print(f"  {game['name']} | {kind} | 价格时间：{game.get('price_checked_at') or '待确认'}")
                    if game.get("source"):
                        print(f"    来源：{game['source']}")
        return response.status != "error"

    succeeded = True
    if messages:
        for message in messages:
            succeeded = send(message) and succeeded
    else:
        print("Steam Agent · 输入选购需求，或输入“查资料：”后接问题。输入 exit 退出。")
        while True:
            try:
                message = input("\n选购需求> ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if message.lower() in {"exit", "quit", "退出"}:
                break
            if not message:
                continue
            succeeded = send(message) and succeeded
    return 0 if succeeded else 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        sys.exit(main())
    except (ValueError, OSError, RuntimeError) as error:
        print(f"执行失败：{error}", file=sys.stderr)
        sys.exit(1)
