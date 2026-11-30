"""Streamlit interface for the small, inspectable Steam Agent workflow."""

from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
from html import escape
from pathlib import Path
import re
import secrets
import sqlite3
from uuid import uuid4

import streamlit as st

from agent import SteamAgent
from config import Settings, load_settings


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
    .muted {color: #667583; font-size: .85rem;}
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
def cached_agent(resource_key: tuple, _settings: Settings) -> tuple[SteamAgent, tuple | None]:
    """Share only the stateless engine; connections and user state stay per call.

    The underscore excludes Settings (and its API key) from cache metadata.
    cache_resource retains the engine in memory; it does not serialize it.
    """
    engine = SteamAgent(settings=_settings)
    return engine, database_identity(_settings.db_path)


def get_engine(settings: Settings, mode: str) -> SteamAgent:
    effective = replace(
        settings, mode=mode,
        db_path=settings.db_path.resolve(), data_path=settings.data_path.resolve(),
    )
    key = (
        mode, str(effective.db_path), file_fingerprint(effective.data_path),
        effective.model, effective.base_url, effective.timeout,
        sha256(effective.api_key.encode("utf-8")).digest(),
        id(SteamAgent),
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


def render_results(result: dict | None) -> None:
    if not result:
        st.info("输入需求后，这里会展示候选、评论依据和预算组合。")
        return
    status = result.get("status", "")
    if status == "clarification":
        st.info("请在对话中补充或确认条件，再继续推荐。")
    elif status == "no_matches":
        st.info("当前样本库内没有符合条件的游戏，可以修改需求继续尝试。")
    elif status == "error":
        st.warning("本轮未完成，请根据对话中的提示调整后重试。")
    elif status == "profile":
        st.info("本轮已处理长期画像；本次选购条件单独保留，继续提出选购需求即可推荐。")
    for warning in result.get("warnings", []):
        st.warning(warning)

    candidates = [] if status == "profile" else result.get("candidates", [])
    evidence = [] if status == "profile" else result.get("evidence", [])
    if candidates:
        st.subheader("候选游戏")
    for game in candidates:
        with st.container(border=True):
            left, right = st.columns([4, 1])
            with left:
                st.markdown(
                    f'<div class="game-title">{escape(str(game["name"]))}</div>',
                    unsafe_allow_html=True,
                )
                st.caption(" · ".join(game.get("tags", [])))
                st.write(game.get("description", ""))
            with right:
                st.metric("演示价格", money(game.get("price_minor"), game.get("currency", "CNY")))
            reasons = game.get("match_reasons", [])
            if reasons:
                st.write("**匹配理由：** " + "；".join(reasons))
            st.caption(
                f"演示数据 · {game.get('region', '待确认')} / {game.get('currency', '待确认')}"
                f" · {game.get('edition', '标准版')}"
                f" · 价格记录时间：{game.get('price_checked_at', '待确认')}"
            )
            reviews = [item for item in evidence if item.get("appid") == game.get("appid")]
            with st.expander(f"评论依据（{len(reviews)}条演示评论）"):
                if not reviews:
                    st.caption("暂无匹配的评论证据，不能据此判断对应玩法。")
                for item in reviews:
                    st.markdown(f"> {item.get('text', '')}")
                    st.caption(
                        f"证据 {item.get('evidence_id', '')} · {item.get('created_at', '时间待确认')}"
                        f" · {item.get('source', '演示数据')}"
                    )

    bundles = [] if status == "profile" else result.get("bundles", [])
    if bundles:
        st.subheader("预算组合")
        rows = []
        for bundle in bundles:
            currency = bundle.get("currency", "CNY")
            rows.append({
                "组合": " ＋ ".join(bundle.get("names", [])),
                "演示总价": money(bundle.get("total_minor"), currency),
                "剩余预算": money(bundle.get("remaining_minor"), currency),
            })
        st.dataframe(rows, width="stretch", hide_index=True)
        st.caption("组合由程序按整数分计算；演示价格用于验证流程，不构成实际购买建议。")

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
        settings = load_settings()
    except (ValueError, OSError) as exc:
        st.error(f"无法读取项目配置：{exc}")
        st.stop()

    if "steam_user_id" not in st.session_state:
        st.session_state.steam_user_id = f"browser-{uuid4().hex}"

    with st.sidebar:
        st.markdown("### Steam Agent")
        st.caption("NLP 课程项目 · 基础框架")
        mode_labels = {"demo": "离线演示", "deepseek": "DeepSeek 需求理解"}
        mode = st.selectbox(
            "运行模式",
            ["demo", "deepseek"],
            index=0 if settings.mode == "demo" else 1,
            format_func=lambda value: mode_labels[value],
            key="steam_mode",
        )
        if mode == "demo":
            st.caption("规则解析，无需 API Key，无模型网络请求。")
        else:
            st.caption("使用 DeepSeek 理解需求；游戏、评论和价格仍来自本地演示库。")
            st.caption(f"配置模型：{settings.model}")
        st.info("全部游戏、评论与价格均为虚构演示数据，用于验证系统流程。")
        render_profile_controls()

    if mode == "deepseek" and not settings.api_key:
        st.title("Steam 游戏选购助手")
        st.warning("尚未配置 DEEPSEEK_API_KEY。请在项目 .env 中填写，或在左侧选择离线演示。")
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
        st.divider()
        render_requirements(state, effective_requirements)
        st.divider()
        render_profile(profile)

    st.markdown('<div class="eyebrow">STEAM AGENT / PLAY YOUR WAY</div>', unsafe_allow_html=True)
    st.title("找到适合你的下一款游戏")
    st.markdown('<span class="source-badge">本地演示数据 · 可追溯工具流程</span>', unsafe_allow_html=True)
    st.write("说出预算和偏好，再通过对话调整推荐。你确认过的条件会继续保留。")

    submitted = None
    with st.expander("试试这些需求", expanded=not bool(state.history)):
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
            st.caption("例如：150元以内、中文单机、喜欢探索、不想重复刷资源。")
        render_history(state)
        clarification_answer = render_pending_question(state)
        if clarification_answer:
            submitted = clarification_answer
        message = st.chat_input("输入选购需求，或继续修改条件", max_chars=3000)
        if message:
            submitted = message
    with results_column:
        render_results(state.last_result)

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
