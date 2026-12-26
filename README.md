# Web & Pwn CTF 自动化作战平台（基于 Cairn + Pi Agent）

面向远程靶机与动态容器题（特化 **Web** 与 **Pwn** 双赛道）的全浏览器一站式 AI 自动化 CTF 解题平台。基于开源项目 [oritera/Cairn](https://github.com/oritera/Cairn)（GNU AGPLv3）深度定制，内置汉化全功能 Web UI、动态 AI 接口与模型切换、Pi Agent 驱动、无头浏览器侦察（`agent-browser`）、Web/Pwn 专属容器镜像及赛后一键 WP / 推理日志打包。

> **免责声明**：本项目仅用于合法授权的 CTF 竞赛（如 CISCN）、安全教学及靶场环境，严禁用于任何未经授权的渗透测试或攻击行为。

---

## 核心特性

- **全中文一站式 Web 作战台**：零 SSH 依赖，建题、启停调度器、切换「抢血档 / 重炮档」、上传附件、看 AI 实时思维链/命令执行、在线预览 Exp 脚本、一键生成 WriteUp 与下载官方提交日志包全部在浏览器内完成。
- **动态 AI 接口与按题选/换模型（Pi Agent）**：
  - 在 Web UI「AI 模型配置」中自由增删任意 OpenAI 兼容中转站 / 官方 API（`Base URL` + `API Key`），支持**一键拉取 `/models` 模型列表**；
  - 新建每道题时可单独指定使用的模型与思考深度（`medium` / `high` / `xhigh` / `off`）；
  - **支持答题中途随时停下并切换其他模型继续解题**，已有事实图谱、附件与容器内脚本全部保留，无需重启调度器。
- **Web + Pwn 特化 Worker 容器镜像（分阶段增量构建）**：
  - **Web 赛道**：`agent-browser`（无头 Chromium，处理 SPA/前端混淆/登录态 Cookie/DOM）、`ffuf`、`dirsearch`、`gobuster`、`sqlmap`、`nuclei`、`katana`、`dalfox`、`git-dumper`、`flask-unsign`、`php`、`java`（`ysoserial`）、`jwt_tool`、高频 CTF 路径字典 `/home/kali/wordlists/ctf_web_fast.txt`。
  - **Pwn 赛道**：`pwntools`、`gdb`（内置 `gef`）、`checksec`、`ROPgadget`、`ropper`、`one_gadget`、`seccomp-tools`、`patchelf`、`LibcSearcher`、`radare2`、`capstone`、`keystone-engine`、`unicorn`、`gcc`/`nasm`。
  - **AI / Crypto 补充**：CPU 版 `torch`、`onnxruntime`、`transformers`、`z3-solver`、`pycryptodome`。
- **完整审计与赛后交付**：
  - Web UI 一键生成标准 Markdown **WriteUp**（自动汇总 Flag、Fact Graph、解题时间线与容器内 `exp.py`/`solve.py`）；
  - Web UI 一键打包下载 `<题名>_logs.tar.gz`（含黑板图谱、调度日志、Pi/Codex 全程 JSONL 推理轨迹与工作区脚本）。

---

## 目录结构

```text
.
├── cairn/                       # 增强版 Cairn 服务端、调度器、PiDriver 与汉化 Web UI
├── docker/
│   ├── Dockerfile.server        # Cairn 服务端镜像（可选）
│   ├── Dockerfile.worker        # 阶段 1：CISCN 基础工具层
│   ├── Dockerfile.worker.browser# 阶段 2：增量叠加 agent-browser 无头 Chrome
│   └── Dockerfile.worker.webpwn # 阶段 3：增量特化 Web + Pwn 工具与字典
├── configs/
│   ├── ciscn_rules.txt          # 赛场纪律、Web 浏览器两段式流水线、Web/Pwn 极速策略
│   ├── .env.example             # 环境变量模板
│   ├── dispatch.fast.example.yaml   # 抢血档配置模板
│   ├── dispatch.heavy.example.yaml  # 重炮档配置模板
│   └── ai_profiles.example.json     # 动态 AI 接口配置模板
└── scripts/
    ├── run_dispatch.sh          # 调度器启动脚本（fast / heavy）
    ├── export_logs.sh           # 一键打包某题推理日志与 Exp
    ├── test_kimi_concurrency.py # 8 路异步并发压测与 TTFT/429 检测脚本
    └── systemd/                 # cairn-server 与 cairn-dispatcher 常驻服务模板
```

---

## 快速部署（Kali Linux / Ubuntu）

### 1. 拉取基础镜像并分层构建 Worker 镜像
```bash
docker pull --platform=linux/amd64 ghcr.io/oritera/cairn-worker-container:latest

# 阶段 1：基础工具层
docker build --network=host -f docker/Dockerfile.worker -t cairn-worker-ciscn:latest .
docker tag cairn-worker-ciscn:latest cairn-worker-ciscn:pre-browser

# 阶段 2：增量安装 agent-browser 无头浏览器
docker build --network=host -f docker/Dockerfile.worker.browser -t cairn-worker-ciscn:latest .
docker tag cairn-worker-ciscn:latest cairn-worker-ciscn:pre-webpwn

# 阶段 3：增量特化 Web + Pwn 工具集
docker build --network=host -f docker/Dockerfile.worker.webpwn -t cairn-worker-ciscn:latest .
```

### 2. 安装 Cairn 主机端环境
```bash
# 安装 uv 并同步依赖
curl -LsSf https://astral.sh/uv/install.sh | sh
cd cairn && uv sync --frozen
uv run --group dev pytest -q
```

### 3. 准备配置文件（切勿提交含真实 Key 的文件）
```bash
cp configs/.env.example configs/.env
cp configs/dispatch.fast.example.yaml configs/dispatch.fast.yaml
cp configs/dispatch.heavy.example.yaml configs/dispatch.heavy.yaml
cp configs/ai_profiles.example.json configs/ai_profiles.json
chmod 600 configs/.env configs/dispatch.*.yaml configs/ai_profiles.json
ln -sf "$(pwd)/configs/dispatch.fast.yaml" configs/active_dispatch.yaml
```
编辑 `configs/dispatch.fast.yaml`、`configs/dispatch.heavy.yaml` 填入默认模型与 API Key（之后也可全部在 Web UI「AI 模型配置」中动态新增与切换）。

### 4. 启动服务与访问 Web UI
- 参考 `scripts/systemd/` 安装 `cairn-server.service` 与 `cairn-dispatcher.service` 并启用，或手动启动：
  ```bash
  uv run --project cairn cairn serve --host 0.0.0.0 --port 8090 --db-path ./data/cairn.db
  CAIRN_UPLOADS_DIR=$(pwd)/uploads CAIRN_CISCN_ROOT=$(pwd) uv run --project cairn cairn dispatch --config configs/active_dispatch.yaml
  ```
- 浏览器访问：`http://<HOST_IP>:8090`

---

## 抢血档 vs 重炮档说明

| 维度 | 抢血档 (`dispatch.fast.yaml`) | 重炮攻坚档 (`dispatch.heavy.yaml`) |
| :--- | :--- | :--- |
| **默认思考深度 (`PI_THINKING`)** | `medium`（快思考、低延迟） | `xhigh`（极限深度推理） |
| **单题最大并发 Worker** | `2`（轻负载，适合多题并行） | `4`（多路径并发探索） |
| **每轮最多拆分探索意图** | `2` 个方向 | `3` 个方向 |
| **单步超时 (`bootstrap` / `explore`)** | `180s`（快速试错、不死磕） | `480s`（允许深度调试、GDB/多步链验证） |
| **适用题型** | 常规/简单 Web 题抢一血 | 复杂 Pwn 题、多层组合链 Web 攻坚 |

> **灵活混搭**：配合 Web UI 的「按题选择思考深度」，即使全局跑在抢血档，也可以在建 Pwn 题时单独把该题的思考深度选为 `xhigh` 并指定强推理模型！

---

## 许可证

本项目基于 [oritera/Cairn](https://github.com/oritera/Cairn) 构建，遵循 **GNU AGPLv3** 协议（详见 [LICENSE](LICENSE)）。
