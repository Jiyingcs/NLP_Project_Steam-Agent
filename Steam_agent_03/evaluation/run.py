"""Run historical offline scenarios with the explicitly selected demo catalogue."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile
from typing import Any

from agent import SteamAgent


CASES_PATH = Path(__file__).with_name("dev_cases.json")


def check_response(response: Any, expected: dict[str, Any], *, source_kind: str = "demo") -> list[str]:
    """Check observable outcomes and cross-module invariants, not internals."""
    errors: list[str] = []
    requirements = response.state.requirements.to_dict()
    expected_status = expected.get("status")
    if expected_status is not None and response.status != expected_status:
        errors.append(f"状态应为{expected_status}，实际为{response.status}")
    for name, value in expected.get("fields", {}).items():
        if requirements.get(name) != value:
            errors.append(f"{name}应为{value!r}，实际为{requirements.get(name)!r}")
    for name, values in expected.get("contains", {}).items():
        if not set(values).issubset(requirements.get(name, [])):
            errors.append(f"{name}缺少{values!r}")
    for name, values in expected.get("excludes", {}).items():
        if set(values).intersection(requirements.get(name, [])):
            errors.append(f"{name}错误包含{values!r}")

    candidates = response.candidates
    by_appid = {candidate["appid"]: candidate for candidate in candidates}
    if len(by_appid) != len(candidates):
        errors.append("候选包含重复AppID")
    if response.status == "ok" and not candidates:
        errors.append("推荐成功时必须提供候选")
    if response.status in {"clarification", "no_matches", "error"} and (candidates or response.bundles):
        errors.append("追问、无匹配或失败时不能继续展示旧推荐")

    budget = requirements["budget_minor"]
    if budget is not None and (type(budget) is not int or budget < 0):
        errors.append("预算不是非负整数分")
    for candidate in candidates:
        name = candidate.get("name", str(candidate["appid"]))
        tags = set(candidate.get("tags", []))
        if not set(requirements["required_languages"]).issubset(candidate.get("languages", [])):
            errors.append(f"{name}不满足语言条件")
        if not set(requirements["required_tags"]).issubset(tags):
            errors.append(f"{name}不满足必须类型")
        if set(requirements["excluded_tags"]).intersection(tags):
            errors.append(f"{name}包含排除类型")
        if candidate["appid"] in requirements["owned_appids"]:
            errors.append(f"{name}已拥有仍被推荐")
        if requirements["platform"] and requirements["platform"] not in candidate.get("platforms", []):
            errors.append(f"{name}不满足平台条件")
        if requirements["play_mode"] and requirements["play_mode"] not in candidate.get("modes", []):
            errors.append(f"{name}不满足单机/联机条件")
        if candidate.get("region") != requirements["region"] or candidate.get("currency") != requirements["currency"]:
            errors.append(f"{name}地区或币种不匹配")
        price = candidate.get("price_minor")
        if budget is not None and (type(price) is not int or price < 0 or price > budget):
            errors.append(f"{name}价格缺失或超预算")
        if candidate.get("source_kind") != source_kind:
            errors.append(f"{name}来源类型应为{source_kind}")
        if not candidate.get("price_checked_at"):
            errors.append(f"{name}缺少价格时间")

    for bundle in response.bundles:
        appids = bundle.get("appids", [])
        if not 1 <= len(appids) <= 2 or len(set(appids)) != len(appids):
            errors.append("购买组合必须含1–2款不重复游戏")
        if any(appid not in by_appid for appid in appids):
            errors.append("购买组合包含候选之外的游戏")
            continue
        prices = [by_appid[appid].get("price_minor") for appid in appids]
        if any(type(price) is not int or price < 0 for price in prices):
            errors.append("购买组合使用了未知或无效价格")
            continue
        total = bundle.get("total_minor")
        if type(total) is not int or total != sum(prices):
            errors.append("购买组合总价计算错误")
        if budget is not None and (total > budget or bundle.get("remaining_minor") != budget - total):
            errors.append("购买组合超预算或剩余预算错误")
        if budget is None and bundle.get("remaining_minor") is not None:
            errors.append("无预算限制时不应计算剩余预算")
        if bundle.get("currency") != requirements["currency"]:
            errors.append("购买组合币种不一致")

    evidence_ids = [item.get("evidence_id") for item in response.evidence]
    if any(not value for value in evidence_ids) or len(set(evidence_ids)) != len(evidence_ids):
        errors.append("评论证据ID缺失或重复")
    for item in response.evidence:
        if item.get("appid") not in by_appid:
            errors.append("评论证据与当前候选不对应")
        if not item.get("text") or not item.get("source") or not item.get("created_at"):
            errors.append("评论证据缺少原文、来源或时间")
        if item.get("source_kind") != source_kind:
            errors.append(f"评论证据来源类型应为{source_kind}")
    return errors


def run_scenarios(cases_path: Path = CASES_PATH, *, catalog_path: Path | None = None,
                  source_kind: str = "demo") -> dict[str, Any]:
    cases = json.loads(cases_path.read_text(encoding="utf-8-sig"))
    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="steam-agent-evaluation-") as directory:
        db_path = Path(directory) / "evaluation.sqlite3"
        agent = SteamAgent(mode="demo", catalogue_source="demo", db_path=db_path, data_path=catalog_path)
        for case in cases:
            state = agent.new_task(user_id="evaluation")
            turn_results: list[dict[str, Any]] = []
            for index, turn in enumerate(case["turns"], start=1):
                try:
                    response = agent.run(turn["message"], user_id="evaluation", task_id=state.task_id)
                    errors = check_response(response, turn.get("expect", {}), source_kind=source_kind)
                    turn_results.append({"turn": index, "status": response.status, "passed": not errors, "errors": errors})
                except Exception as error:
                    turn_results.append({"turn": index, "passed": False, "errors": [f"{type(error).__name__}: {error}"]})
            results.append({"id": case["id"], "description": case["description"], "passed": all(item["passed"] for item in turn_results), "turns": turn_results})
    passed = sum(item["passed"] for item in results)
    return {
        "evaluation_kind": "offline_development",
        "data_source": "fictional_demo" if catalog_path is None else f"csv_catalog:{source_kind}",
        "catalogue_source": agent.catalogue_dataset,
        "source_kind": source_kind,
        "total_scenarios": len(results),
        "passed_scenarios": passed,
        "failed_scenarios": len(results) - passed,
        "total_turns": sum(len(item["turns"]) for item in results),
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="运行历史演示库开发场景；不代表真实快照、保留集或真实玩家评估。")
    parser.add_argument("--cases", type=Path, default=CASES_PATH, help="开发场景JSON路径")
    parser.add_argument("--output", type=Path, help="可选：保存JSON结果，不记录API密钥或对话原文")
    parser.add_argument("--catalog", type=Path, help="外部目录 JSON，配合 --cases 指定对应场景")
    parser.add_argument("--source-kind", default="demo", help="预期的价格和评论来源标记，见目录的 .meta.json")
    args = parser.parse_args(argv)
    report = run_scenarios(args.cases, catalog_path=args.catalog, source_kind=args.source_kind)
    for result in report["results"]:
        mark = "PASS" if result["passed"] else "FAIL"
        print(f"[{mark}] {result['id']}：{result['description']}")
        for turn in result["turns"]:
            for error in turn["errors"]:
                print(f"  第{turn['turn']}轮：{error}")
    label = "历史演示库" if args.catalog is None else "外部目录"
    print(f"{label}开发场景：{report['passed_scenarios']}/{report['total_scenarios']}通过，共{report['total_turns']}轮。")
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 1 if report["failed_scenarios"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
