# Cairn CTF 通用人机协同工作台（高并发 · 大屏观战 · 共享浏览器/终端 · 平台自动化）

面向全赛道（**Web / Pwn / Crypto / Reverse / Misc / AI**）与远程靶机 / 静态附件的下一代 **人机协同 CTF 自动化工作台**。基于开源项目 [oritera/Cairn](https://github.com/oritera/Cairn)（GNU AGPLv3）深度重构，集成了高并发公平调度器、硬件动态负载评估与并发滑块、暗色全屏大屏观战台（War Room）、Flag 核验闭环与 AI 模板 WriteUp 引擎、内置人机共享浏览器（noVNC + CDP）与 Web 共享终端（xterm.js + PTY），以及三档合规可控的竞赛平台自动化对接能力。

> **合规与免责声明**：本项目仅用于合法授权的 CTF 竞赛、安全教学与靶场研究。系统默认开启「🔒 纯手动安全模式」，硬性阻断对竞赛平台的一切自动化请求；请严格遵守各赛事主办方的比赛规则。

---

## 核心能力全景

### 1. 高并发公平调度器 + 动态并发滑块 + 宿主机硬件评估
- **彻底告别多线程排队**：采用「优先级 + 两阶段 Fair-Share 公平调度」算法，第一阶段保障所有活跃赛题（按高/中/低优先级）先拿到首路 Worker 立即开跑，第二阶段再按轮询把单题并发拉升至 `max_project_workers`。
- **并发滑块实时热生效**：Web UI 提供 `同时跑题数 (1~30)`、`单题并发 (1~8)`、`全局并发上限 (1~64)` 三个滑块，无需重启调度器即刻生效；实时读取宿主机 CPU / 内存与运行容器数，以绿/黄/红三色提示当前配置是否安全（支持从 6GB 虚拟机无缝迁移到 32GB 高配服务器一键拉满）。
- **并发底层加固**：SQLite WAL + `busy_timeout=30000` 消除锁竞争；`PiDriver` 按模型签名哈希隔离 `/tmp/cairn-pi/<worker>-<hash>` 避免双层模型并发覆写 `models.json`；健康检查新增 60s 正向 TTL 缓存，显著消除派单阻塞。

### 2. 一屏免滚全能总控台 + 局部滚动 Flag 战报 + AI 模板 WriteUp + 原始 `.jsonl` 会话下载
- **一屏免滚暗黑战术总控台（`100vh` 零外层滚轮、零来回切屏）**：
  - 左侧赛事栏直接新建/切换赛事并展示每场解出进度，底部收纳共享浏览器、独立容器终端与统一四分类设置中心；
  - 上半区固定 **🚩 已解出 Flag 战报栏**（支持局部滚轮滚动 + `查看全部 ↗`），多题并发同时解出时逐排置顶显示（一键复制 / `✅ 正确(写WP)` / `❌ 错误` / `📥 .jsonl`），绝无弹窗遮挡；
  - 下半区 **🧩 本场赛题总览矩阵**（紧凑状态格，一屏直观掌握谁在跑、谁出了 Flag、谁求助、谁已 AK），点击任意赛题卡片直接进入原版 **节点式推理图谱**（已同步统一暗黑风格）。
- **取消手动「抢血档 / 重炮档」，全面改为决策大脑全自动调参**：新建题目后自动识别六大赛道（Web / Pwn / Crypto / Reverse / Misc / AI）与难易度，自动匹配最优思考深度与单题并发路数。
- **竞赛合规交付一键双出（WriteUp + 原始 `.jsonl` 会话文件）**：单题与整场导出均支持直接下载容器内 AI 原始 `.jsonl` 会话日志与按模板生成的 Markdown WriteUp。
- **多题并发零争抢隔离架构**：每道题独占一个隔离 Docker 容器（`cairn-dispatch-<id>`），每题的终端与无头 `agent-browser` 均运行在各自容器内，并发跑题互不争抢；侧栏共享浏览器专用于人机协同登录与手工调试。

### 3. 内置侧栏人机协同工作区（共享浏览器 + 共享终端）
- **🌐 人机共享浏览器（noVNC + CDP `127.0.0.1:9222`）**：内置独立 Chromium 容器化桌面（`Xvfb + openbox + x11vnc + websockify`），你在右侧滑出栏里直接登录竞赛平台、过滑块/验证码，AI 通过同一实例的 CDP 端口无缝共享登录态与标签页，告别手拷 Cookie。
- **💻 共享 Web 终端（`xterm.js` + WebSocket PTY）**：纯离线本地打包 `xterm.js`，在浏览器里直接切入任意赛题 Docker 容器的 `/home/kali/workspace` 或 Kali 宿主机 Shell，与 AI 共享同一工作目录实时协同调试。

### 4. 三档合规 CTF 平台自动化引擎
- **🔒 纯手动安全模式（默认）**：后端 API 层物理拦截一切平台请求（返回 HTTP 403），绝对安全合规；
- **⚡ 半自动模式**：允许一键拉取未解赛题、自动下载附件到容器、一键启动/续期动态靶机，禁止自动提交 Flag；
- **🚀 全自动模式**：支持自动提交 Flag（正确自动 AK 并写 WP，错误自动反馈续解，遇到验证码或异常自动暂停并转交大屏人工处理）；
- **全平台适配器**：原生支持 **CTFd**、**GZCTF**，并提供 **通用共享浏览器 CDP 嗅探适配器**（在共享浏览器登录后一键嗅探页面 XHR/Fetch 接口并在页面上下文 `fetch(..., {credentials:'include'})` 执行，适配各类自研/魔改竞赛平台）。

---

## 目录结构

```text
.
├── cairn/
│   ├── src/cairn/
│   │   ├── dispatcher/          # 公平调度器、双层模型路由、PiDriver 模型隔离、全赛道动态注入
│   │   └── server/
│   │       ├── routers/         # ciscn.py / workbench.py (大屏、并发、赛事、Flag、WP) / terminal.py (PTY)
│   │       ├── platforms/       # ctfd.py / gzctf.py / cdp_adapter.py / manager.py (合规锁)
│   │       └── static/          # 汉化主界面 index.html + workbench.js + 离线 vendor/ (含 xterm.js)
│   └── tests/                   # 103 项自动化单元测试（含公平调度、合规锁、Flag 闭环、WP 模板、模型拉取）
├── docker/                      # 分阶段构建 Worker 容器镜像（基础 -> agent-browser -> Web/Pwn）
├── configs/
│   ├── tracks/                  # 全赛道策略指引（web / pwn / crypto / reverse / misc / ai）
│   ├── ciscn_rules.txt          # 通用赛场纪律、浏览器两段式流水线与 [NEED_HUMAN] 自动暂停规范
│   └── *.example.*              # 脱敏配置模板
└── scripts/
    ├── start_shared_browser.sh  # 共享浏览器启动脚本 (Xvfb + Chromium CDP + x11vnc + noVNC)
    ├── run_dispatch.sh          # 调度器启动脚本
    ├── export_logs.sh           # 单题推理日志与 Exp 打包脚本
    └── systemd/                 # cairn-server / cairn-dispatcher / cairn-shared-browser 服务模板
```

---

## 快速部署（Kali Linux / Ubuntu）

### 1. 构建分层 Worker 镜像
```bash
docker pull --platform=linux/amd64 ghcr.io/oritera/cairn-worker-container:latest
docker build --network=host -f docker/Dockerfile.worker -t cairn-worker-ciscn:latest .
docker tag cairn-worker-ciscn:latest cairn-worker-ciscn:pre-browser
docker build --network=host -f docker/Dockerfile.worker.browser -t cairn-worker-ciscn:latest .
docker tag cairn-worker-ciscn:latest cairn-worker-ciscn:pre-webpwn
docker build --network=host -f docker/Dockerfile.worker.webpwn -t cairn-worker-ciscn:latest .
```

### 2. 安装主机端依赖与共享浏览器组件
```bash
sudo apt-get update && sudo apt-get install -y xvfb x11vnc novnc openbox chromium
curl -LsSf https://astral.sh/uv/install.sh | sh
cd cairn && uv sync --frozen
uv run --group dev pytest -q
```

### 3. 准备本地运行配置（已写入 `.gitignore`，切勿提交真实密钥）
```bash
cp configs/.env.example configs/.env
cp configs/dispatch.fast.example.yaml configs/dispatch.fast.yaml
cp configs/dispatch.heavy.example.yaml configs/dispatch.heavy.yaml
cp configs/ai_profiles.example.json configs/ai_profiles.json
chmod 600 configs/.env configs/dispatch.*.yaml configs/ai_profiles.json
ln -sf "$(pwd)/configs/dispatch.fast.yaml" configs/active_dispatch.yaml
```

### 4. 启动三大常驻服务
将 `scripts/systemd/*.service` 复制到 `/etc/systemd/system/`，执行：
```bash
sudo systemctl daemon-reload
sudo systemctl enable --now cairn-server cairn-dispatcher cairn-shared-browser
```
- **Web 指挥台 & 大屏观战台**：`http://<HOST_IP>:8090`（大屏直达 `http://<HOST_IP>:8090/#/warroom`）
- **共享浏览器 noVNC 端口**：`6080`（CDP 仅监听本机 `127.0.0.1:9222`）

---

## 许可证

本项目基于 [oritera/Cairn](https://github.com/oritera/Cairn) 构建，遵循 **GNU AGPLv3** 协议（详见 [LICENSE](LICENSE)）。
