# Steam Agent 游戏选购助手

这是 NLP 课程 Project 的初始工程。采用单个主 Agent，连接需求解析、游戏检索、评论证据、价格查询和预算组合工具；通过 SQLite 分别保存当前任务、对话与长期画像。框架的目标是让四名成员共用数据接口、并行开发，并能在每次集成后验证完整流程。

**当前所有游戏、评论、AppID 与价格均为虚构演示数据。** 默认离线运行；DeepSeek 模式只替换需求解析，游戏库与价格仍为演示数据。演示 AppID 不对应 Steam 商品，页面不提供虚假的商店购买链接。该版本没有接入实时 Steam 资料、价格、账户或实际购买操作。

## 快速开始

已安装项目依赖时，可以直接在 VS Code 中打开整个 `Steam agent` 文件夹：

- **在 VS Code 内显示页面：** 按 `F5`，选择“Steam Agent：启动并在 VS Code 中预览”。配置会使用项目 `.venv` 启动 `run.py`，服务就绪后自动打开 VS Code 内置浏览器。按 `Shift+F5` 停止。
- **直接运行一个 Python 文件：** 打开 `run.py`，点击右上角“运行 Python 文件”。启动器会优先使用项目 `.venv`，启动服务并打开默认浏览器；在终端按 `Ctrl+C` 停止。

`run.py` 也支持普通命令 `python run.py`。若默认端口已占用，会自动尝试其他可用端口，以终端打印的地址为准。`--no-browser` 只启动服务；`--port 8503` 可指定端口。F5 需要 Microsoft Python/Python Debugger 扩展。

启动器使用 Streamlit 1.67 的公开 `st.App(...).run()` 接口；首次安装或在其他电脑上运行时，先完成下面的环境安装步骤。

需要 Python 3.10 或更新版本。在项目根目录打开 PowerShell，执行以下命令创建独立虚拟环境并启动项目。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m streamlit run app.py
```

启动后打开终端显示的本地地址，通常为 `http://localhost:8501`。也可以在项目目录执行 `powershell -ExecutionPolicy Bypass -File .\start.ps1`；脚本优先使用 `.venv`，将页面服务绑定到本机地址。

不配置 API Key 即可使用离线演示。依次输入：

1. `预算150元，需要中文和单机，喜欢探索，不想反复刷资源。`
2. `预算改成100元，不要经营类。`
3. `预算改成120元，需要塔防游戏。`

观察需求卡、候选、评论依据、预算组合和工具记录。第二、三轮只修改本轮明确提到的条件，中文、单机等已确认条件继续保留。“新建选购任务”会创建一份新的会话状态。

页面默认使用独立的随机匿名身份隔离任务；刷新或重新打开页面可能创建新的浏览器会话。若需要在新会话中继续使用同一份画像，请按下面的步骤创建可恢复档案。

## 长期画像与恢复码

在侧栏展开“本机档案与恢复”，点击“创建新的可恢复档案”，保存页面显示的随机恢复码。下次打开应用，在“档案恢复码”中粘贴完整代码并点击“使用恢复码”，即可访问同一份长期画像。新会话会创建新的选购任务，旧任务的预算不会自动带入。

恢复码使用随机值生成，数据库只用其派生标识关联画像，不保存原始恢复码。**持有码的人可读取和修改该画像，请妥善保管。** 这是本机档案恢复功能，不是账户登录；当前版本仍不提供公共部署所需的身份验证和访问控制。退出档案后使用新的匿名身份；单纯点击“新建选购任务”则保留当前档案。

对话中的偏好默认只影响本轮；明确表达长期保存意图（例如“记住”）才写入长期画像。可以依次尝试：

```text
记住我喜欢探索
记住我不喜欢重复刷资源
查看我的画像
忘掉我喜欢探索的偏好
清空我的画像
```

长期画像保存喜欢、尽量避免的玩法和已拥有游戏，并在新任务中参与筛选与排序。本轮预算、语言、平台等条件仍独立保存。侧栏“本次需求”展示合并画像后实际生效的条件，“长期画像”展示已持久化的内容；修改本轮条件不会悄悄改写长期画像。

## 意图识别与澄清

系统区分选购推荐、修改本轮条件、查看画像、记住偏好、忘记偏好和清空画像等意图，并判断修改适用于当前任务还是长期画像。画像操作只处理画像，页面不会把旧候选显示为刚刚重新推荐的结果。

对“不想太肝”、多个平台或互相冲突的条件，系统会保存待确认问题。可以点击选项，也可以输入选项名称、序号、“前者 / 后者”继续；支持跳过的问题会显示“跳过这个问题”按钮。问题和明确的条件分别保存，用户补充其他信息后仍可继续回答尚未解决的问题。离线解析覆盖有限的常见表达，复杂表述可选择 DeepSeek 模式。

## 命令行与验证

核心流程只使用 Python 标准库，命令行、测试和评估不依赖 Streamlit，也无需 API Key。

```powershell
.\.venv\Scripts\python.exe cli.py --demo
.\.venv\Scripts\python.exe cli.py --message "预算150元，需要中文和单机，喜欢探索" --message "预算改为100元，不要经营类"
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m evaluation.run
```

`evaluation/dev_cases.json` 是开发场景入口。评估结果用于检查演示流程，不能替代真实玩家的相关性评价。课程计划中的 25 个保留测试场景和至少 3 名真实玩家试用，应在后续开发阶段独立完成。

## 可选：接入 DeepSeek

```powershell
Copy-Item -LiteralPath .env.example -Destination .env
```

在 `.env` 中填写自己的密钥，选择模式：

