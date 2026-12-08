"""Streamlit interface for the small, inspectable Steam Agent workflow."""

from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
from html import escape
from importlib import reload
from pathlib import Path
import os
from urllib.parse import urlsplit
import re
import secrets
import sqlite3
from threading import Lock
from uuid import uuid4

import streamlit as st

import agent
import config
import dialogue
import llm_client
import schemas
from tools import catalogue, dataset500, knowledge, prices, reviews, search, test100
from tools import dataset_overview as overview_tools


st.set_page_config(page_title="Steam Agent · 游戏选购助手", page_icon="🎮", layout="wide")
st.markdown(
    """
    <style>
    .block-container {max-width: 1320px; padding-top: 2.2rem; padding-bottom: 3rem;}
    [data-testid="stSidebar"] {background: var(--secondary-background-color);}
    .eyebrow {font-size: .75rem; letter-spacing: .18em; font-weight: 700; color: #45716f;}
    .source-badge {display: inline-block; background: #eef5f4; color: #285950;
        border: 1px solid #cde1db; border-radius: 20px; padding: .2rem .7rem;
        font-size: .78rem; font-weight: 600; margin-bottom: .7rem;}
    .game-title {font-size: 1.05rem; font-weight: 700; margin-bottom: .35rem;}
    .overview-row {display: flex; gap: .6rem; flex-wrap: wrap; margin: 0 0 .9rem 0;}
    .overview-cell {flex: 1 1 110px; background: #f3f6f9; border: 1px solid #e0e8ee;
        border-radius: 10px; padding: .55rem .8rem;}
    .overview-cell b {display: block; font-size: 1.25rem; color: #1f4b48; line-height: 1.2;}
    .overview-cell span {font-size: .76rem; color: #667583;}
    </style>
    """,
    unsafe_allow_html=True,
)


def file_fingerprint(path: Path) -> tuple:
    resolved = path.resolve()
    info = resolved.stat()
    return str(resolved), info.st_mtime_ns, info.st_size, info.st_ino


def database_identity(path: Path) -> tuple[int, int] | None:
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    # Task writes change mtime, but replacing the database changes its identity.
    return info.st_dev, info.st_ino


@st.cache_resource(max_entries=8, show_spinner=False)
def cached_agent(resource_key: tuple, _settings: config.Settings) -> tuple[agent.SteamAgent, tuple | None]:
    """Share only the stateless engine; connections and user state stay per call.

    The underscore excludes Settings (and its API key) from cache metadata.
    cache_resource retains the engine in memory; it does not serialize it.
    """
    engine = agent.SteamAgent(settings=_settings)
    return engine, database_identity(_settings.db_path)


@st.cache_resource(show_spinner=False)
def module_reload_lock():
    return Lock()


def load_app_settings() -> config.Settings:
    def supports_catalogues() -> bool:
        return (
            hasattr(config.Settings, "catalogue_source")
            and hasattr(schemas.AgentResponse, "catalogue_source")
            and hasattr(schemas.AgentResponse, "catalogue_dataset")
            and hasattr(agent, "load_package_games")
            and hasattr(agent, "test100")
            and hasattr(agent, "price_tools")
            and hasattr(agent, "knowledge_tools")
            and hasattr(agent, "dialogue")
            and hasattr(dialogue, "cny_market_question")
            and hasattr(knowledge, "conversational_reply")
            and hasattr(prices, "PRICE_SNAPSHOT_FIELDS")
            and hasattr(llm_client.DeepSeekClient, "answer_from_dataset")
        )

    with module_reload_lock():
        if not supports_catalogues():
            # A running server can rerun app.py while retaining modules from
            # before the catalogue migration. Refresh dependencies before Agent.
            modules = (config, schemas, dialogue, llm_client, test100, dataset500, knowledge, catalogue,
                       search, prices, reviews, overview_tools, agent)
            project = Path(__file__).resolve().parent
            for module in modules:
                expected = project.joinpath(*module.__name__.split(".")).with_suffix(".py")
                if Path(module.__file__).resolve() != expected:
                    raise RuntimeError("加载到了其他目录的 Agent 模块。请从本项目的 run.py 重新启动。")
            for module in modules:
                reload(module)
            if not supports_catalogues():
                raise RuntimeError("Agent 项目文件版本不一致。请确认使用同一版本的项目文件后重新启动。")
        return config.load_settings()


