<p align="center">
  <img src="desktop/assets/moonlight_icon_1024.png" width="120" height="120" alt="Moonlight Icon" />
</p>

<h1 align="center">Moonlight</h1>

<p align="center">
  <strong>面向 Apple Silicon 的本地统一 AI 智能体工作台</strong><br/>
  统一本地 Daemon（<code>127.0.0.1:4800</code>）同时驱动 <strong>macOS 原生桌面 App</strong>、<strong>React Web UI</strong> 与 <strong>终端 CLI / TUI</strong>
</p>

<p align="center">
  <a href="docs/USER_GUIDE.md">📖 完整使用说明（Markdown）</a> •
  <a href="docs/USER_GUIDE.html">🌐 交互式使用说明（HTML）</a> •
  <a href="docs/SPEC.md">📐 架构规格书</a> •
  <a href="docs/BLUEPRINT.md">🧭 开发蓝图</a>
</p>

---

## 核心特性

- **一端多形态**：单个本地 FastAPI Daemon 同时提供桌面 App（`/Applications/Moonlight.app`）、浏览器 Web UI（`http://127.0.0.1:4800`）、终端交互 TUI、非交互 `-p` 管道模式、OpenAI 兼容接口（`/v1/chat/completions`）与 MCP stdio 服务。
- **按 Session 隔离的项目工作区与右侧文件预览**：
  - 点击 **`+ New`**（或 `Cmd + N`）可在启动会话时直接通过 macOS 原生弹窗或内置目录浏览器指定项目目录。
  - 右侧 **`Inspector → Files`** 默认展示当前 Session 的完整项目文件树（`Explorer`）与 Git 变更（`Changes`），点击任意文件即可就地预览代码、Markdown、图片、音视频、PDF，支持全屏查看与 `@path` 一键引用到对话。
- **类 Antigravity 工作流斜杠指令（`/goal` / `/teamwork` / `/plan` / `/grill-me` / `/boost` / `/review`）**：
  - 输入框输入 `/` 或直接点击下方快捷标签即可触发，自动切换对应权限护栏（如 `/plan`、`/grill-me`、`/review` 单轮只读保护）与执行预算（如 `/goal`、`/teamwork` 自动提升轮次上限）。
- **可插拔 Agent Runtime 与三档安全审批**：
  - 默认采用 `deepagents` 引擎（支持 LangGraph SQLite 持久化与人工审批中断），可一键切换轻量 `native` 异步引擎。
  - 三档权限模式：`plan`（只读规划）/ `accept-edits`（默认，文件读写放行，危险命令与收费外部 CLI 需审批）/ `auto`（全自动）。
- **`.env` 主模型配置 + 本机离线 MLX / OptiQ / mflux 推理**：
  - 自动发现本地 `.env` 中的云端主力模型，并内置 **32GB 统一内存治理** 的本地服务监管器（`Qwen3.5-4B/9B`、`Qwen-Image-2.1-mflux-q4`、`SenseVoiceSmall`、`CosyVoice2/3`、`Qwen3-Embedding`、`TimesFM / Chronos-2`）。
  - 支持 **零部署直接代码推理（Direct Code Runner）**：无需常驻部署服务，在 **Capabilities Hub → `Offline Test`** 中直接输入指令即可测试本机离线能力。
- **外部 CLI 编排与产物自动预览**：
  - 统一接入 `media-cli`、`codex`、`agy`、`hermes`、`mas`、`obsidian`，支持 `@cli` 点名与后台异步任务队列。
  - 生成的图片、音频、视频自动在聊天气泡内联预览并归档到右侧 **`Inspector → Artifacts`**。
- **Obsidian 知识库、多层记忆与三层带护栏自进化**：
  - 默认挂载本地 Obsidian Vault，结合四层渐进式检索与本地 `Qwen3-Embedding` + FAISS 混合检索。
  - 内置 L1 `/learn` 经验反思、L2 Trace/Skill 优化与 L3 `rsi-cli` / `harness_rl` 桥接（全部需审批并支持回滚）。
- **6 套精心调校配色主题**：`Midnight Indigo`、`Nordic Aurora`、`Obsidian Amber`、`Sakura Dusk`、`Warm Paper`、`Frost Minimal`。

---

## 快速开始（3 分钟跑起来）

### 1. 环境准备

要求：**macOS（Apple Silicon 推荐，32GB 统一内存）**、`Python 3.12+`、`uv`、`Node.js 20+`。

```bash
git clone https://github.com/ckirchhoff2021/moonlight.git
cd moonlight

# 安装 Python 依赖（独立 .venv，不污染其他项目环境）
uv sync

# 安装并构建前端 Web UI
cd web && npm install && npm run build && cd ..
```

### 2. 配置模型 API（`.env`）

