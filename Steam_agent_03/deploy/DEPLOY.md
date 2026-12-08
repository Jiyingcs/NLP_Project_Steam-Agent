# 部署 Steam_agent_03

## 本机试用

在 VS Code 中打开项目运行 `run.py`，或使用 `start_demo.bat` 启动离线模式。在 `.env` 中设置 `STEAM_AGENT_MODE=deepseek` 并填入密钥，也可以从网页侧栏切换模型。默认推荐目录合并新 500 游戏分包和原 100 游戏 SQLite 数据库。

公开试用前，把 `STEAM_AGENT_TRIAL_MODE` 设为 `1`，并按需设置 `STEAM_AGENT_FEEDBACK_URL`。反馈链接需要 HTTPS。

## Bash 与容器

从项目根目录执行：

```bash
python3 -m pip install -r requirements.txt
bash deploy/start.sh
```

默认端口 8501，环境变量 `PORT` 可覆盖。部署入口默认监听容器或服务器的所有接口，`STEAM_AGENT_BIND_ADDRESS=127.0.0.1` 可限制为本机。启用 DeepSeek 时由服务端环境或实例的私有 `.env` 提供 `DEEPSEEK_API_KEY`。

```bash
docker build -f deploy/Dockerfile -t steam-agent .
docker run --rm -p 8501:8501 -v steam-agent-memory:/memory \
  -e STEAM_AGENT_DB_PATH=/memory/steam_agent.sqlite3 steam-agent
```

容器发布保留真实目录和旧数据包。用独立持久卷存储服务器的任务与画像。

## 生成运行副本

```bash
bash deploy/sync_release.sh /path/to/new-release
```

选择尚未存在的输出目录。生成的副本包含运行代码、评估入口及数据库资料，使用新的任务和画像数据库。启动命令是 `bash deploy/start.sh`。生产密钥通过服务端注入。