def get_engine(settings: config.Settings, mode: str) -> agent.SteamAgent:
    effective = replace(
        settings, mode=mode,
        db_path=settings.db_path.resolve(),
    )
    if effective.catalogue_source == "demo":
        effective = replace(effective, data_path=effective.data_path.resolve())
        catalogue_fingerprint = file_fingerprint(effective.data_path)
    else:
        catalogue_fingerprint = catalogue.package_fingerprint(combined=effective.catalogue_source == "combined")
    key = (
        mode, str(effective.db_path), effective.catalogue_source, catalogue_fingerprint,
        effective.model, effective.base_url, effective.timeout,
        sha256(effective.api_key.encode("utf-8")).digest(),
        id(agent.SteamAgent),
    )
    engine, original_database = cached_agent(key, _settings=effective)
    if original_database != database_identity(effective.db_path):
        cached_agent.clear(key)
        engine, _ = cached_agent(key, _settings=effective)
    return engine


def money(value: int | None, currency: str = "CNY") -> str:
    if value is None:
        return "待确认"
    prefix = "¥" if currency == "CNY" else f"{currency} "
    return f"{prefix}{value / 100:.2f}"


def join_values(values: list | None) -> str:
    return "、".join(str(item) for item in (values or [])) or "未指定"


def source_label(kind: str | None) -> str:
    return {
        "snapshot": "真实采集快照",
        "dataset_demo": "数据包模拟样本",
        "demo": "旧版虚构演示样本",
        "steam_test100_real": "真实 100 游戏采集快照",
        "csv_real": "外部目录采集快照",
        "csv_simulated": "外部目录模拟样本",
        "csv_unknown": "外部目录来源待核实",
    }.get(kind, kind or "来源待确认")


def catalogue_dataset(engine: agent.SteamAgent) -> str:
    fallback = "demo" if engine.catalogue_source == "demo" else "legacy_packages"
    return getattr(engine, "catalogue_dataset", fallback)


def catalogue_label(engine: agent.SteamAgent) -> str:
    return {
        "steam_test100": "真实100游戏 · 本地采集数据库",
        "steam_combined": "合并真实游戏 · 500 游戏分包与原 100 游戏",
        "legacy_packages": "旧交付数据包 · 历史采集快照",
        "demo": "旧版虚构演示库",
        "custom_catalogue": "外部导入目录",
    }.get(catalogue_dataset(engine), "本地游戏目录")


def render_dataset_overview(engine: agent.SteamAgent) -> None:
    def fmt(value: int | None) -> str:
        return f"{value:,}" if value is not None else "未读取"

    combined = catalogue_dataset(engine) == "steam_combined"
    real, *simulated = overview_tools.dataset_overview(combined=combined)
    with st.expander("数据集概览", expanded=True):
        games, reviews, active = st.columns(3)
        games.metric("真实游戏", fmt(real.games))
        reviews.metric("真实玩家评论", fmt(real.reviews))
        active.metric("当前推荐目录", f"{len(engine.games):,} 款" if not engine.catalogue_warning else "未加载")
        if combined:
            st.caption("游戏按 AppID 去重，评论按评论 ID 去重。两批样本的价格以各自采集时间为准。")
            st.caption("可以分别查询「500 游戏数据集」和「真实100游戏数据集」的统计。")
        elif (config.ROOT_DIR / real.game_source).resolve() == (config.ROOT_DIR / test100.DATABASE).resolve():
            st.caption(
                f"真实游戏和中文玩家评论来自 {real.game_source.as_posix()}。"
                "评论为采集样本，价格为记录时的快照；模拟样本仍按版本分开查询。"
            )
        else:
            st.caption("旧交付目录：真实游戏来自第一包，玩家评论来自第二包。模拟样本可按版本查询。")
        st.caption("模拟样本 · " + "　".join(
            f"{row.name}：{fmt(row.games)} 款 / {fmt(row.reviews)} 条评论" for row in simulated
        ))