```dotenv
STEAM_AGENT_MODE=deepseek
DEEPSEEK_API_KEY=填写自己的密钥
DEEPSEEK_MODEL=deepseek-flash
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_TIMEOUT_SECONDS=30
```

重新启动应用。页面左侧也能选择“离线演示”或“DeepSeek 需求理解”。DeepSeek 模式会将本轮输入、需求状态及必要对话上下文发送到配置的 API；请使用自己的密钥，并根据账户可用模型调整 `DEEPSEEK_MODEL`。环境变量优先于 `.env`，路径配置相对于项目目录解析。

API 密钥只从环境或 `.env` 读取，不写入任务数据库。`.env` 已加入 `.gitignore`，提交代码时保留 `.env.example` 即可。模型调用失败时会显示错误，不会伪装为模型成功或静默切换为演示解析。

JSON 输出由模型提供，程序继续校验字段、金额和更新操作。接口格式参照 [DeepSeek JSON 输出文档](https://api-docs.deepseek.com/guides/json_mode/)。

## 代码结构

```text
Steam agent/
├── run.py                    直接运行的网页启动器；VS Code F5 入口
├── .vscode/launch.json       一键启动并打开 VS Code 内置浏览器
├── app.py                    Streamlit 页面、需求卡、结果与工具记录
├── cli.py                    命令行演示与多轮调用
├── agent.py                  单个主 Agent 的执行流程
├── schemas.py                需求、状态、响应和工具结果的数据契约
├── config.py                 环境变量与 .env 配置
├── llm_client.py             离线需求解析与 DeepSeek 调用封装
├── dialogue.py               待确认问题、选项回答与条件冲突处理
├── storage.py                SQLite 会话持久化
├── tools/
│   ├── search.py             候选检索、硬条件过滤与规则排序
│   ├── reviews.py            评论证据查询
│   ├── prices.py             价格快照查询
│   └── budget.py             单款、两款预算组合
├── data/demo_games.json      明确标注的演示数据
├── evaluation/               开发场景与评估入口
├── tests/                    自动测试
├── .env.example              可提交的配置示例
├── requirements.txt
├── start.ps1
└── README.md
```

## 数据与接口约定

`schemas.py` 是模块之间的共同约定，修改字段时需同步相关模块。

| 对象 | 主要内容 |
|---|---|
| `Requirements` | 预算、币种、地区、语言、平台、游玩方式、必要/排除标签、偏好、已拥有游戏 |
| `TaskState` | 用户与任务 ID、需求版本、本轮需求、对话、待确认问题、上一轮结果 |
| `UserProfile` | 用户 ID、长期喜欢与避免标签、已拥有 AppID、版本与更新时间 |
| `PendingQuestion` | 问题标识、提示、带结构化更新的选项、是否允许跳过 |
| `ToolResult` | `success`、`data`、`source`、`queried_at`、`status`、`error` |
| `AgentResponse` | 本轮状态、意图与作用范围、回复、任务与画像、候选、评论依据、预算组合与调用记录 |

金额使用整数分保存与计算，例如人民币 150 元为 `15000`。价格记录保留地区、币种、商品版本和查询时间。预算约束成立前必须有可用价格；未知语言、平台等信息不能被当作满足硬条件。

需求变更采用 `set`、`add`、`remove`、`clear` 操作，程序先校验再应用。未提到的条件保持原值；条件矛盾时向用户确认。长期画像与本轮状态分开保存，只有明确的长期记忆意图才修改画像。“不想太肝”等含义不清的表述需要澄清，问题选项由程序绑定到相应更新。离线模式只覆盖示例与常见中文表达，不代表通用语言理解能力。

主流程先识别意图和作用范围，处理待确认问题与状态更新，再按需执行候选筛选、评论及价格查询、预算计算和结果展示。查看或修改画像时不执行无关的推荐工具。工具由 Python 实际执行；当前采用程序控制流程和规则解释，DeepSeek 模式负责需求理解，尚未实现模型自主选择工具。

## 四人协作入口

| 成员 | 主要文件 | 下一批工作 |
|---|---|---|
| A：Agent 与 NLP | `agent.py`、`llm_client.py`、`dialogue.py`、`schemas.py`、`storage.py` | 改进追问、状态更新、长短期偏好 |
| B：数据与检索 | `tools/search.py`、`tools/reviews.py`、`data/` | 接入真实资料与评论，增加向量检索 |
| C：价格与评估 | `tools/prices.py`、`tools/budget.py`、`evaluation/`、`tests/` | 接入价格数据，完善预算和定量评估 |
| D：前端与体验 | `app.py`、`start.ps1`、`README.md` | 页面体验、用户试用、部署与运行说明 |

建议每次修改先通过自动测试，再用同一组三轮需求联调。接口变动由相关成员共同确认；评估开发集可以用于调参，保留集应在功能冻结后使用。

## 后续真实数据接入

1. 在资料与价格工具中实现真实适配器，先验证 3–5 款游戏的字段、地区和版本，再扩展样本库。保留来源、抓取时间、缺失和失败状态。
2. 评论接入使用 Steam 当前的 [IUserReviewsService/GetAppReviews 文档](https://partner.steamgames.com/doc/webapi/IUserReviewsService)。旧 `/appreviews` 接口已标记弃用。
3. 游戏与评论使用真实 AppID 关联。真实数据与演示数据分开存放，并在页面展示实际来源；历史价格比较须统一地区、币种、商店和版本。
4. 在已有筛选与规则排序上加入语义召回、评论方面观点提取与证据核验，记录改进前后的指标。
5. 扩展画像偏好表达，完成真实用户试用、保留集评估和部署。历史价格、价格提醒及多人需求合并可作为后续扩展。
