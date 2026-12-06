# steam_agent_02 · Steam 游戏选购助手

`steam_agent_02` 合并了 `steam agent_01` 的推荐、记忆与评估功能，以及 `NLP_Project_Steam-Agent-front-end` 的页面、数据适配和试用功能。用户可以用自然语言说明预算和偏好，查看符合条件的游戏、价格快照和评论证据，再继续调整条件。

默认使用 **100 款真实 Steam 游戏和 19,592 条简体中文评论样本**。需求理解可选离线规则或 DeepSeek，两种模式都能使用这份真实目录。价格以 **2026 年 12 月 4 日的 Steam 中国区人民币采集快照**为准。

## 快速开始

从 GitHub 下载这一版时，检出原型分支并进入项目目录。

```powershell
git clone --branch Steam_Agent_prototype https://github.com/Jiyingcs/NLP_Project_Steam-Agent.git
Set-Location .\NLP_Project_Steam-Agent\steam_agent_02
```

在 VS Code 中打开整个 `steam_agent_02` 文件夹。已有 `.venv` 时，可以直接打开 [run.py](run.py) 并点击「运行 Python 文件」，或者按 `F5` 选择「Steam Agent：启动并在 VS Code 中预览」。F5 启动配置需要 Python 和 Python Debugger 扩展。