def render_price_snapshot(game: dict, catalogue_game: dict | None) -> None:
    match_fields = ("price_source", "price_checked_at", "price_minor", "region", "currency", "edition", "source_kind")
    if catalogue_game and game.get("price_source") and all(
        game.get(field) == catalogue_game.get(field) for field in match_fields
    ):
        # Older task results can display newly exposed metadata when they refer
        # to exactly the same price record.
        game = {**{field: catalogue_game.get(field) for field in prices.PRICE_SNAPSHOT_FIELDS}, **game}
    currency = game.get("currency") or "币种未记录"
    kind = game.get("source_kind")
    label = "模拟价格" if kind in {"demo", "dataset_demo", "csv_simulated"} else "快照价格"
    st.metric(label, money(game.get("price_minor"), currency))

    original = game.get("price_initial_minor")
    discount = game.get("discount_pct")
    original_text = money(original, currency) if original is not None else "未记录"
    discount_text = f"{discount}%" if discount is not None else "未记录"
    free = " · 免费游玩" if game.get("is_free") is True else ""
    st.caption(f"原价 {original_text} · 降价 {discount_text}{free}")

    region = game.get("region") or "地区未记录"
    edition = game.get("edition") or "版本未记录"
    captured = game.get("price_checked_at") or "未记录"
    st.caption(f"{source_label(kind)} · {region} / {currency} · {edition} · 价格记录时间 {captured}")
    if game.get("price_error"):
        st.caption(game["price_error"])
    if game.get("price_source"):
        st.caption(f"价格来源 {game['price_source']}")
    if game.get("source") and game["source"] != game.get("price_source"):
        st.caption(f"游戏资料 {game['source']}")


def render_requirements(state, requirements=None) -> None:
    requirements = requirements if requirements is not None else state.requirements
    st.subheader("本次需求")
    st.metric("预算上限", money(requirements.budget_minor, requirements.currency))
    st.caption(f"商店地区 {requirements.region} · {requirements.currency} · 需求版本 {state.version}")
    mode_labels = {"singleplayer": "单机", "multiplayer": "联机"}
    platform_labels = {"windows": "Windows", "mac": "macOS", "linux": "Linux"}
    rows = {
        "语言": join_values(requirements.required_languages),
        "平台": platform_labels.get(requirements.platform, "未指定"),
        "游玩方式": mode_labels.get(requirements.play_mode, "未指定"),
        "必须包含": join_values(requirements.required_tags),
        "明确排除": join_values(requirements.excluded_tags),
        "偏好": join_values(requirements.preferred_tags),
        "尽量避免": join_values(requirements.avoided_tags),
        "已拥有 AppID": join_values(requirements.owned_appids),
    }
    for label, value in rows.items():
        st.markdown(f"**{label}：** {value}")
    st.caption("以上为本轮生效条件，包含长期画像；本轮修改只影响当前任务，明确要求长期保存才更新画像。")
    with st.expander("查看结构化需求"):
        st.json({"本轮条件": state.requirements.to_dict(), "合并长期画像后": requirements.to_dict()})


def activate_profile(code: str | None) -> None:
    """Switch owners only on an explicit action, never on an ordinary rerun."""
    if code is None:
        owner = f"browser-{uuid4().hex}"
        st.session_state.steam_profile_code = None
    else:
        owner = "profile-" + sha256(f"steam-agent-profile:{code}".encode("utf-8")).hexdigest()
        st.session_state.steam_profile_code = code
    if st.session_state.steam_user_id != owner:
        st.session_state.steam_user_id = owner
        st.session_state.pop("steam_task_id", None)
        st.session_state.pop("steam_task_owner", None)
    st.rerun()


def render_profile_controls() -> None:
    with st.expander("本机档案与恢复", expanded=False):
        active_code = st.session_state.get("steam_profile_code")
        if active_code:
            st.caption("当前使用可恢复档案。切换档案会新建本轮任务。")
            st.write("请自行保存恢复码；下次打开页面时粘贴它，即可继续使用同一份长期画像。")
            st.code(active_code, language=None)
        else:
            st.caption("当前为匿名会话；如需在新会话中继续使用长期画像，请先创建可恢复档案。")
        if st.button("创建新的可恢复档案", key="steam_create_profile", width="stretch"):
            activate_profile(secrets.token_urlsafe(18))
        with st.form("steam_resume_profile", clear_on_submit=True):
            code = st.text_input("档案恢复码", type="password", key="steam_resume_code_input")
            if st.form_submit_button("使用恢复码", width="stretch"):
                code = code.strip()
                if re.fullmatch(r"[A-Za-z0-9_-]{24,128}", code):
                    activate_profile(code)
                else:
                    st.error("请输入完整恢复码：24–128位英文字母、数字、下划线或短横线。")
        if active_code and st.button("退出档案，使用新的匿名会话", width="stretch"):
            activate_profile(None)
        st.caption("本机档案不是账户登录。持有恢复码的人可读写对应画像，请妥善保管。原始恢复码不写入数据库。")


