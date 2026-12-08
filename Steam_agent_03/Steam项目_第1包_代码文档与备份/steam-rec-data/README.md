# Steam 推荐系统 · 数据采集层

## 2026-11-30：新官方玩家评论采集器

Steam 文档已将旧 `/appreviews` 标为弃用，替代接口是
`https://api.steampowered.com/IUserReviewsService/GetAppReviews/v1/`，无需 API key。
文档：https://partner.steamgames.com/doc/webapi/IUserReviewsService

本项目新增独立采集器（仅依赖 Python 标准库）：

```powershell
./collect-reviews.ps1 -AppId 570 -Language schinese -Pages 2
# 或使用自己的 Python：
python collect_reviews.py --appid 570 --language schinese --pages 2
```

实测 Dota 2 两页共 200 条真实中文评论，保存在 `data/player-reviews/570-schinese/`。
SQLite 保存原始正文及分页断点，CSV 用于查看，summary.json 保存采集条件。
相同命令再次执行会从断点继续，每页最多 100 条，按最新评论排序；不会自动刷新已采过的评论。
采用低速请求、有限重试与退避、评论 ID 去重、逐页事务保存；异常不会伪装为采集完成。
CSV 对可能被表格软件当公式的文本做了转义，SQLite 保留原文。时间字段为 Unix 秒。
不保存作者 SteamID，仅保留评论内容及与分析相关的游玩时长等字段。

本次验证：3 项新增回归测试通过。命令为 `python -m unittest discover -s tests -p test_review_collector.py -v`。
此采集器独立于旧 `run.py crawl`；旧主流程尚未迁移，评论也尚未合并到其 Parquet 输出。
旧文档中评论接口不可用的记录属于 11 月 20 日旧接口测试，不代表新接口的当前状态。

## 本次修订与本机运行

Windows 本机可运行 `./start.ps1 demo --n 800`。启动脚本优先使用项目虚拟环境，
本次验证使用 Codex 自带 Python 3.12，并在项目 `.deps` 中安装缺失依赖。
迁移到其他机器时，建议创建 `.venv` 后执行 `python -m pip install requests pandas pyarrow`。

演示输出现在位于 `data/demo-800/`，缓存位于 `.cache/demo-800/`；改变 `--n`
会使用独立目录。原包的 `data/v0.1/` 是历史模拟数据，不能当真实采集交付。
正式采集默认输出到 `data/v0.2/`，不会使用原包模拟名单；`config/smoke.json` 是本次小规模联网验证配置。

已修复画像覆盖率分母、空字符串填充率、Agent 导入、搜索标签传递、字符串年龄、
采样数量上限、评论游标编码及去重、详情失败重试；导出只读取当前抽样名单。
搜索标签没有票数时按等权值 1 传递，不代表真实用户投票数。贝叶斯先验按评论精度分组。
`doctor` 有任何源失败时退出码为 1，降级采集是否可用还需结合具体源判断。

回归测试：将项目根目录、`src` 和本机 `.deps` 加入 `PYTHONPATH`，运行
`python -m unittest discover -s tests -v`。Agent 宿主也需要可导入 `src/steamdata`。

仍未实现推荐排序、前端和多日快照刷新；不应将单次采集结果当推荐系统上线验收。

> 负责：游戏数据抓取 → 清洗 → 交付（CSV + Parquet）
> 不负责：推荐排序、权重调优（由分析同学在交付数据上做）

---

## 一分钟跑通（离线，不联网）

```bash
uv run python run.py demo --n 800
```

跑完在 `data/demo-800/` 下得到游戏及用户侧表的 CSV + Parquet，以及一份数据质量报告。
**这是给下游同学"先按格式写代码"用的占位数据**，字段和真实数据完全一致。

---

## 真实抓取（联网）

