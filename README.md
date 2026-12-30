<div align="center">

<img src="docs/assets/hero_banner.svg" alt="Cairn CTF Workbench Banner" width="100%"/>

<br/>

[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?style=for-the-badge&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Docker](https://img.shields.io/badge/Docker-Isolated%20Sandboxes-2496ED?style=for-the-badge&logo=docker&logoColor=white)](https://www.docker.com/)
[![CTF Tracks](https://img.shields.io/badge/Tracks-Web%20%7C%20Pwn%20%7C%20Crypto%20%7C%20Rev%20%7C%20Misc%20%7C%20AI-6366F1?style=for-the-badge)](#-六大赛道开箱即用工具矩阵)
[![Unit Tests](https://img.shields.io/badge/Unit%20Tests-103%20Passed-10B981?style=for-the-badge&logo=pytest&logoColor=white)](cairn/tests/)
[![E2E QA](https://img.shields.io/badge/Chromium%20E2E-16%2F16%20Verified-0EA5E9?style=for-the-badge&logo=googlechrome&logoColor=white)](#-并发性能数据与工程验收指标)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPLv3-F59E0B?style=for-the-badge)](LICENSE)

<p align="center">
  <b>面向全赛道（Web / Pwn / Crypto / Reverse / Misc / AI）的新一代高并发人机协同 CTF 自动化作战平台</b><br/>
  基于 <a href="https://github.com/oritera/Cairn">oritera/Cairn</a>（Fact-Graph 探索协议）深度工程重构，集成 <b>Fair-Share 高并发公平调度</b>、<b>双层 AI 决策大脑自动调参</b>、<b>一屏免滚暗黑总控台</b>、<b>每题独立容器隔离</b> 与 <b>WriteUp + 原始 .jsonl 一键交付</b>。
</p>

<p align="center">
  <a href="#-为什么选择-cairn-ctf">核心对比</a> •
  <a href="#-实战界面一览">界面预览</a> •
  <a href="#-系统架构与多题隔离拓扑">系统架构</a> •
  <a href="#-双层智能解谜与零-token-空耗闭环">协同闭环</a> •
  <a href="#-并发性能数据与工程验收指标">性能数据</a> •
  <a href="#-六大赛道开箱即用工具矩阵">赛道工具链</a> •
  <a href="#-5-分钟快速部署">快速部署</a>
</p>

</div>

> [!IMPORTANT]
> **合规与授权声明**：本项目仅用于合法授权的 CTF 竞赛、攻防演练与安全研究。系统默认强制开启 **「🔒 纯手动安全模式」**，后端 API 物理拦截一切针对竞赛平台的自动化请求（返回 HTTP `403`）；使用可选平台拉题功能前，请务必确认符合对应赛事主办方规则。

---

## 🎯 为什么选择 Cairn CTF？

在真实 CTF 赛场上（如 CISCN、强网杯、XCTF 等），普通单 Agent 脚本往往面临**“多题一开就排队”、“共用浏览器/终端互相抢占”、“出 Flag 或靶机过期仍死循环烧 Token”、“赛后整理 WriteUp 和 AI 会话日志极其痛苦”**四大痛点。

Cairn CTF 从底层调度器到前端作战台全面重构，提供工程级解决方案：

| 核心维度 | 传统单 Agent / 手工脚本 | 🚀 Cairn CTF Workbench |
| :--- | :--- | :--- |
| **多题并发调度** | 串行或单题占满 Worker 池，第 2 题开始排队饿死 | **两阶段 Fair-Share 公平调度**（64 线程池 + 优先级），保障所有活跃赛题秒拿首路开跑 |
| **多题环境隔离** | 多任务共享宿主机 Shell / 单浏览器实例，极易串台冲突 | **1 Challenge = 1 Docker 容器**，独立 Bash、独立无头 `agent-browser`、独立工作区 |
| **模型架构与调参** | 单一模型一刀切，需要手动配「轻/重档位」和思考深度 | **双层分离（强推理大脑 + 高速执行层）**，创建题目自动识赛道/判难度/调并发，支持中途热切模型 |
| **Token 成本保护** | 靶机过期或假 Flag 死循环空转，烧光额度不自知 | **出 Flag 秒停容器 + `[NEED_HUMAN]` 主动挂起弹窗**，更换新靶机地址/补传附件后原进度续跑 |
| **赛场观战与操作** | 多页面来回切换、满屏滚动日志，多题出 Flag 容易看漏 | **一屏免滚暗黑总控台 (`100vh`)**，左侧赛事管理 + 上栏局部滚动 Flag 战报 + 下栏状态矩阵 |
| **人机协同调试** | 手动拷 Cookie、SSH 翻容器 ID 排障效率极低 | 内置侧栏 **🌐 共享浏览器（noVNC + CDP）** 与 **💻 离线 `xterm.js` 容器 PTY 终端** |
| **赛后合规交付** | 手写 WP、翻容器捞聊天记录耗时费力 | 确认 Flag 正确后 **AI 按赛事模板自动写 WP**，单题/整场一键打包 **WriteUp (`.md`) + 原始 `.jsonl` + Exp** |
| **硬件弹性迁移** | 并发数写死配置文件，换机器要改 YAML 重启服务 | Web 界面 **3 个并发滑块秒级热生效** + 实时 CPU/RAM 峰值估算与红/黄/绿负载预警 |

---

## 🖥️ 实战界面一览

### 1. 一屏免滚暗黑战术总控台（Single-Screen Tactical Cockpit）

零外层滚轮、零来回切屏：左侧常驻多赛事切换与进度条，上半区固定 **🚩 局部滚动 Flag 战报栏**（多题同时出 Flag 逐排置顶、声效提醒、一键复制、`✅ 正确(写WP)` / `❌ 错误驳回`），下半区 **🧩 六大赛道赛题矩阵** 一眼掌握全局状态。

<div align="center">
  <img src="docs/assets/preview_cockpit.png" alt="Cairn CTF 一屏暗黑战术总控台" width="100%"/>
</div>

### 2. 节点式事实推理图谱（Interactive Fact-Graph View）

点击任意赛题卡片直接进入基于 `Cytoscape.js` 的暗黑节点图谱：清晰呈现 `Origin → 中间已验证事实 (f001…f00N) → Exploit → Goal` 的完整血缘路径，支持 **时间线逐步回放**、**人工注入提示 / 手动声明与归结意图**、**在线预览容器 Exp 代码**、**中途热切换模型** 以及 **一键下载原始 `.jsonl` 会话文件**。

<div align="center">
  <img src="docs/assets/preview_graph.png" alt="Cytoscape 节点式事实推理图谱" width="100%"/>
</div>

### 3. 统一四分类设置中心（AI 双层大脑 + 动态并发硬件评估）

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/assets/preview_settings_ai.png" alt="AI 双层大脑与模型接口中心" width="100%"/><br/>
      <b>🧠 双层 AI 模型与接口中心</b><br/>
      <sub>支持任意 OpenAI / Anthropic / Gemini 兼容中转与官方接口 · 一键双路竞速拉取模型列表并可视化展示标签</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/assets/preview_settings_perf.png" alt="多线程并发滑块与宿主机硬件评估" width="100%"/><br/>
      <b>⚡ 多线程并发滑块 &amp; 宿主机硬件评估</b><br/>
      <sub>实时读取宿主机 CPU / RAM 与容器数 · 拖动滑块无需重启即刻热生效 · 支持 8GB 虚拟机到 64GB 服务器无缝迁移</sub>
    </td>
  </tr>
</table>

---

## 🏗️ 系统架构与多题隔离拓扑

<div align="center">
  <img src="docs/assets/architecture_topology.svg" alt="Cairn CTF 四层作战架构与容器隔离拓扑" width="100%"/>
</div>

<details>
<summary><b>📐 展开查看核心模块交互流程图（Mermaid 实时渲染）</b></summary>

```mermaid
flowchart TB
    subgraph UI["① 人机协同指挥层 (Web UI :8090)"]
        Cockpit["一屏免滚总控台<br/>多赛事 · Flag 战报 · 状态矩阵"]
        Graph["Cytoscape 节点推理图谱<br/>事实血缘 · 回放 · 中途切模型"]
        Coop["侧栏人机协同抽屉<br/>noVNC 共享浏览器 :6080 · xterm.js PTY"]
    end

    subgraph Core["② FastAPI 控制面 & 高并发 Fair-Share 调度引擎"]
        API["REST / WebSocket API<br/>ciscn.py · workbench.py · terminal.py"]
        DB[("SQLite WAL<br/>busy_timeout=30000")]
        Brain["🧠 决策层大脑 (Decision Brain)<br/>自动识赛道/调参 · Reason 规划 · AI 写 WP"]
        Sched["⚡ Fair-Share 调度器 (64 线程池)<br/>Pass-1 首路保障 → Pass-2 弹性满载<br/>runtime_limits.json 热重载"]
        Guard["🔒 三档合规守卫<br/>manual (403) / semi_auto / full_auto"]
    end

    subgraph Sandbox["③ 容器级多题隔离执行池 (1 Challenge = 1 Docker Container)"]
        C1["🐳 cairn-dispatch-proj_001 (WEB)<br/>独立 Bash · 独立 agent-browser · Pi Agent"]
        C2["🐳 cairn-dispatch-proj_002 (PWN)<br/>独立 gdb/pwntools · 挂载 attachments/"]
        CN["🐳 cairn-dispatch-proj_00N (CRYPTO/REV/AI)<br/>独立 PyTorch/Z3 · /tmp/cairn-pi/<hash>/sessions"]
    end

    Cockpit & Graph & Coop <--> API
    API <--> DB
    API <--> Brain
    API --> Guard
    Sched <--> DB
    Sched --> Brain
    Sched ==> C1 & C2 & CN
    C1 & C2 & CN -.->|"Flag Hook / [NEED_HUMAN] Hook"| API
```

</details>

### 并发稳定性底层四大加固
1. **SQLite 并发防锁死**（[db.py](cairn/src/cairn/server/db.py)）：启用 WAL 模式、`timeout=30.0`、`PRAGMA busy_timeout=30000`、`PRAGMA synchronous=NORMAL`，高并发写入零 `database is locked`。
2. **PiDriver 模型隔离**（[pi.py](cairn/src/cairn/dispatcher/workers/adapters/pi.py)）：按 `(PI_BASE_URL, PI_PROVIDER_API, PI_MODEL)` 的 8 位 SHA-256 哈希隔离容器内 `/tmp/cairn-pi/<worker>-<hash>/`，彻底杜绝双层模型并发互相覆盖 `models.json`。
3. **60 秒健康检查 TTL 缓存**（[common.py](cairn/src/cairn/dispatcher/tasks/common.py)）：消除每次派单前的重复外部 HTTP 探活阻塞。
4. **抗抖动代理/直连双路模型拉取**（[ciscn.py](cairn/src/cairn/server/routers/ciscn.py)）：自动感知本地代理（如 `7897/7890/10809`）与直连双路并发竞速并带瞬断重试；内网/靶机/localhost 强制直连绝不走代理。

---

## 🔄 双层智能解谜与零 Token 空耗闭环

<div align="center">
  <img src="docs/assets/dual_layer_loop.svg" alt="双层模型协同解谜与零 Token 空耗闭环" width="100%"/>
</div>

<details>
<summary><b>🧬 展开查看端到端时序图（Mermaid Sequence Diagram）</b></summary>

```mermaid
sequenceDiagram
    autonumber
    actor Player as 选手 (Human)
    participant UI as 一屏总控台 / 图谱
    participant Brain as 🧠 决策大脑 (Auto-Tune / Reason / WP)
    participant Exec as ⚡ 隔离容器执行层 (Pi Agent)

    Player->>UI: 新建题目（填靶机/上传附件）
    UI->>Brain: POST /ciscn/projects/{id}/auto-tune
    Brain-->>UI: <5ms 规则预标注 + LLM 精调（赛道/思考深度/并发路数）
    Brain->>Exec: Fair-Share 派发多路探索任务（注入赛道策略 + Flag 正则）

    alt 遇到靶机过期 / 验证码 / 缺失 libc
        Exec->>UI: 输出 [NEED_HUMAN] → 自动暂停容器（零 Token 消耗）
        UI-->>Player: 声效 + 人工协助弹窗（说明卡点与所需信息）
        Player->>UI: 粘贴新靶机地址 / 补传附件并点击「提交并恢复 AI」
        UI->>Exec: 更新 origin + 注入人工提示 → 满血原进度续跑
    end

    Exec->>UI: 验证提取候选 Flag → 触发 Flag Hook 自动暂停容器
    UI-->>Player: Flag 战报栏置顶闪烁 + 声效提醒 + 一键复制

    alt 选手提交平台提示 Flag 错误
        Player->>UI: 点击「❌ 错误」并可选填线索
        UI->>Exec: 拉黑假 Flag + 注入纠偏提示 → 立即恢复解题
    else 选手提交平台通过 (AK)
        Player->>UI: 点击「✅ 正确(写WP)」
        UI->>Brain: 按当前赛事自定义模板异步撰写完整 WriteUp
        Brain-->>Player: 随时一键下载 WriteUp (.md) + 原始会话 (.jsonl) + 整场归档 (.tar.gz)
    end
```

</details>

---

## 📊 并发性能数据与工程验收指标

<div align="center">
  <img src="docs/assets/concurrency_benchmark.svg" alt="Fair-Share 并发调度吞吐对比与宿主机扩容曲线" width="100%"/>
</div>

### 宿主机硬件弹性扩容参考表

后端内置实时内存模型 `est_ram_gb = 1.10 + 0.35 × active_projects + 0.12 × workers`（基于 Docker 写时复制 COW 镜像层共享 + I/O 密集型 Agent 子进程实测），拖动设置中心的 3 个滑块即可实时评估并秒级热生效：

| 宿主机规格 | 推荐同时运行赛题 (`max_running_projects`) | 推荐单题并发 (`max_project_workers`) | 推荐全局总并发 (`max_workers`) | 预计峰值内存占用 | 适用场景 |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **8 GB / 2~4 vCPU（本地 Kali VM）** | `4` 题 | `2` 路 | `8` 路 | `~3.5 GB` | 单人练题 / 轻量线上初赛 |
| **16 GB / 4~8 vCPU（高性能工作站）** | `8` 题 | `2~3` 路 | `16` 路 | `~5.8 GB` | 个人主力打比赛 / 多赛道并进 |
| **32 GB / 8~16 vCPU（战队云服务器）** | `18` 题 | `2~4` 路 | `36` 路 | `~11.7 GB` | CISCN / 强网杯全赛道高并发抢血 |
| **64 GB / 16~32 vCPU（赛场战备节点）** | `30` 题 | `2~4` 路 | `64` 路 | `~19.3 GB` | 战队多赛事全自动饱和攻坚 |

### 工程质量与自动化验收实测数据

| 验收维度 | 测试项 / 覆盖范围 | 实测结果 |
| :--- | :--- | :---: |
| **Pytest 单元测试套件** | 调度器 Fair-Share、SQLite 迁移、PiDriver 隔离、合规 403 锁、Flag 闭环、模板 WP、`.jsonl` 导出、模型拉取与删除清理 | **103 / 103 Passed** |
| **真实 Chromium 端到端 QA** | `1366×768` 零滚轮校验、双线上接口实拉模型、下拉回显、并发滑块、赛事 CRUD、自动调参、图谱回放/切模型、Flag 驳回与 AK、`[NEED_HUMAN]`、noVNC + `xterm.js` PTY | **16 / 16 Passed** |
| **运行时异常监控** | 完整 16 阶段真实浏览器交互全程捕获未处理异常与意外服务端错误 | **0 JS Errors · 0 HTTP 5xx** |
| **原始会话导出实测** | 容器内真实 Pi Agent 多轮解题会话提取 + RFC 5987 中文文件名响应头校验 | **979 行 / 4.32 MB 合法 JSONL** |

---

## 🛠️ 六大赛道开箱即用工具矩阵

每个赛题容器基于分层构建的强化镜像 `cairn-worker-ciscn:latest`，并自动注入对应赛道策略指引（[configs/tracks/](configs/tracks/)）：

| 赛道 | 预装核心工具链 | 自动化策略特性 |
| :---: | :--- | :--- |
| **🌐 Web** | `agent-browser` (Chromium 无头浏览器), `httpx`, `requests`, `beautifulsoup4`, `sqlmap`, `ffuf`, `curl` | **两段式流水线**：先用独立容器内无头浏览器扒取 SPA/JS 签名/Cookie，立即关闭释放内存转 Python/ffuf/sqlmap 高速利用 |
| **💥 Pwn** | `pwntools`, `gdb` + `pwndbg`, `ROPgadget`, `one_gadget`, `patchelf`, `capstone`, `keystone`, `unicorn`, `seccomp-tools` | 自动 `checksec` / 逆向分析保护与漏洞原语，支持动态补传 `libc` / 链接器并在容器内无缝本地调试 + 远程打通 |
| **🔐 Crypto** | `pycryptodome`, `z3-solver`, `sympy`, `gmpy2`, `numpy`, `scipy` | 自动识别 RSA / AES / ECC / LCG / 格密码结构并编写脚本求解与双向验证 |
| **🧩 Reverse** | `radare2`, `objdump`, `readelf`, `strings`, `z3-solver`, `unicorn`, `upx`, `file`, `ltrace`, `strace` | 静态反汇编 + 动态追踪 + Z3 约束求解一键联动，自动输出逆向还原脚本 |
| **🔍 Misc** | `tshark`, `binwalk`, `exiftool`, `steghide`, `pillow`, `pyshark` | 流量包自动抽流分析、隐写/取证批量探测与解码验证 |
| **🤖 AI 安全** | CPU 版 `torch`, `onnx`, `onnxruntime`, `transformers`, `safetensors`, `scikit-learn`, `pandas` | 支持模型权重审计、对抗样本生成、ONNX 图分析与 LLM 沙箱越狱自动化探测 |

---

## 🔒 三档合规模式与平台适配矩阵

| 合规模式 | 平台拉题 / 下附件 | 自动启停动态靶机 | 自动提交 Flag | 适用赛事场景 |
| :--- | :---: | :---: | :---: | :--- |
| **🔒 `manual`（默认安全模式）** | ❌ HTTP 403 硬拦截 | ❌ HTTP 403 硬拦截 | ❌ HTTP 403 硬拦截 | **默认开启**：严格禁止脚本访问平台主站的线下/线上赛，零平台请求，人工复制 Flag 提交 |
| **⚡ `semi_auto`（半自动模式）** | ✅ 一键拉取未解题 | ✅ 支持动态靶机 | ❌ 禁止自动交 Flag | 允许自动化同步题面与附件、但需人工核验提交的赛事 |
| **🚀 `full_auto`（全自动模式）** | ✅ 一键拉取未解题 | ✅ 支持动态靶机 | ✅ 遇验证码自动转人工 | 自建靶场、校内赛、允许全自动解题与提交的公开练习平台 |

- **已内置适配器**：`CTFd` 标准 API、`GZCTF` 平台 API、以及 **🌐 共享浏览器 CDP 通用嗅探适配器**（你在侧栏共享浏览器手工登录过滑块/验证码后，一键嗅探当前页面 XHR/Fetch 接口并在真实登录态上下文执行，通吃各类自研/魔改比赛平台）。

---

## 🚀 5 分钟快速部署

> 推荐环境：**Ubuntu 22.04+ / Kali Linux / Debian 12+**，已安装 Docker、Python 3.12+ 与 `uv`。

### 步骤 1：克隆仓库并分层构建强化 Worker 镜像

```bash
git clone https://github.com/wodksa/CTF-General-Human-Machine-Collaboration-Workbench.git cairn-ctf
cd cairn-ctf

# 1) 拉取上游基础镜像
docker pull --platform=linux/amd64 ghcr.io/oritera/cairn-worker-container:latest

# 2) 分层增量构建（基础全赛道工具 → agent-browser 无头浏览器 → Web/Pwn 深度强化）
docker build --network=host -f docker/Dockerfile.worker -t cairn-worker-ciscn:latest .
docker tag cairn-worker-ciscn:latest cairn-worker-ciscn:pre-browser
docker build --network=host -f docker/Dockerfile.worker.browser -t cairn-worker-ciscn:latest .
docker tag cairn-worker-ciscn:latest cairn-worker-ciscn:pre-webpwn
docker build --network=host -f docker/Dockerfile.worker.webpwn -t cairn-worker-ciscn:latest .
```

### 步骤 2：安装主机端依赖并运行测试验证

```bash
# 安装共享浏览器桌面组件（noVNC + Chromium CDP）
sudo apt-get update && sudo apt-get install -y xvfb x11vnc novnc openbox chromium

# 安装 uv 与 Cairn 服务端/调度器
curl -LsSf https://astral.sh/uv/install.sh | sh
cd cairn && uv sync --frozen

# 运行全部 103 项自动化单元测试确认环境就绪
uv run --group dev pytest -q
cd ..
```

### 步骤 3：初始化本地运行配置（均已加入 `.gitignore`，切勿提交真实密钥）

```bash
cp configs/.env.example configs/.env
cp configs/dispatch.fast.example.yaml configs/dispatch.fast.yaml
cp configs/dispatch.heavy.example.yaml configs/dispatch.heavy.yaml
cp configs/ai_profiles.example.json configs/ai_profiles.json
chmod 600 configs/.env configs/dispatch.*.yaml configs/ai_profiles.json
ln -sf "$(pwd)/configs/dispatch.fast.yaml" configs/active_dispatch.yaml
```

> [!TIP]
> 编辑 `configs/dispatch.fast.yaml` 填入初始 API Key 后即可启动；后续所有 **AI 接口增删改、一键拉取模型、决策层大脑切换、并发滑块调参、赛事与 WriteUp 模板管理** 全部可直接在 Web UI 内完成，无需再手改配置文件！

### 步骤 4：启动服务并进入一屏作战总控台

**方式 A：快速前台体验**

```bash
export CAIRN_CISCN_ROOT="$(pwd)"
export CAIRN_UPLOADS_DIR="$(pwd)/uploads"

# 终端 1：启动 Web UI & API 服务端
cd cairn && uv run cairn serve --host 0.0.0.0 --port 8090 --db-path ../data/cairn.db

# 终端 2：启动 Fair-Share 高并发调度器
cd cairn && uv run cairn dispatch --config ../configs/active_dispatch.yaml

# 终端 3（可选）：启动侧栏人机共享浏览器 (noVNC :6080 + CDP 127.0.0.1:9222)
bash scripts/start_shared_browser.sh
```

**方式 B：生产常驻守护（systemd 三服务一键托管）**

将 [scripts/systemd/](scripts/systemd/) 下的 3 个服务模板按实际安装路径调整后复制到 `/etc/systemd/system/`：

```bash
sudo cp scripts/systemd/cairn-*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now cairn-server cairn-dispatcher cairn-shared-browser
```

启动完成后浏览器访问：
- **一屏作战总控台**：`http://<HOST_IP>:8090`
- **共享浏览器 noVNC 端口**：`6080`（自动嵌入右侧滑出抽屉；CDP 仅限本机 `127.0.0.1:9222`）

### 步骤 5：首次开赛 3 步上手

1. 点击左下角 **`⚙️ 统一设置` → `🧠 AI 模型与接口`**：填入你的 API Base URL 与 Key，点击 **`🔍 一键获取模型`**，分别设定「默认执行接口」与「决策层大脑」。
2. 点击左侧 **`+ 新建赛事`**：输入赛事名称、自定义 Flag 正则与赛后 WriteUp Markdown 模板。
3. 点击右上角 **`+ 新建题目`**：粘贴靶机地址 / 上传附件并提交——决策大脑将自动判题调参并开跑，解出 Flag 第一时间置顶战报栏！

---

## 📁 项目目录结构

```text
.
├── cairn/
│   ├── src/cairn/
│   │   ├── dispatcher/
│   │   │   ├── scheduler/       # Fair-Share 两阶段公平调度器、热重载并发配额
│   │   │   ├── tasks/           # bootstrap / explore / reason、赛道策略注入、Flag & NEED_HUMAN 钩子
│   │   │   ├── prompts/ciscn/   # 赛场专用推理与执行提示词模板
│   │   │   └── workers/         # PiDriver 模型目录哈希隔离、健康检查代理兜底
│   │   └── server/
│   │       ├── db.py            # SQLite WAL + 30s busy_timeout 并发加固
│   │       ├── routers/         # ciscn.py (AI/模型/附件/日志) · workbench.py (赛事/大屏/Flag/WP/.jsonl) · terminal.py (PTY)
│   │       ├── platforms/       # ctfd.py · gzctf.py · cdp_adapter.py · manager.py (三档合规锁)
│   │       └── static/          # 一屏暗黑总控台 index.html + workbench.js + 离线 vendor/ (Cytoscape/xterm/Tailwind/Alpine)
│   └── tests/                   # 103 项全自动单元测试（含公平调度、合规锁、Flag 闭环、模板 WP、模型拉取）
├── docker/                      # 分阶段构建强化容器镜像（基础全赛道 → agent-browser → Web/Pwn 深化）
├── configs/
│   ├── tracks/                  # 六大赛道专项策略指引（web / pwn / crypto / reverse / misc / ai）
│   ├── ciscn_rules.txt          # 赛场作用域死锁、浏览器两段式流水线与 [NEED_HUMAN] 自动挂起铁律
│   └── *.example.*              # 脱敏配置模板
├── docs/assets/                 # 实机 UI 预览图与架构/性能 SVG 图表
└── scripts/
    ├── start_shared_browser.sh  # 共享浏览器启动脚本 (Xvfb + Openbox + Chromium CDP + x11vnc + noVNC)
    ├── run_dispatch.sh          # 调度器启动脚本
    ├── export_logs.sh           # 单题推理日志与 Exp 归档脚本
    ├── test_kimi_concurrency.py # 模型接口高并发延迟与限流压测脚本
    └── systemd/                 # cairn-server / cairn-dispatcher / cairn-shared-browser 守护服务模板
```

---

## 🤝 致谢与开源协议

- 本项目基于开源项目 [**oritera/Cairn**](https://github.com/oritera/Cairn) 深度二次开发，延续并遵循 **GNU Affero General Public License v3.0 (AGPLv3)** 协议（详见 [LICENSE](LICENSE)）。
- 感谢以下优秀开源项目为生态提供的强大基石：
  - [Pi Coding Agent](https://github.com/badlogic/pi-mono) · [vercel-labs/agent-browser](https://github.com/vercel-labs/agent-browser) · [FastAPI](https://fastapi.tiangolo.com/) · [Cytoscape.js](https://js.cytoscape.org/) · [xterm.js](https://xtermjs.org/) · [Alpine.js](https://alpinejs.dev/) · [noVNC](https://novnc.com/)

<div align="center">
  <br/>
  <b>如果这个项目帮助你在 CTF 赛场拿下一血或 AK，欢迎点亮右上角 ⭐ Star，也欢迎提交 Issue 与 PR 共建全赛道自动化生态！</b>
</div>