def render_profile(profile) -> None:
    st.subheader("长期画像")
    if profile is None:
        st.caption("尚未保存长期偏好。可以在对话中明确说“记住”。")
    else:
        st.markdown(f"**喜欢：** {join_values(profile.preferred_tags)}")
        st.markdown(f"**尽量避免：** {join_values(profile.avoided_tags)}")
        st.markdown(f"**已拥有 AppID：** {join_values(profile.owned_appids)}")
        st.caption(f"画像版本 {profile.version} · 更新时间 {profile.updated_at}")
    with st.expander("如何查看和修改画像"):
        st.write("直接在对话中输入：")
        for command in (
            "记住我喜欢探索",
            "记住我不喜欢重复刷资源",
            "忘掉我喜欢探索的偏好",
            "查看我的画像",
            "清空我的画像",
        ):
            st.code(command, language=None)
        st.caption("长期偏好会用于新任务；预算、语言、平台等本轮条件不会自动写入画像。")


HISTORY_PAGE_SIZE = 40


def show_earlier_messages() -> None:
    st.session_state.steam_history_limit += HISTORY_PAGE_SIZE


def render_history(state) -> None:
    if st.session_state.get("steam_history_task") != state.task_id:
        st.session_state.steam_history_task = state.task_id
        st.session_state.steam_history_limit = HISTORY_PAGE_SIZE
    limit = st.session_state.steam_history_limit
    if len(state.history) > limit:
        st.button(
            f"查看更早的消息（还有 {len(state.history) - limit} 条）",
            key=f"history_earlier_{state.task_id}", on_click=show_earlier_messages,
        )
    for item in state.history[-limit:]:
        with st.chat_message(item.get("role", "assistant")):
            st.write(item.get("content", ""))


def render_pending_question(state) -> str | None:
    questions = getattr(state, "pending_questions", [])
    if not questions:
        return None
    question = questions[0]
    st.info(question.prompt)
    if len(questions) > 1:
        st.caption(f"另有 {len(questions) - 1} 项待确认，将依次询问。")
    for index, option in enumerate(question.options):
        if st.button(
            option.label,
            key=f"clarify_{state.task_id}_{state.version}_{question.key}_{index}",
            width="stretch",
        ):
            return option.label
    if question.skippable and st.button(
        "跳过这个问题",
        key=f"skip_{state.task_id}_{state.version}_{question.key}",
        width="stretch",
    ):
        return "跳过这个问题"
    if question.options:
        st.caption("也可以输入选项名称、序号，或“前者 / 后者”继续。")
    else:
        st.caption("请在对话中补充具体条件。")
    return None


def render_privacy_notice(mode: str) -> None:
    with st.expander("隐私、密钥与恢复码"):
        st.markdown(
            "- 恢复码用于在同一实例找回长期画像。持有恢复码的人可以读写画像，请妥善保存。\n"
            "- 任务数据库保存派生的用户标识。更换浏览器后可用恢复码连接旧画像。\n"
            "- API 密钥由服务端环境或本地配置提供，网页只显示模型名称。"
        )
        if mode == "deepseek":
            st.caption("本轮输入、必要对话上下文和相关本地资料摘录会发送至配置的 DeepSeek 服务。")
        else:
            st.caption("离线需求解析在本地完成。")


def render_trial_banner(mode: str, first_example: str) -> None:
    with st.expander("试用任务（约 5 分钟）", expanded=True):
        st.markdown(
            f"1. 点击下方「{first_example}」，查看需求、候选、评论和价格。\n"
            "2. 输入「预算改成100元」，确认原有平台和玩法条件仍保留。\n"
            "3. 输入「不想太肝」并回答追问，再试试「记住我喜欢探索」和「查看我的画像」。\n"
            "4. 在侧栏创建可恢复档案，保存恢复码，再尝试恢复画像。"
        )
        st.caption("当前试用采用 DeepSeek 解析。" if mode == "deepseek" else "当前试用采用离线规则解析。")
        if feedback_url := os.environ.get("STEAM_AGENT_FEEDBACK_URL", "").strip():
            try:
                link = urlsplit(feedback_url)
            except ValueError:
                return
            if link.scheme == "https" and link.hostname and not link.username and not link.password:
                st.link_button("填写试用反馈问卷", feedback_url)