```bash
# 0. 先探测哪些数据源可用（必做，见下方"网络现实"）
uv run python run.py doctor

# 1. 建候选池（商店搜索翻页，约 1.2 请求/秒）
uv run python run.py pool --pages 40

# 2. 补详情，拿到评论数/标签/类型 —— 抽样必须依赖这一步
uv run python run.py enrich --limit 4000

# 3. 分层抽样 → data/v0.1/sample_list.csv
uv run python run.py sample

# 4. 抓正式数据（可断点续抓，中断了直接重跑）
uv run python run.py crawl

# 5. 导出 + 质量报告
uv run python run.py export
uv run python run.py report

# 6. 用户侧：读游戏库 → 构建画像（不需要网络，读本机 Steam）
uv run python run.py library
uv run python run.py profile
```

每一步都可重复执行，已完成的不会重抓（状态记在 `.cache/state.sqlite`，原始记录缓存在 `.cache/raw/{appid}.json`）。

---

## 网络现实（重要，实测结论）

2026-11 在中国大陆网络实测：

| 数据源 | 状态 | 说明 |
|---|---|---|
| `store.steampowered.com/api/appdetails` | ✅ 可用 | 商店详情、价格、标签、`recommendations.total`（评论总数） |
| `store.steampowered.com/search/results?json=1` | ✅ 可用 | 可深翻页，顺带返回 `data-ds-tagids` |
| `store.steampowered.com/tagdata/populartags` | ✅ 可用 | 标签字典（tagid + 名称） |
| `store.steampowered.com/appreviews/{id}` | ❌ 失败 | 返回商店首页 HTML（HTTP 200 但不是 JSON） |
| `steamspy.com/api.php` | ❌ 403 | Cloudflare 拦截 |
| `api.steampowered.com`（GetAppList / CCU） | ❌ TCP 超时 | 整域名不通 |

**另外**：连续请求数十次后，整个 `store.steampowered.com` 开始超时——
说明有 IP 级限流。所以 `qps` 默认只给 1.2，不要调高。

### 应对方式（代码里已经做了）

- 名单：默认走**商店搜索翻页**，官方 GetAppList 只作备用
- 抽样用的"评论数"：走 `appdetails` 的 `recommendations.total`，**不依赖评论接口**
- **评论聚合数据分三级降级**（见下节），没有海外服务器也能出数据
- SteamSpy 不通时：`owners_*` 置空，中位时长改用评论里的 `playtime_forever` 估算

### 评论数据的三级降级（关键设计）

不能假设用户有海外服务器。所以 `Sources.review_aggregates()` 按可用性依次尝试，
并且**如实标注拿到的精度**：

| 尝试顺序 | 来源 | `review_agg_level` | 拿到什么 |
|---|---|---|---|
| 1 | `appreviews` JSON | `exact` | 精确好评/差评数 + 近 30 天口径 |
| 2 | 商店页 schema.org 微数据 | `aggregate` | 百分比 + 总数，可反推正负比 |
| 3 | 商店页评价等级 | `grade` | "特别好评"这类离散等级 + 总数 |
| 4 | `appdetails.recommendations` | `total` | 只有评论总数，没有好评率 |

每行都带 `review_agg_level` / `review_agg_source` / `review_ratio_estimated`，
质量报告里会汇总各级占比。**下游必须按 level 分层处理**，不能把估算值和精确值混算。

> 也就是说：**网络差只会让精度下降，不会让整条链路失效**。评论正文（做
> 方面级观点抽取用的）目前只能走 JSON 接口，那部分需要换网络环境补抓，但
> 抽样、档案、热度、质量分（降级版）全都能出。

`doctor` 会把上表逐项打出来，`dispatch()` 里的 `advice` 会根据失败项给出降级建议。

### 网络排查（按成本从低到高，30 分钟能测完）

```bash
# 0. 基线：直连
uv run python run.py doctor

# 1. 换手机热点，再跑一次（判断是不是本条宽带的问题）

# 2. 如果有现成代理，A/B 对比
uv run python run.py doctor --proxy http://127.0.0.1:7890
```

看 `doctor` 输出的这三点，判断病因完全不同：

| 症状 | 病因 | 换出口 IP 有用吗 |
|---|---|---|
| `URLError: 10060` 超时 | 网络层不通 | ✅ 有用 |
| `HTTP 403` | Cloudflare 按指纹/地区拒 | 🔸 可能 |
| `HTTP 200 text/html`（域名通、但给的是首页） | 边缘节点把 API 路由接管了 | ✅ 大概率有用 |