首次安装或换电脑时，推荐使用 Python 3.12。在项目根目录的 PowerShell 中执行以下命令。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run.py
```

以终端输出的网页地址为准。`run.py --no-browser` 仅启动服务，`run.py --port 8503` 可指定端口。在终端按 `Ctrl+C` 停止。Windows 下也可双击 `start_demo.bat` 启动离线模式。

此分支的项目目录附有可直接读取的 `data/steam_test100.sqlite3`，以及用于重建数据库的四份原始游戏分包。需要重新导入时，在项目根目录运行下列命令。

```powershell
.\.venv\Scripts\python.exe -m tools.test100
```

### 试一轮推荐

1. 在没有长期偏好的新任务中输入「预算150元，请推荐游戏」。当前真实目录中有 **80 款**已记录的中国区价格在这一预算内，结果区展示前五款。
2. 在结果区点击「换一批」，或在对话中输入「换一批」。当前预算、平台、语言和玩法条件继续生效。用「上一批」可返回。
3. 输入「预算改成100元，需要中文和单机」。系统按更新后的条件重新筛选，从第一批开始显示。
4. 在新任务中输入「预算20元，需要中文和单机，平台Mac，需要塔防游戏」。可以查看《王国：两位君主》的 **¥15.20** 采集价、**¥76.00** 原价及评论证据。
5. 输入「查资料：真实100游戏数据集中有多少款游戏和评论？」查看统计和资料来源。

首页「数据集概览」列出真实游戏、真实玩家评论和当前推荐目录数量。默认真实目录加载成功时，这三项分别为 100 款、19,592 条和 100 款。结果区另外显示**本轮符合条件的游戏总数及当前展示范围**。

## 推荐流程

| 阶段 | 当前规则 |
|---|---|
| 理解需求 | 离线规则或 DeepSeek 提取预算、语言、平台、单机或联机、玩法和排除条件。程序校验更新，并将本轮条件与长期画像合并。 |
| 追问与更新 | 条件模糊或冲突时会追问。DeepSeek 重试后仍无法通过结构校验时，Python 会从用户原句应用可确认的条件，把有歧义的部分留待确认。例如先保存 130 元预算，再询问优先 Mac 还是 Linux。 |
| 筛选游戏 | 检查预算、价格地区和币种、语言、平台、游玩方式、必需玩法和排除玩法，并排除已拥有的 AppID。给了预算时，需要有同地区、同币种、带版本和时间的价格记录。 |
| 排序 | 基础分为 10，每命中一个喜欢的标签加 4 分，每命中一个希望避开的标签减 6 分。战斗、美少女游戏和模拟经营有专门的筛选和加分规则。有玩法软偏好且没有玩法硬条件时，候选至少要命中一个软偏好。同分按 AppID 升序。 |
| 分批展示 | 排序后每批展示最多五款。点「换一批」或「上一批」可沿用当前条件浏览，修改条件后会重新筛选。 |
| 价格、评论与预算组合 | 核验当前批次的价格，并按关注点检索评论证据，每款最多两条。已给预算时，程序计算当前批次中买一款或两款的可行组合，并显示总价和剩余预算。 |

候选卡展示匹配理由、价格来源、币种、地区、版本和采集时间，并在有记录时展示原价、降价幅度和免费状态。预算使用整数分计算，例如 150 元对应 `15000`。当前数据覆盖中国区人民币价格，美元预算会触发币种或地区提示。

当你只提供预算时，很多游戏得分相同，首批可能重复出现同一组游戏。结果区的总数和翻页入口可以用来浏览后续候选。代码入口见 [agent.py](agent.py)、[候选检索](tools/search.py) 和 [预算计算](tools/budget.py)。

## 资料问答与自由问答

- **资料问答**支持游戏信息、采集价、玩家评论和数据字段。输入「查资料：」可明确要求使用本地材料。DeepSeek 根据检索到的证据组织回答，结果区「数据集依据」可查看原始摘录。离线模式直接显示摘录。缺少匹配资料时会提示证据不足。
- **DeepSeek 自由问答**处理进入普通对话的提问。结果区会标记「DeepSeek 自由问答」。这一类回复由模型直接生成，本轮选购条件和待确认问题仍可继续使用。

示例包括「查资料：AppID 701160 的采集价和原价是多少？」、「查资料：威尔逊下界有什么用？」和「查资料：demo-800 中最便宜的游戏有哪些？」。

## 对话记忆与恢复码

「本次需求」保存当前任务的预算、平台、语言和玩法条件。「长期画像」保存明确要求长期记住的喜欢与避免标签，以及已经拥有的游戏 AppID。创建新任务时会沿用当前档案的长期偏好，任务条件从新会话开始。单独输入「查看我的画像」或「我的画像是什么」时，会直接读取 SQLite。已有推荐和待确认问题可以继续使用。

```text
记住我喜欢探索
记住我不喜欢重复刷资源
记住我已经拥有 AppID 413150
查看我的画像
忘掉我喜欢探索的偏好
清空我的画像
```

在侧栏「本机档案与恢复」中点击「创建新的可恢复档案」，保存显示的恢复码。重新打开同一实例时，可以在「档案恢复码」中输入完整代码并点击「使用恢复码」。持有恢复码的人可以访问并修改该画像。任务与画像默认存于 `data/steam_agent.sqlite3`，数据库用恢复码派生标识关联画像。

## DeepSeek 配置

离线模式可以直接使用。需要接入 DeepSeek 时，先在项目根目录准备 `.env`。

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

在 `.env` 填入自己的密钥。使用以下配置可在启动时自动选择 DeepSeek 模式。

```dotenv
STEAM_AGENT_MODE=deepseek
STEAM_AGENT_CATALOGUE_SOURCE=packages
DEEPSEEK_API_KEY=填写自己的密钥
DEEPSEEK_MODEL=deepseek-flash
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_TIMEOUT_SECONDS=30
```

重启后也可在网页侧栏切换「离线规则解析」和「DeepSeek 需求理解」。环境变量优先于 `.env`，相对路径以项目目录解析。DeepSeek 模式会发送本轮输入、需求状态和必要对话上下文。资料问答还会发送相关证据摘录。实际密钥保存在本地 `.env` 或服务端环境中。原型分支提供空白密钥配置示例，第一次启动时会在本地创建任务与画像数据库。 [.env.example](.env.example)

## 数据目录

| 配置或路径 | 用途 |
|---|---|
| `STEAM_AGENT_CATALOGUE_SOURCE=packages` | 默认优先读取 `data/steam_test100.sqlite3`。若该库还未导入，则使用旧交付包的三款真实游戏快照及可关联的评论。 |
| `STEAM_AGENT_CATALOGUE_SOURCE=demo` | 默认使用 `data/demo_games.json` 中的虚构演示库。配置 `STEAM_AGENT_DATA_PATH` 可指向外部 JSON 目录。 |
| `data/steam_agent.sqlite3` | 保存任务、对话和画像。可用 `STEAM_AGENT_DB_PATH` 指定其他存放位置。 |
| `Steam项目_第1包_代码文档与备份/`、`Steam项目_第2包_数据与评论/` | 提供旧采集快照、真实评论、模拟样本、项目资料和数据字典。 |

四份真实游戏分包各含 25 款游戏的独立详情和评论，同时附相同的 100 行总索引。导入器按 AppID 关联 `game.json` 和 `reviews.jsonl`，保留评论原文，生成供运行时只读查询的 SQLite 数据库。新包以整数分记录价格，旧包 `price_cny` 使用元。评论取自采集时的简体中文样本。

内部来源标记 `snapshot` 表示真实采集快照，`dataset_demo` 表示数据包模拟样本，`demo` 表示旧版虚构演示样本。旧包的模拟样本可以用 `demo-800`、`demo-3` 或 `v0.1` 指定查询。切换推荐目录后，用「重新推荐」可在当前目录重新运行已有需求。

### 外部目录与试用配置

团队可用 `tools.catalog_adapter` 将外部 CSV 或 Steam 导出目录转换为 JSON。在 PowerShell 中执行以下脚本可校验、切换目录并启动网页。

```powershell
.\deploy\switch_catalog.ps1 -Source "D:\data\steam-export" -Launch
```

持久使用时，在 `.env` 设置 `STEAM_AGENT_CATALOGUE_SOURCE=demo` 和 `STEAM_AGENT_DATA_PATH=data/catalog_live.json`。切回 `packages` 可使用项目内置的真实目录。外部目录评估可以使用 `python run.py evaluate --catalog data/catalog_live.json --source-kind steam_test100_real --cases <场景文件>`，实际 `--source-kind` 以生成的 `.meta.json` 为准。

设置 `STEAM_AGENT_TRIAL_MODE=1` 可显示试用任务，`STEAM_AGENT_FEEDBACK_URL` 可配置 HTTPS 问卷链接。部署步骤见 [部署说明](deploy/DEPLOY.md)。

## 命令行与验证

```powershell
.\.venv\Scripts\python.exe cli.py --demo
.\.venv\Scripts\python.exe cli.py --mode demo --catalogue-source packages --message "预算150元，请推荐游戏" --message "换一批"
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe run.py evaluate
```

`cli.py --demo` 使用离线规则运行三轮预设对话，目录仍由配置决定。要在虚构演示库复现相同对话，可以运行 `cli.py --catalogue-source demo --demo`。全量测试包含 Streamlit 页面测试。

| 校验项目 | 结果 |
|---|---|
| 自动测试 | **184 项通过**，包含真实目录、网页换批、模型校验失败后保存预算和本地画像查询。 |
| 离线开发评估 | **15 个场景、22 轮对话全部通过**。场景默认使用旧演示库，用于复测需求、记忆和预算逻辑。 |
| DeepSeek 百条抽查 | 2026-12-06 在翻页、推荐分流和解析兜底更新前，首次测试为 **84 条合规、13 条不合规、2 条接口失败、1 条受前序失败影响**。 |

百条抽查后，已针对已知问法添加推荐分流回归，并覆盖明确预算、平台追问及中途查询画像的场景。当前待复测的问题包括候选卡数量、真实样本出处与语言口径、缺失玩法标签时的提示，以及部分 AppID 写入指令。百条结果和日后的回归结果应分别记录。

课程计划的 25 个独立保留场景评估和至少 3 名真实玩家试用仍待单独验收。

## 代码结构与协作

| 模块 | 主要文件 |
|---|---|
| 启动与页面 | `run.py`、`app.py`、`.vscode/launch.json`、`start.ps1`、`start_demo.bat` |
| Agent 与对话 | `agent.py`、`llm_client.py`、`dialogue.py`、`schemas.py`、`storage.py` |
| 数据导入与检索 | `tools/test100.py`、`tools/catalogue.py`、`tools/catalog_adapter.py`、`tools/dataset_overview.py`、`tools/search.py`、`tools/reviews.py`、`tools/knowledge.py` |
| 价格、预算与评估 | `tools/prices.py`、`tools/budget.py`、`evaluation/`、`tests/` |
| 配置与部署 | `config.py`、`.env.example`、`requirements.txt`、`deploy/` |

课程分工可以沿用四个入口。成员 A 负责需求、对话和画像，成员 B 负责数据与检索，成员 C 负责价格、预算与评估，成员 D 负责界面、试用与部署。更改模块间字段时，同步检查 [schemas.py](schemas.py) 与调用方。对外发布和试用材料见 [试用组织包](docs/试用组织包.md)。

`Requirements` 表示筛选条件，`TaskState` 持久化任务和待确认问题，`UserProfile` 记录长期偏好。条件更新支持 `set`、`add`、`remove` 和 `clear`。推荐结果由 `AgentResponse` 带回候选、证据和工具调用记录，并通过 `matched_games` 和 `candidate_offset` 提供匹配总数及当前批次起点。
