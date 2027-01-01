# Moonlight 完整使用说明书

> 本文档对应 Moonlight 当前版本（macOS Apple Silicon 原生桌面 App + React Web UI + Python Daemon + CLI/TUI）。  
> 如需更美观的浏览器阅读体验，可直接打开交互式 HTML 版：[USER_GUIDE.html](USER_GUIDE.html)（终端运行 `open docs/USER_GUIDE.html`）。

---

## 目录

1. [产品概览与架构](#1-产品概览与架构)
2. [安装、环境与配置](#2-安装环境与配置)
3. [启动方式：桌面 App / Web UI / CLI](#3-启动方式桌面-app--web-ui--cli)
4. [项目工作区与右侧文件预览](#4-项目工作区与右侧文件预览)
5. [对话、模型切换与安全审批](#5-对话模型切换与安全审批)
6. [右侧 Inspector 四大面板详解](#6-右侧-inspector-四大面板详解)
7. [本地离线推理与零部署直接测试](#7-本地离线推理与零部署直接测试)
8. [外部 CLI 编排与后台任务](#8-外部-cli-编排与后台任务)
9. [Obsidian 知识库与多层记忆](#9-obsidian-知识库与多层记忆)
10. [三层自进化闭环（L1 / L2 / L3）](#10-三层自进化闭环l1--l2--l3)
11. [主题切换、快捷键与实用技巧](#11-主题切换快捷键与实用技巧)
12. [命令行（CLI）完整参考](#12-命令行cli完整参考)
13. [OpenAI 兼容接口与 MCP 接入](#13-openai-兼容接口与-mcp-接入)
14. [常见问题排查（FAQ）](#14-常见问题排查faq)

---

## 1. 产品概览与架构

Moonlight 采用**单一本地 Daemon 架构**（默认监听 `http://127.0.0.1:4800`）：

```text
┌─────────────────────────── 客户端视图（共享同一状态机） ───────────────────────────┐
│  macOS 桌面 App (Moonlight.app)   │   浏览器 Web UI (:4800)   │   终端 CLI / TUI   │
└───────────────────────────────┬───────────────────────────────┬───────────────────┘
                                ▼                               ▼
┌──────────────────────────── Moonlight Daemon (FastAPI) ───────────────────────────┐
│  • Session & SQLite 持久化 (~/.moonlight/moonlight.db)                            │
│  • 可插拔 Agent Runtime: deepagents（默认） / native（轻量异步）                     │
│  • 三档权限审批机 (ApprovalFSM): plan / accept-edits / auto                        │
│  • Workspace 引擎: 原生目录选择 / 文件树浏览 / 代码与媒体安全预览                     │
│  • Service Supervisor: 纳管 5 套隔离 venv 与 32GB 内存守卫 + 零部署 Code Runner     │
│  • CLI Dispatcher: media-cli / codex / agy / hermes / mas / obsidian             │
│  • Knowledge & Memory: 本地 Obsidian 四层渐进检索 + FAISS 混合召回                  │
│  • Evolution Engine: L1 /learn 反思 + L2 Skill 优化 + L3 rsi-cli & harness_rl     │
└──────────────────────────────────────────────────────────────────────────────────┘
```

所有会话、审批状态、任务日志、产物记录与本地服务状态均由 Daemon 统一维护，桌面 App、浏览器与终端实时同步。

---

## 2. 安装、环境与配置

### 2.1 系统要求

- macOS 13+（推荐 Apple Silicon M1/M2/M3/M4，32GB 统一内存可流畅运行本地 MLX 模型）
- Python 3.12+ 与 `uv`
- Node.js 20+（仅在重新构建前端时需要）
- （可选）本地 `research-cli` 底座用于离线推理模型与 Web Studios

### 2.2 首次安装与构建

```bash
cd /Users/chenxiang/Downloads/Git/moonlight

# 1. 同步 Python 虚拟环境
uv sync

# 2. 构建前端生产产物（自动被 Daemon 托管）
cd web && npm install && npm run build && cd ..

# 3. 编译并安装 macOS 原生桌面 App
bash desktop/build_macos_app.sh --install
```

### 2.3 配置模型 API（`.env`）

Moonlight 优先读取 `~/.moonlight/.env`，并自动发现项目根目录 `.env` 中的主力模型配置（同时兼容回退 `research-cli/.env`）。

```bash
cp .env.example .env
```

按以下命名规则配置任意 OpenAI 兼容模型（`*_API_KEY` / `*_API_URL` / `*_MODEL_NAME`）：

```env
SEED_2_1_API_KEY=sk-xxxx
SEED_2_1_API_URL=https://ark.cn-beijing.volces.com/api/v3
SEED_2_1_MODEL_NAME=ep-xxxx

DEEPSEEK_V4_PRO_API_KEY=sk-xxxx
DEEPSEEK_V4_PRO_API_URL=https://ark.cn-beijing.volces.com/api/v3
DEEPSEEK_V4_PRO_MODEL_NAME=ep-xxxx

KIMI_K3_PRO_API_KEY=sk-xxxx
KIMI_K3_PRO_API_URL=https://ark.cn-beijing.volces.com/api/v3
KIMI_K3_PRO_MODEL_NAME=ep-xxxx

LITE_API_KEY=sk-xxxx
LITE_API_URL=https://ark.cn-beijing.volces.com/api/v3
LITE_MODEL_NAME=ep-xxxx
```

> 安全说明：`.env` 已被加入 `.gitignore`，所有 API Key 在日志、Trace 与前端接口中均自动脱敏，绝不落盘到 SQLite 明文。

### 2.4 状态与数据存放位置

- 运行态数据与配置：`~/.moonlight/`
  - `config.toml`：Provider、角色路由、内存预算、Obsidian 挂载配置
  - `moonlight.db`：会话、消息、事件、产物、任务、记忆、演化提案
  - `logs/daemon.log`：Daemon 与各子服务日志
- 多媒体产物默认归档：`/Users/chenxiang/Downloads/Git/research-cli/outputs`（同时自动识别 `media-cli/outputs`）

---

## 3. 启动方式：桌面 App / Web UI / CLI

### 3.1 macOS 原生桌面 App（推荐）

直接打开 `/Applications/Moonlight.app`（或在 Spotlight 搜索 `Moonlight`）：

- App 启动时会自动检测 `http://127.0.0.1:4800/health`；若 Daemon 未运行，会自动在后台拉起。
- 顶部原生菜单栏支持：
  - `File → New Session...`（`Cmd + N`）：打开新建会话并配置项目目录弹窗
  - `File → Open Workspace Folder...`（`Cmd + O`）：调起 macOS 原生文件夹选择器
  - `View → Reload`（`Cmd + R`）：从源强制刷新
  - `Moonlight → Restart Local Daemon`（`Cmd + Shift + R`）：一键重启后台服务
  - `Moonlight → Open Daemon Logs Folder`：直接打开日志目录

### 3.2 浏览器 Web UI

```bash
.venv/bin/moonlight hub
```

或手动控制 Daemon：

```bash
.venv/bin/moonlight daemon start
.venv/bin/moonlight daemon status
.venv/bin/moonlight daemon stop
```

然后在浏览器访问 `http://127.0.0.1:4800`。

### 3.3 终端 CLI / TUI

```bash
# 交互式 TUI
.venv/bin/moonlight

# 继续上次会话 / 恢复指定会话
.venv/bin/moonlight -c
.venv/bin/moonlight -r <session_id>

# 单次非交互执行
.venv/bin/moonlight --cwd /path/to/repo -p "分析 tests/ 目录的覆盖率情况"

# 指定引擎、模式与模型
.venv/bin/moonlight --engine deepagents --mode accept-edits --model local_qwen/qwen35-4b -p "你好"
```

---

## 4. 项目工作区与右侧文件预览

Moonlight 支持**按 Session 独立绑定项目目录**，并在右侧栏实时浏览与预览项目文件。

### 4.1 创建会话时配置项目目录

1. 点击左侧边栏的 **`+ New`** 按钮（或按 `Cmd + N`），弹出 **New Session** 配置框。
2. 在 **Project Directory** 区域任选一种方式指定目录：
   - 点击 **`Choose Folder...`**：调起 macOS 原生目录选择器（`NSOpenPanel`）；
   - 点击 **`Browse`**：在弹窗内直接浏览本机目录（带 `Home` / `Desktop` / `Downloads` / `Git Projects` / `Obsidian Vault` 书签及 `git` 仓库标识）；
   - 点击下方 **Recent Project Directories** 中的历史项目；
   - 或直接输入 / 粘贴绝对路径。
3. 可选填会话标题、选择 Runtime Engine（`DeepAgents` / `Native`）与 Permission Mode（`Accept Edits` / `Plan` / `Auto`）。
4. 点击 **`Start Session`**：新会话将绑定该目录，且右侧自动打开 **`Files`** 面板展示该项目的文件树。

### 4.2 切换已有会话的项目目录

- 点击左侧边栏顶部的工作区卡片，或点击 Chat 顶部栏中的 **📁 文件夹徽章**，随时为当前会话更换项目目录。
- 左侧列表中不同 Session 各自记住自己的 `cwd`：切换 Session 时，顶部目录标签与右侧文件树会自动切换。

### 4.3 右侧 `Inspector → Files` 文件浏览与预览

右侧 `Files` 面板分为两个子视图：

- **`Explorer`（项目文件树）**：
  - 懒加载展开任意目录，默认隐藏 `.git`、`node_modules`、`__pycache__`、`.venv*` 等噪音目录（可点击眼睛图标一键显示隐藏文件）。
  - 支持在顶部搜索框按文件名递归过滤。
  - 已修改文件直接附带 Git 状态徽标（`M` / `A` / `D` / `?`）。
  - 点击任意文件后，下方直接出现**内联文件预览框**：
    - 代码 / 文本：带行号等宽展示，支持一键复制；
    - Markdown（`.md`）：支持 **Rendered 渲染视图 / Raw 源码** 一键切换；
    - 图片 / 音频 / 视频 / PDF：原生内联预览；
    - 点击右上角 **放大图标** 可打开大尺寸全屏预览弹窗；
    - 点击 **`@` 图标** 可将 `@相对路径` 一键插入聊天输入框，直接让 Agent 分析该文件。
- **`Changes`（Git 变更与 Diff）**：
  - 展示当前项目所有未提交修改文件及可折叠的 Unified Diff，点击文件名或眼睛图标同样可直接预览完整文件。

> 安全保护：项目目录预览严格限制在当前 `cwd` 内部，自动拦截路径穿越（`..`）与敏感文件（`.env`、`.env.*`、内部 SQLite 数据库）。

---

## 5. 对话、模型切换与安全审批

### 5.1 模型切换

点击 Chat 顶部栏的模型下拉框：

- **Primary Models (`.env`)**：展示你本地 `.env` 中配置的主力云端模型，直接点击切换。
- **Deployable Local Models (MLX)**：展示本机可部署的 `Qwen3.5-4B`（约 3.8 GB）与 `Qwen3.5-9B`（约 7.5 GB）：
  - 服务未启动时处于灰色不可选状态；
  - 点击右侧 **`Start`** 一键在后台拉起 `:8103` 服务，就绪后自动切换为当前模型；
  - 不再使用时点击 **`Stop`** 即可释放统一内存。

### 5.2 三档权限安全模式

在 Chat 顶部栏的权限下拉框中切换：

| 模式 | 行为说明 | 适用场景 |
|---|---|---|
| `plan` | 严格只读规划，禁止写文件、执行变更命令与派单写操作 CLI | 代码阅读、方案设计、风险评估 |
| `accept-edits`（默认） | 文件读写与本机离线推理放行；破坏性 Shell 命令与收费/写操作外部 CLI 弹窗请求人工审批 | 日常开发与研究（推荐） |
| `auto` | 自动放行大部分工具调用（仍保留高危护栏） | 信任工作区内的自动化批处理 |

遇到需要审批的操作时，聊天气泡中会出现审批卡片，提供 **`Allow Once`**（仅本次放行）、**`Allow Session`**（本会话同类操作放行）与 **`Deny`**（拒绝）。

### 5.3 类 Antigravity 工作流斜杠指令（`/goal` / `/teamwork` / `/plan` / `/grill-me`）

在聊天输入框中直接输入 `/`（或点击输入框下方的快捷标签），即可启用内置工作流模式，同时支持 Web UI、桌面 App 与终端 CLI/TUI：

| 指令 | 别名 | 运行时行为 | 适用场景 |
|---|---|---|---|
| `/goal <目标>` | — | 自动提升执行轮次上限（≥ 40 轮），持续拆解、实现、跑测、修复直到全部验收通过 | 端到端完整交付某项复杂功能 |
| `/teamwork <任务>` | `/swarm` | 提升轮次上限，按架构/实现/验收多角色拆分并协同子任务或外部 CLI（`@codex` / `@agy` / `@hermes` 等） | 大型多模块项目协作 |
| `/plan <需求>` | — | **本轮自动强制只读 `plan` 模式**，先读代码再输出分步实施方案并等待确认 | 动手改代码前的架构规划 |
| `/grill-me <想法>` | `/grill` | **本轮自动强制只读 `plan` 模式**，化身资深架构师分轮提出 2–4 个高价值设计问题帮你收敛需求 | 需求模糊时的交互式需求访谈 |
| `/boost <任务>` | — | 提升轮次上限，执行「深度审计 → 权衡设计 → 精准实现 → 对抗式测试验证」四阶段 | 高难度工程与重构 |
| `/review [范围]` | — | **本轮自动强制只读 `plan` 模式**，审查 `git diff` 或指定文件并按严重度输出问题与修复建议 | 提交代码前的 Code Review |

### 5.4 快捷上下文操作

- **附件上传**：点击输入框左侧回形针或直接粘贴/拖入文件。
- **`Compact`**：压缩长对话上下文，释放 Token 预算。
- **`/learn`（顶部 `Learn` 按钮）**：对当前会话进行 L1 反思，提炼可复用经验并生成进化提案。

---

## 6. 右侧 Inspector 四大面板详解

| 标签 | 功能说明 |
|---|---|
| **`Files`**（默认） | 当前 Session 项目目录的完整文件树浏览、文件预览（代码/MD/图片/PDF）与 Git Diff 变更 |
| **`Artifacts`** | 本会话生成的所有多媒体与文档产物（如 `media-cli` / `mflux` 生成的图片、语音、视频、报告），支持点击放大与下载 |
| **`Tasks`** | 外部 CLI 派单任务与后台异步任务的实时状态、命令详情与一键取消 |
| **`Context`** | 当前 Session 的 Runtime 引擎、权限模式、`cwd`、Obsidian 知识库引用记录与相关长期记忆 |

---

## 7. 本地离线推理与零部署直接测试

进入左侧导航 **`Capabilities Hub`**：

### 7.1 四大能力板块

1. **Offline Inference Services**：本机 6 项离线推理服务状态与实时 32GB 内存仪表盘。
2. **External CLIs**：本机 `media-cli`、`codex`、`agy`、`hermes`、`mas`、`obsidian` 可用性检测与一键派单。
3. **Local Skills**：自动扫描挂载的领域 Skills，点击卡片可查看完整说明或一键插入聊天框。
4. **Web Studios**：管理 `research-cli/web/` 下的 16 个工坊应用，支持启动服务、独立标签打开或在 Moonlight 内嵌预览（`Embed`）。

### 7.2 本地服务端口与内存预算

| Service ID | 端口 | 模型 / 能力 | 隔离环境 | 预估内存 |
|---|---|---|---|---|
| `timeseries` | `:8000` | TimesFM 3.0 MLX / TimesFM 2.5 / Chronos-2 | `.venv` | ~1.8 GB |
| `stt` | `:8101` | SenseVoiceSmall 语音识别 | `.venv-tts` | ~1.2 GB |
| `tts` | `:8102` | CosyVoice2 / CosyVoice3 零样本声音克隆 | `.venv-cosyvoice` | ~2.2 GB |
| `qwen35-4b` | `:8103` | Qwen3.5-4B-OptiQ-4bit 本地对话 | `.venv-optiq` | ~3.8 GB |
| `qwen35-9b` | `:8103` | Qwen3.5-9B-OptiQ-4bit 本地对话（重型） | `.venv-optiq` | ~7.5 GB |
| `embedding` | `:8104` | Qwen3-Embedding-0.6B-bf16 本地向量化 | `.venv` | ~1.4 GB |
| `mflux-image` | `:8105` | Qwen-Image-2.1-mflux-q4 本地离线生图（重型） | `.venv-mflux` | ~8.5 GB |

> 32GB 内存治理：默认不随开机全量加载；空闲自动卸载（Idle Auto-Unload）；同时加载多个重型模型（如 `qwen35-9b` + `mflux-image`）时会自动触发内存预警。

### 7.3 零部署直接代码推理（`Offline Test`）

不需要先启动常驻 HTTP 服务，也无需走大模型 Tool Calling：

1. 在 **`Capabilities Hub`** 中点击任意离线服务卡片上的 **`Offline Test`** 按钮。
2. 选择执行模式：
   - **`Auto (Recommended)`**：若常驻服务已在线则直连复用，否则直接以一次性 Python 代码跑完即退出并释放内存；
   - **`Direct Code (Zero-Deploy)`**：强制不启服务，在对应隔离 venv 中直接推理；
   - **`Resident Service`**：走常驻 HTTP 服务（可按需拉起）。
3. 输入提示词 / 上传音频或参考音 / 输入时间序列数值，点击 **`Run Offline Test`**，立即查看生成的图片、音频、识别文本或预测结果。

命令行同样支持：

```bash
# 零部署离线生图
.venv/bin/moonlight service invoke mflux-image "A minimalist glowing moon over dark ocean" --mode code

# 零部署本地向量检索测试
.venv/bin/moonlight service invoke embedding "Apple Silicon MLX" --mode code
```

### 7.4 一键能力实时测试中心

在 **`Capabilities Hub`** 顶部：

- **`Quick Check`**：无 GPU 依赖的快速环境与健康全检。
- **`Full Live Test`**：按 32GB 内存预算串行实测全部本地模型、外部 CLI、Obsidian 与自进化底座。
- 每张卡片也支持单独点击 **`Smoke Test`** 查看延迟、状态与样例输出。

---

## 8. 外部 CLI 编排与后台任务

### 8.1 在对话中 `@cli` 点名派单

直接在聊天框中输入：

- `@media-cli image --prompt "A serene bamboo forest at dawn, photorealistic"`
- `@codex Review recent changes in moonlight/daemon and suggest edge-case tests`
- `@obsidian search "GRPO"`

> 注意：在 `plan` 模式下，涉及写文件或收费 API 的外部 CLI 会被审批机拦截，切换到 `accept-edits` 后会在弹窗确认后执行。

### 8.2 在 `Tasks` 页面管理后台任务

所有外部 CLI 派单都会记录在 **`Tasks`** 页面，支持实时查看流式 stdout/stderr 日志、产物回流预览与随时取消运行中的任务。

---

## 9. Obsidian 知识库与多层记忆

进入左侧导航 **`Knowledge & Memory`**：

- **Knowledge Base（默认挂载本地 Obsidian Vault）**：
  - 遵循四层渐进式查询协议（`research/索引.md` → 目录大纲/关键词 → 局部行段精读 → 双链扩展）。
  - 支持关键词检索与基于 `Qwen3-Embedding` + FAISS 的语义混合检索（点击 **`Rebuild Index`** 可重建语义索引）。
  - 支持直接浏览笔记、读取/追加今日日记（`Daily Journal`）。
- **Multi-Layer Memory**：
  - 统一展示长期语义/情景记忆、工作区项目记忆（`AGENTS.md`）与置顶规则。
  - 支持手动新增、编辑、置顶、删除，以及一键导出到 Obsidian 知识库。

---

## 10. 三层自进化闭环（L1 / L2 / L3）

进入左侧导航 **`Evolution`**：

- **L1 — 经验反思（Reflect / `/learn`）**：从历史会话提炼偏好与踩坑教训，生成记忆写入提案。
- **L2 — 轨迹驱动 Skill 优化（Skill-Opt）**：汇总执行 Trace 与用户反馈，联动 `skill-optimizer` 生成 Skill / Prompt 改进 Diff。
- **L3 — 递归自改进（RSI & Harness-RL）**：桥接 `rsi-cli`（Pareto 前沿 + Train/Val/Holdout 防奖励劫持）与 `research-cli/harness_rl`（MLX 小批量 GRPO）。

> 安全红线：所有进化提案均需经过护栏校验与人工点击 **`Approve`** 后才会生效，任何已生效提案都保留快照支持一键 **`Rollback`** 回滚。

---

## 11. 主题切换、快捷键与实用技巧

### 11.1 6 套内置配色主题

点击左侧边栏右上角的 **调色板图标**（或在 **`Settings → Appearance & Color Themes`**）即可实时切换：

| 主题 | 风格 | 适合场景 |
|---|---|---|
| **Midnight Indigo**（默认） | 深邃午夜靛蓝 | 日常全天候开发 |
| **Nordic Aurora** | 极光青绿暗色 | 护眼柔和对比 |
| **Obsidian Amber** | 黑曜石琥珀金 | 夜间高质感氛围 |
| **Sakura Dusk** | 暮光樱粉紫调 | 创意与多媒体创作 |
| **Warm Paper** | 暖白纸感浅色 | 白天强光阅读 |
| **Frost Minimal** | 清爽冰川浅色 | 极简高亮办公 |

### 11.2 桌面 App 常用快捷键

| 快捷键 | 功能 |
|---|---|
| `Cmd + N` | 新建 Session 并配置项目目录 |
| `Cmd + O` | 调起 macOS 原生选择器更换当前项目目录 |
| `Cmd + R` | 从源强制刷新界面（跳过缓存） |
| `Cmd + Shift + R` | 重启本地 Moonlight Daemon |
| `Cmd + Shift + O` | 在默认浏览器中打开当前页面 |
| `Cmd + +` / `-` / `0` | 缩放界面 / 恢复默认比例 |

---

## 12. 命令行（CLI）完整参考

```bash
# 对话与入口
moonlight                                  # 启动交互式 TUI
moonlight hub                              # 启动 Daemon 并打开浏览器 Web UI
moonlight -p "你的问题"                     # 非交互单次提问
moonlight -p "你的问题" --output-format stream-json
moonlight -c                               # 续接最近会话
moonlight -r <session_id>                  # 恢复指定会话

# Daemon 管理
moonlight daemon start | stop | status | logs

# 环境体检与能力测试
moonlight doctor                           # 只读环境体检
moonlight capabilities                     # 展示四大板块能力卡片
moonlight test run --suite quick           # 无 GPU 快速自检
moonlight test run --suite full            # 完整串行实测

# 离线模型服务与直接推理
moonlight service list
moonlight service start <service_id>
moonlight service stop <service_id>
moonlight service preload <service_id>
moonlight service unload <service_id>
moonlight service logs <service_id>
moonlight service invoke <service_id> "<instruction>" --mode code|service|auto

# 外部 CLI 派单与任务
moonlight dispatch <cli> "<args>" [--cwd .] [--bg] [--json]
moonlight tasks list | show <id> | cancel <id>

# 知识库、记忆与自进化
moonlight kb search "<query>"
moonlight kb journal "<今日记录>"
moonlight memory list
moonlight evolve status
```

---

## 13. OpenAI 兼容接口与 MCP 接入

### 13.1 OpenAI 兼容 HTTP API

Moonlight Daemon 暴露标准 OpenAI 兼容端点，任何支持自定义 Base URL 的客户端（如 Cursor、Continue、Python `openai` SDK）均可接入：

- Base URL：`http://127.0.0.1:4800/v1`
- 端点：`GET /v1/models`、`POST /v1/chat/completions`（支持流式 SSE）

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:4800/v1", api_key="moonlight-local")
resp = client.chat.completions.create(
    model="moonlight-default",
    messages=[{"role": "user", "content": "Hello Moonlight!"}],
)
print(resp.choices[0].message.content)
```

### 13.2 MCP Server（stdio）

将 Moonlight 的工具与 CLI 派单能力作为 MCP Server 暴露给其他支持 MCP 的智能体：

```bash
/Users/chenxiang/Downloads/Git/moonlight/.venv/bin/moonlight mcp
```

---

## 14. 常见问题排查（FAQ）

1. **桌面 App 打开后没看到最新界面？**
   - 按 `Cmd + R` 强制从源刷新；或执行 `Moonlight → Restart Local Daemon`（`Cmd + Shift + R`）。
   - 修改前端代码后需运行 `cd web && npm run build`，修改 Swift 原生壳后需运行 `bash desktop/build_macos_app.sh --install`。
2. **在对话里调用 `media-cli` 提示 `Denied by Moonlight ApprovalFSM (mode=plan)`？**
   - 当前会话处于 `plan` 只读模式。将顶部栏模式切换为 **`accept-edits`** 后重试即可（弹窗确认后执行）。
3. **本地 `Qwen3.5-4B` / `9B` 显示 Offline 无法选中？**
   - 点击模型下拉框中该模型右侧的 **`Start`** 按钮等待拉起；若启动异常，运行 `.venv/bin/moonlight service logs qwen35-4b` 查看日志。
4. **如何确认所有依赖与环境健康？**
   - 运行 `.venv/bin/moonlight doctor` 查看硬件内存、5 套隔离 venv、权重文件、外部 CLI、Obsidian 与 API Key 状态。
5. **如何查看 Daemon 详细报错日志？**
   - 桌面端点击菜单 `Moonlight → Open Daemon Logs Folder`，或终端执行 `tail -n 100 ~/.moonlight/logs/daemon.log`。