**关于 Steam 加速器**：多数客户端加速器只接管**游戏进程**流量（登录/匹配/下载），
用进程注入或分流规则实现，python 脚本发出 HTTPS 请求通常吃不到。
除非它有 TUN / 虚拟网卡 / 全局模式，否则开了 `doctor` 结果不会有任何变化。

---

## 用户游戏库（第二类数据源）

推荐系统要"匹配用户"，就得知道用户玩什么。这条路**完全不需要网络**：

| 优先级 | 来源 | 要求 |
|---|---|---|
| P0 | 本地 `localconfig.vdf` | Steam 客户端已登录过；Windows 注册表自动定位 |
| P1 | Steam Web API | 需要 API key + 资料「游戏详情」设为公开 + `api.steampowered.com` 可达 |
| P2 | 手动勾选标签 | 前两者都不可用时的一次性问卷兜底 |

```bash
uv run python run.py library                    # 自动找本机 Steam
uv run python run.py library --vdf <path>       # 指定 localconfig.vdf
uv run python run.py library --api-key X --steamid 7656...   # 走官方接口
uv run python run.py profile                    # 生成画像
```

**隐私**：本地读取只读本机文件、不联网。产品化时必须在读取前取得用户明确同意，
并且画像应当本地计算、只上传向量不上传游戏库。

画像的三处校正（相对时长 / 票数分摊 / IDF）见 `docs/数据字典.md` 第 9 节。
输出必带 `coverage` 和 `confidence`——**置信度低于 0.3 时下游不该用这个画像**，
应退回全局多样 + 冷启动。

---

## Agent 模式

`agent/tools.py` 提供 7 个 function-calling 工具，`agent/prompt.md` 是系统提示词。

设计原则：**Agent 只做决策，不做搬运**。
- 决策：抓多少页、每个游戏抓多深、某源挂了怎么降级、报告怎么写
- 搬运：全部由确定性代码执行，零 token、可复现

不要用 LLM 逐条解析 API 返回的 JSON 字段——那会让 800 个游戏跑成几小时，且不可复现。

---

## 目录

```
config/default.json        所有可调参数（配额、限速、过滤开关）
src/steamdata/
  config.py                配置加载
  http.py                  限速 + 重试退避 + 磁盘缓存 + 断点续抓状态
  sources.py               4 个数据源的封装 + doctor 自检
  storepage.py             商店页 HTML 兜底解析（评价等级/百分比）
  library.py               用户游戏库：本地 VDF / Web API / 手动
  profile.py               用户画像：三处校正的标签向量
  build.py                 原始响应 → 表行的字段映射（对外的契约面）
  clean.py                 标签归一 / 好评率平滑 / 刷评可疑度 / 日期解析
  sample.py                硬过滤 + 两级分层抽样 + 配额校验
  export.py                CSV + Parquet 双份导出
  report.py                数据质量报告
  pipeline.py              CLI 编排
  demo.py                  合成数据（离线验证格式）
agent/
  tools.py                 function-calling 定义 + dispatch
  prompt.md                Agent 系统提示词
docs/
  数据字典.md               字段定义、口径、缺失值语义（下游必读）
data/v0.1/                 交付物
```

---

## 交付格式

每张表同时给 `{table}.csv` 和 `{table}.parquet`：

- **CSV**：UTF-8 with BOM，Excel 直接打开不乱码；NULL 写成空字符串
- **Parquet**：dtype 完整保留（`Int64` / `boolean` / `string`），给 pandas / polars / duckdb

列顺序、dtype 由 `src/steamdata/schemas.py` 统一，两边完全一致。

---

## 已知偏差（写进报告，也写在这里）

1. 长尾游戏被人为放大到约 45%（评论数 < 200），**不能用来推断全站热度分布**
2. `reviews` 表是抽样，好评率以 `game_stats` 的汇总字段为准
3. SteamSpy 的 `owners` 是区间估算，误差可达数倍
4. 中文区 ≠ 全球，`reviews.language` 要单独统计
5. 趋势必须靠 `review_snapshot` 多日累积，单日快照算不出来