def render_overview(result: dict | None) -> None:
    """Small numeric summary above the result list; HTML only, so AppTest metrics stay intact."""
    if not result or result.get("status") in {"profile", "clarification", "error"}:
        return
    candidates = result.get("candidates", []) or []
    evidence = result.get("evidence", []) or []
    bundles = result.get("bundles", []) or []
    if not (candidates or bundles):
        return
    st.markdown(
        '<div class="overview-row">'
        f'<div class="overview-cell"><b>{len(candidates)}</b><span>候选游戏</span></div>'
        f'<div class="overview-cell"><b>{len(evidence)}</b><span>评论证据</span></div>'
        f'<div class="overview-cell"><b>{len(bundles)}</b><span>预算组合</span></div>'
        '</div>',
        unsafe_allow_html=True,
    )


def render_results(result: dict | None, engine: agent.SteamAgent) -> None:
    if not result:
        st.info("输入需求后，这里会展示候选、评论依据和预算组合。")
        return
    status = result.get("status", "")
    result_source = result.get("catalogue_source", "demo")
    result_dataset = result.get("catalogue_dataset") or (
        "legacy_packages" if result_source == "packages" else "demo"
    )
    if (
        status in {"ok", "no_matches"}
        and (result_source != engine.catalogue_source or result_dataset != catalogue_dataset(engine))
    ):
        st.info("数据源已切换，以下为之前的结果；发送“重新推荐”可使用当前目录刷新推荐。")
    if status == "knowledge":
        st.subheader("数据集依据")
        for item in result.get("evidence", []):
            with st.expander(f"{source_label(item.get('source_kind'))} · {item['source']}"):
                st.text(item["text"])
        return
    if status == "chat":
        st.info("DeepSeek 自由问答。本次选购条件与已有追问已保留。")
    elif status == "clarification":
        st.info("请在对话中补充或确认条件，再继续推荐。")
    elif status == "no_matches":
        st.info("本轮使用的目录内没有符合条件的游戏，可以修改需求继续尝试。")
    elif status == "error":
        st.warning("本轮未完成，请根据对话中的提示调整后重试。")
    elif status == "profile":
        st.info("本轮已处理长期画像；本次选购条件单独保留，继续提出选购需求即可推荐。")
    for warning in result.get("warnings", []):
        st.warning(warning)

    candidates = [] if status == "profile" else result.get("candidates", [])
    evidence = [] if status == "profile" else result.get("evidence", [])
    catalogue_games = {game["appid"]: game for game in engine.games} if candidates else {}
    if candidates:
        st.subheader("候选游戏")
    for game in candidates:
        with st.container(border=True):
            details, price = st.columns([3, 2])
            with details:
                st.markdown(
                    f'<div class="game-title">{escape(str(game["name"]))}</div>',
                    unsafe_allow_html=True,
                )
                st.caption(" · ".join(game.get("tags", [])))
                if game.get("gameplay_label"):
                    st.caption(f"玩法层 · {game['gameplay_label']}  /  {game.get('sample_layer') or '未标注'}")
                if game.get("developers"):
                    st.caption("开发商 · " + "、".join(game["developers"]))
                for key in ("combat_label", "galgame_label", "sim_label"):
                    if game.get(key):
                        st.caption(game[key])
                st.write(game.get("description", ""))
                if (game.get("source_kind") in {"snapshot", "csv_real", "steam_test100_real"}
                        and type(game.get("appid")) is int):
                    st.link_button("在 Steam 查看", f"https://store.steampowered.com/app/{game['appid']}/")
            with price:
                render_price_snapshot(game, catalogue_games.get(game.get("appid")))
            reasons = game.get("match_reasons", [])
            if reasons:
                st.write("**匹配理由：** " + "；".join(reasons))
            reviews = [item for item in evidence if item.get("appid") == game.get("appid")]
            with st.expander(f"评论依据（{len(reviews)}条）"):
                if not reviews:
                    st.caption("暂无匹配的评论证据，不能据此判断对应玩法。")
                for item in reviews:
                    st.markdown(f"> {item.get('text', '')}")
                    st.caption(
                        f"{source_label(item.get('source_kind'))} · 证据 {item.get('evidence_id', '')}"
                        f" · {item.get('created_at', '时间待确认')} · {item.get('source', '来源待确认')}"
                    )

    bundles = [] if status == "profile" else result.get("bundles", [])
    if bundles:
        st.subheader("预算组合")
        rows = []
        for bundle in bundles:
            currency = bundle.get("currency", "CNY")
            rows.append({
                "组合": " ＋ ".join(bundle.get("names", [])),
                "组合总价": money(bundle.get("total_minor"), currency),
                "剩余预算": money(bundle.get("remaining_minor"), currency),
            })
        st.dataframe(rows, width="stretch", hide_index=True)
        st.caption("组合按记录价格以整数分计算。历史快照和模拟样本均不代表当前商店价格，采集时间及来源见候选卡。")

    with st.expander("工具执行记录"):
        calls = result.get("tool_calls", [])
        if not calls:
            st.caption("本轮尚未执行检索或预算工具。")
        for call in calls:
            mark = "✓" if call.get("success") else "!"
            st.write(f"{mark} **{call.get('name', '工具')}** · {call.get('status', '')}")
            st.caption(f"来源：{call.get('source', '')} · 执行时间：{call.get('queried_at', '')}")
            if call.get("error"):
                st.warning(call["error"])
        st.json({"intent": result.get("intent"), "scope": result.get("scope"), "calls": calls})