复制模板并填入你的 API Key（`.env` 已在 `.gitignore` 中，绝不会被提交）：

```bash
cp .env.example .env
```

`.env` 支持按 `<前缀>_API_KEY` / `<前缀>_API_URL` / `<前缀>_MODEL_NAME` 自动识别模型，例如：

```env
SEED_2_1_API_KEY=your-key
SEED_2_1_API_URL=https://ark.cn-beijing.volces.com/api/v3
SEED_2_1_MODEL_NAME=your-endpoint-id

DEEPSEEK_V4_PRO_API_KEY=your-key
DEEPSEEK_V4_PRO_API_URL=https://ark.cn-beijing.volces.com/api/v3
DEEPSEEK_V4_PRO_MODEL_NAME=your-endpoint-id
```

### 3. 三种启动方式

#### 方式 A：macOS 原生桌面 App（推荐）

```bash
# 编译并安装到 /Applications/Moonlight.app
bash desktop/build_macos_app.sh --install

# 启动桌面应用（会自动检测并拉起本地 Daemon）
open -a /Applications/Moonlight.app
```

#### 方式 B：浏览器 Web UI

```bash
# 启动本地 Daemon 并自动打开 http://127.0.0.1:4800
.venv/bin/moonlight hub
```

#### 方式 C：终端 CLI / TUI

```bash
# 启动终端交互界面（TUI）
.venv/bin/moonlight

# 指定项目目录并执行单次非交互任务
.venv/bin/moonlight --cwd /path/to/project -p "总结这个项目的核心架构"

# 流式 JSON 输出（适合脚本集成）
.venv/bin/moonlight -p "检查 git 状态" --output-format stream-json
```

---

## 常用命令速查

| 场景 | 命令 |
|---|---|
| 启动 / 查看 / 停止 Daemon | `.venv/bin/moonlight daemon start \| status \| stop` |
| 环境与本机能力体检（只读） | `.venv/bin/moonlight doctor` |
| 查看全部内置能力 | `.venv/bin/moonlight capabilities` |
| 快速测试本机核心能力（无 GPU） | `.venv/bin/moonlight test run --suite quick` |
| 零部署直接调用本地离线模型 | `.venv/bin/moonlight service invoke mflux-image "A serene bamboo forest" --mode code` |
| 启停本地常驻模型服务 | `.venv/bin/moonlight service start qwen35-4b` / `stop qwen35-4b` |
| 派单外部 CLI | `.venv/bin/moonlight dispatch media-cli "image --prompt 'minimal moon icon'"` |
| 检索本地 Obsidian 知识库 | `.venv/bin/moonlight kb search "GRPO"` |
| 查看 / 审批自进化提案 | `.venv/bin/moonlight evolve status` |
| 运行测试套件 | `.venv/bin/pytest -v` |

---

## 目录结构

```text
moonlight/
├── README.md                 # 本文件：项目简介与快速开始
├── docs/BLUEPRINT.md         # 项目总蓝图与架构设计文档
├── docs/
│   ├── USER_GUIDE.md         # 完整使用说明书（Markdown 版）
│   ├── USER_GUIDE.html       # 完整使用说明书（独立交互式 HTML 版，可直接浏览器打开）
│   └── SPEC.md               # 详细产品与协议规格说明书
├── moonlight/                # Python 后端 Daemon、Runtime、Service Supervisor、CLI
│   ├── daemon/               # FastAPI 路由（sessions / workspace / services / kb / evolution / openai_compat）
│   ├── runtime/              # deepagents / native 双引擎、Model Router、ApprovalFSM
│   ├── services/             # 5 套隔离 venv 监管、32GB 内存守卫、Direct Code Runner、mflux 服务
│   ├── dispatch/             # 外部 CLI 适配器与异步任务队列
│   ├── knowledge/            # Obsidian Vault 挂载与四层渐进式混合检索
│   ├── memory/               # 多层记忆管理
│   ├── evolution/            # L1 / L2 / L3 自进化闭环与安全护栏
│   └── cli/                  # Typer + Rich/Textual CLI/TUI 入口
├── web/                      # React + TypeScript + Vite + Tailwind 前端工作台
├── desktop/                  # macOS 原生 Swift WKWebView 桌面应用与图标构建脚本
└── tests/                    # 128+ pytest 后端与集成测试
```

---

## 详细文档

- 📘 **Markdown 版完整说明**：[docs/USER_GUIDE.md](docs/USER_GUIDE.md)
- 🌐 **HTML 交互版完整说明**：直接双击或运行 `open docs/USER_GUIDE.html` 在浏览器查看（含目录检索、暗/亮色切换、一键复制命令与架构图）
- 📐 **系统规格说明书**：[docs/SPEC.md](docs/SPEC.md)