def main() -> None:
    try:
        settings = load_app_settings()
    except (ValueError, OSError, ImportError, RuntimeError) as exc:
        st.error(f"无法读取项目配置：{exc}")
        st.stop()

    if "steam_user_id" not in st.session_state:
        st.session_state.steam_user_id = f"browser-{uuid4().hex}"

    with st.sidebar:
        st.markdown("### Steam Agent")
        st.caption("NLP 课程项目 · 基础框架")
        mode_labels = {"demo": "离线规则解析", "deepseek": "DeepSeek 需求理解"}
        mode = st.selectbox(
            "需求理解模式",
            ["demo", "deepseek"],
            index=0 if settings.mode == "demo" else 1,
            format_func=lambda value: mode_labels[value],
            key="steam_mode",
        )
        if mode == "demo":
            st.caption("规则解析，无需 API Key，无模型网络请求。")
        else:
            st.caption("DeepSeek 可理解选购需求，也可根据本地数据包的检索结果回答问题。")
            st.caption(f"配置模型：{settings.model}")
        render_profile_controls()

    if mode == "deepseek" and not settings.api_key:
        st.title("Steam 游戏选购助手")
        st.warning("尚未配置 DEEPSEEK_API_KEY。请在项目 .env 中填写，或在左侧选择离线规则解析。")
        st.stop()

    try:
        engine = get_engine(settings, mode)
        with st.sidebar:
            start_new_task = st.button("新建选购任务", width="stretch")
        needs_new_task = (
            start_new_task
            or not st.session_state.get("steam_task_id")
            or st.session_state.get("steam_task_mode") != mode
            or st.session_state.get("steam_task_owner", st.session_state.steam_user_id)
            != st.session_state.steam_user_id
        )
        if needs_new_task:
            state = engine.new_task(user_id=st.session_state.steam_user_id)
            profile = engine.get_profile(st.session_state.steam_user_id)
        else:
            state, profile = engine.get_task_context(
                st.session_state.steam_task_id, st.session_state.steam_user_id,
            )
            if state is None:
                state = engine.new_task(user_id=st.session_state.steam_user_id)
                profile = engine.get_profile(st.session_state.steam_user_id)
        st.session_state.steam_task_id = state.task_id
        st.session_state.steam_task_mode = mode
        st.session_state.steam_task_owner = state.user_id
        effective_requirements = engine.effective_requirements(state, profile, load_profile=False)
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
        st.error(f"项目初始化失败：{exc}")
        st.stop()

    with st.sidebar:
        st.caption("推荐目录：" + catalogue_label(engine))
        if engine.catalogue_source in {"packages", "combined"}:
            st.info("价格和评论反映采集时的记录，不是实时查询。资料问答会另行标明项目文档、模拟数据或真实采集快照。")
        elif catalogue_dataset(engine) == "custom_catalogue":
            st.info("候选来自外部导入目录。资料问答可查询随项目交付的数据。")
        else:
            st.info("当前选购候选来自旧版演示数据。")
        if engine.catalogue_warning:
            st.warning(engine.catalogue_warning)
        st.divider()
        render_requirements(state, effective_requirements)
        st.divider()
        render_profile(profile)

    st.markdown('<div class="eyebrow">STEAM AGENT / PLAY YOUR WAY</div>', unsafe_allow_html=True)
    st.title("找到适合你的下一款游戏")
    badge = catalogue_label(engine)
    st.markdown(f'<span class="source-badge">{badge}</span>', unsafe_allow_html=True)
    st.write("输入预算、平台和偏好获取推荐，也可以直接询问游戏资料、价格和评论样本。")
    render_dataset_overview(engine)
    render_privacy_notice(mode)
    if os.environ.get("STEAM_AGENT_TRIAL_MODE", "").strip() == "1":
        first_example = {
            "steam_test100": "Mac 中文塔防", "steam_combined": "Mac 中文塔防", "legacy_packages": "中文单机",
            "custom_catalogue": "预算推荐",
        }.get(catalogue_dataset(engine), "探索单机")
        render_trial_banner(mode, first_example)

    submitted = None
    with st.expander("试试这些需求", expanded=not bool(state.history)):
        if catalogue_dataset(engine) in {"steam_test100", "steam_combined"}:
            summary_topic = "新导入的500游戏数据集" if catalogue_dataset(engine) == "steam_combined" else "真实100游戏数据集"
            examples = [
                ("Mac 中文塔防", "预算20元，需要中文和单机，平台Mac，需要塔防游戏。"),
                ("免费联机", "预算0元，需要中文和联机。"),
                ("评论样本", f"查资料：{summary_topic}中有多少款游戏和评论？"),
            ]
        elif engine.catalogue_source in {"packages", "combined"}:
            examples = [
                ("中文单机", "预算30元，需要中文和单机。"),
                ("免费联机", "预算0元，需要中文和联机。"),
                ("评论样本", "Dota 2 的中文评论样本中，有多少条推荐和不推荐？"),
            ]
        elif catalogue_dataset(engine) == "custom_catalogue":
            examples = [
                ("预算推荐", "预算150元，请推荐游戏。"),
                ("调整预算", "预算改成100元。"),
                ("玩法筛选", "我想玩模拟经营。"),
            ]
        else:
            examples = [
                ("探索单机", "预算150元，需要中文和单机，喜欢探索，不想反复刷资源。"),
                ("调整预算", "预算改成100元，不要经营类。"),
                ("寻找塔防", "预算改成120元，需要塔防游戏。"),
            ]
        for column, (label, prompt) in zip(st.columns(3), examples):
            if column.button(label, width="stretch"):
                submitted = prompt

    chat_column, results_column = st.columns([1, 1.25], gap="large")
    with chat_column:
        st.subheader("需求对话")
        if not state.history:
            if catalogue_dataset(engine) in {"steam_test100", "steam_combined"}:
                example_hint = "20元以内、中文单机、Mac平台、塔防游戏；或免费联机游戏。"
            elif engine.catalogue_source in {"packages", "combined"}:
                example_hint = "30元以内、中文单机；或免费联机游戏。"
            else:
                example_hint = "150元以内、中文单机、喜欢探索、不想重复刷资源。"
            st.caption(f"例如：{example_hint}")
        render_history(state)
        clarification_answer = render_pending_question(state)
        if clarification_answer:
            submitted = clarification_answer
        message = st.chat_input("输入选购需求或资料问题", max_chars=3000)
        if message:
            submitted = message
    with results_column:
        result = state.last_result or {}
        total = result.get("matched_games")
        if (
            result.get("status") == "ok" and total
            and result.get("catalogue_source") == engine.catalogue_source
            and result.get("catalogue_dataset") == catalogue_dataset(engine)
        ):
            offset = result.get("candidate_offset", 0)
            shown = offset + len(result["candidates"])
            st.caption(f"共 {total} 款符合当前条件 · 显示第 {offset + 1}–{shown} 款")
            previous_page, next_page = st.columns(2)
            if offset and previous_page.button("上一批", key="previous_candidates", width="stretch"):
                submitted = "上一批"
            if shown < total and next_page.button("换一批", key="next_candidates", width="stretch"):
                submitted = "换一批"
        render_overview(state.last_result)
        render_results(state.last_result, engine)

    if submitted:
        try:
            with st.spinner("正在理解需求并执行工具…"):
                response = engine.run(
                    submitted,
                    user_id=st.session_state.steam_user_id,
                    task_id=state.task_id,
                )
            st.session_state.steam_task_id = response.state.task_id
            st.rerun()
        except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
            st.error(f"本轮执行失败：{exc}")


main()
