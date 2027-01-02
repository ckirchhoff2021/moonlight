# Moonlight 产品与技术规格说明书（SPEC）

> 本文档是 [`docs/BLUEPRINT.md`](BLUEPRINT.md) 的配套详细规格书，定义 Moonlight 的系统架构、数据契约、服务端口与 32GB 内存治理策略、外部 CLI 编排协议、Built-in 工具集、Web UI / CLI 交互规范以及分阶段验收标准。

---

## 1. 系统整体架构

```mermaid
flowchart TB
    subgraph Clients["多端交互层（共享同一状态机）"]
        TUI["CLI / TUI<br/>Typer + Rich / Textual<br/>(moonlight / -p / subcommands)"]
        WEB["Web Chat UI<br/>React + TS + Vite + Tailwind<br/>(三栏工作台 + Capabilities Hub)"]
        EXT["外部客户端 / 脚本<br/>(OpenAI 兼容 API / MCP)"]
    end

    subgraph Daemon["Moonlight Daemon (FastAPI, 127.0.0.1:4800)"]
        API["REST / WebSocket / SSE Gateway"]
        RT["Pluggable Agent Runtime<br/>(DeepAgents Default + Native Engine<br/>Model Router / Approval FSM / Checkpointer)"]
        STORE["SQLite State Store<br/>(~/.moonlight/moonlight.db)"]
        SUP["Local Service Supervisor<br/>(Venv 隔离启动 / 32GB 内存治理 / Idle Unload)"]
        DISP["CLI Dispatch Engine<br/>(Adapter Registry / Async Task Runner / Stream Parser)"]
        CAP["Capabilities Registry<br/>(Services / CLIs / Skills / Web Studios / Doctor)"]
        KBM["Knowledge & Memory Engine<br/>(Obsidian Vault / FAISS / Episodic Memory)"]
        EVO["Self-Evolution Engine<br/>(L1 Reflect / L2 Skill-Opt / L3 RSI & Harness-RL)"]
    end

    subgraph LocalBase["本地资源底座 (research-cli + Obsidian Vault + rsi-cli)"]
        SRV["离线推理服务<br/>Qwen3.5(:8103) / Embed(:8104)<br/>STT(:8101) / TTS(:8102)<br/>mflux(:8105) / TimeSeries(:8000)"]
        OBS["Obsidian 知识库<br/>(/Users/chenxiang/Downloads/knowledge/knowledge)"]
        SKL["Skills 目录 (18+ 技能)"]
        STU["Web Studios (16 个工坊)"]
        OUT["分类产物归档 (outputs/)"]
    end

    subgraph ExternalCLIs["本机外部 CLI 生态"]
        CLIS["media-cli / codex / agy / hermes / mas / obsidian"]
    end

    TUI <--> API
    WEB <--> API
    EXT <--> API
    API --> RT
    API --> SUP
    API --> DISP
    API --> CAP
    API --> KBM
    API --> EVO
    RT <--> STORE
    RT --> SUP
    RT --> DISP
    RT <--> KBM
    EVO <--> STORE
    EVO --> KBM
    SUP --> SRV
    KBM --> OBS
    KBM --> SRV
    DISP --> CLIS
    CAP --> SKL
    CAP --> STU
    RT --> OUT
    DISP --> OUT
```

### 1.1 核心设计原则

1. **Daemon-First Single Source of Truth**：无论从终端 CLI 还是浏览器 Web UI 发起对话、批准权限、启停离线模型或下发外部 CLI 任务，所有状态变迁都经 Daemon 落盘 SQLite，并通过事件总线（WebSocket / SSE）实时广播到所有已连接客户端。
2. **Zero-Friction Startup**：直接执行 `moonlight` 或 `moonlight hub` 时，如果本地 Daemon 未运行，CLI 自动在后台拉起 Daemon 并等待 `/health` 就绪；无需用户手动维护多终端进程。
3. **Graceful Degradation**：云端 API 不可用时，可一键切换至本地 `Qwen3.5-9B/4B-OptiQ`（`:8103`）继续离线工作；某个外部 CLI 未安装或认证过期时，仅在 Capabilities Hub 标灰并给出修复建议，不影响整体运行。

---

## 2. 可插拔 Agent Runtime 规格（DeepAgents 默认 + Native 可选）

### 2.0 双引擎架构设计（`AgentEngine` 协议）

为兼顾**成熟度/研发效率**与**本地小模型可控性**，Moonlight 在 Daemon 与具体推理引擎之间定义统一的 `AgentEngine` 抽象接口（输入消息与工作区上下文，输出标准化异步事件流），支持在 `config.toml` 或单会话中切换引擎：

| 引擎 | 定位 | 核心优势与底层实现 |
|---|---|---|
| **`deepagents`（默认推荐）** | 生产主力引擎 | 基于本机已验证的 `deepagents >= 0.7.34` + `langgraph-checkpoint-sqlite`：<br>• 开箱自带文件工具（`ls`/`read_file`/`write_file`/`edit_file`/`glob`/`grep`）、Shell（`execute`）与异步子代理（`AsyncSubAgent`）<br>• 原生支持 `skills=["..."]`（`SKILL.md` 渐进式加载）与 `memory=["..."]`（`AGENTS.md`）<br>• 原生支持 `permissions`（`FilesystemPermission`）与 `interrupt_on`（Human-in-the-Loop 审批暂停与恢复），可直接映射 Moonlight 的 `plan` / `accept-edits` / `auto` 三档模式<br>• 内置上下文摘要/长输出截断中间件与多厂商模型适配（`ChatOpenAI` / Anthropic / Gemini / 本地 OpenAI 兼容端点） |
| **`native`（轻量可选）** | 极简可控/离线调优引擎 | 无 LangChain/LangGraph 依赖的自研轻量异步 ReAct 循环：<br>• 适合面向本地 `Qwen3.5-4B/9B-OptiQ` 进行极简 System Prompt 与工具 Schema 裁剪（减少本地小模型上下文开销）<br>• 适合协议调试与轻量单元测试 |

**统一事件适配层（Event Adapter）**：`DeepAgentsEngine` 将 LangGraph/DeepAgents 的 `astream_events` / `interrupt` 状态翻译为第 2.2 节的标准 Moonlight 事件流，确保 Web Chat UI、TUI、SQLite 持久化与审批弹窗**完全解耦于底层引擎**。

### 2.1 API 选择、配置中心与按角色路由（Model & API Hub）

Moonlight 提供图形化（Web UI `Settings -> Models & APIs`）与命令行（`moonlight models` / `moonlight config`）统一的 API 与模型配置中心，配置存储于 `~/.moonlight/config.toml`（非敏感结构）与 `~/.moonlight/.env`（密钥，`0600` 权限，UI 脱敏显示）：

1. **多供应商 Provider 管理**：
   - 内置供应商模板：`OpenAI`、`Anthropic`、`Google Gemini`、`DeepSeek`、`火山方舟 Ark`、`OpenRouter`、`阿里云 DashScope`、`Custom OpenAI-Compatible`（自定义 `base_url` + `api_key` + `models`）以及 `Local MLX (Qwen3.5 OptiQ :8103)`。
   - 支持**一键测试连通性（Test Connection）**，返回首包延迟、可用模型列表与鉴权错误诊断；支持一键检测并选择性继承 `research-cli/.env` 中已有的密钥（如 `BRAIN_*`、`ARK_*`、`OPTIMIZER_*`、`TAVILY_*`、`IMAGE_GEN_*`、`VIDEO_GEN_*`）。
2. **按能力角色路由（Role-Based Routing）与 Fallback 降级链**：

| 能力角色 | 默认策略 | 可选后端（自由切换） |
|---|---|---|
| `brain`（主脑对话与规划） | 最强云端模型，支持单会话即时切换 + Fallback 备选链 | 云端各 Provider / 本地 `Qwen3.5-9B-OptiQ` |
| `lite`（轻量任务：标题、摘要、路由、记忆提炼） | 低延迟低成本模型 | 云端轻量模型（`LITE_*` / `SMALL_*`）或本地 `Qwen3.5-4B-OptiQ` |
| `optimizer`（自进化反思与 Skill Critic） | 强推理评测模型 | `OPTIMIZER_*` 或复用 `brain` |
| `vision`（视觉/多模态理解） | 多模态云端模型 | `VISION_*` / Gemini / GPT-4o / Claude |
| `embedding`（知识库与记忆向量化） | 优先本地离线零费用 | 本地 `Qwen3-Embedding-0.6B` (`:8104`) 或云端 `EMBED_*` |
| `image` / `video` / `speech` | 按需选择本地或云端 | 本地 `mflux(:8105)` / `STT(:8101)` / `TTS(:8102)` ↔ 云端 `media-cli` / Ark / 商业 API |
| `search`（联网搜索） | 配置 Key 时启用 | Tavily / 浏览器搜索 |

> 注：当 `brain` 主模型触发限流（429）、超时或网络断开时，Model Router 按用户配置的 Fallback 链自动切换备选 Provider（可配置最终兜底到本地 `Qwen3.5` 离线运行）。

### 2.2 执行循环与流式事件协议

Runtime 以显式异步状态机驱动每一轮 Turn：

```text
IDLE -> THINKING -> TOOL_CALL_PENDING -> [APPROVAL_WAITING] -> TOOL_RUNNING -> THINKING -> ... -> COMPLETED / CANCELLED / ERROR
```

所有客户端订阅统一 JSON 事件流（WebSocket `/ws/sessions/{session_id}` 或 SSE `/api/v1/sessions/{session_id}/events`）：

- `turn.started` / `turn.completed` / `turn.failed` / `turn.cancelled`
- `assistant.thinking.delta`（可折叠思考过程）
- `assistant.text.delta`（Markdown 流式正文）
- `tool.proposed` / `tool.approval_required` / `tool.approved` / `tool.rejected`
- `tool.started` / `tool.output.delta` / `tool.completed`
- `dispatch.task.created` / `dispatch.task.progress` / `dispatch.task.completed`
- `artifact.created`（图片、音频、视频、HTML、Diff、报告文件，带路径与 MIME）
- `service.status.changed`（离线推理服务状态与内存变化）

### 2.3 权限与审批状态机

支持三档模式（可在 UI 顶栏、CLI 启动参数 `--mode` 或会话内 `/mode` 实时切换）：

| 操作分类 | `plan`（只读） | `accept-edits`（默认） | `auto`（全自动） |
|---|---|---|---|
| 读取文件 / 搜索代码 / 列目录 / 查状态 | 自动放行 | 自动放行 | 自动放行 |
| 编辑/创建当前工作区文件 | **禁止** | 自动放行（附 Diff） | 自动放行 |
| 本地离线服务启停 / Built-in 离线推理 | **禁止** | 自动放行 | 自动放行 |
| 普通只读 Shell（如 `git status`, `ls`, `pytest`） | 仅白名单只读放行 | 自动放行 | 自动放行 |
| 写操作/高风险 Shell（删除、网络写、跨工作区修改） | **禁止** | **需审批** | 仅拦截危险黑名单（如 `rm -rf /`, `git push --force`） |
| 外部 CLI 派单（`codex` / `agy` / `media-cli` 收费或写操作） | **禁止** | **需审批**（用户显式 `@cli` 触发的只读查询可豁免） | 自动放行（带提示） |

审批决策支持三种动作：`Allow Once`、`Allow for Session (同类放行)`、`Deny（可附拒绝理由回传 Agent）`。

### 2.4 核心 Built-in 工具集

1. **Workspace & Shell**：`read_file`、`write_file`、`edit_file`（返回 Unified Diff）、`list_dir`、`search_files`（ripgrep/glob）、`run_shell`（带超时、后台任务化、输出截断）
2. **Planning, Memory & Knowledge Base**：
   - `update_plan`（结构化步骤进度）
   - `memory_search` / `memory_save` / `memory_update` / `memory_delete`（多层长期记忆透明读写）
   - `kb_locate` / `kb_search` / `kb_read_section` / `kb_write_note` / `kb_append_daily`（默认对接本地 Obsidian 知识库，遵循四层渐进查询协议与 YAML Frontmatter 规范）
   - `evolution_reflect` / `evolution_propose_skill_patch`（触发 L1 经验提炼与 L2 轨迹分析提案）
3. **Offline Inference（Built-in 离线能力）**：
   - `local_stt(audio_path, language?)` → 调用 `:8101` SenseVoiceSmall
   - `local_tts(text, mode, ref_audio?, ref_text?, instruct?)` → 调用 `:8102` CosyVoice2/3
   - `local_image_gen(prompt, image_path?, size?, steps?)` → 调用 `:8105` Qwen-Image-2.1-mflux-q4
   - `local_embed(texts, is_query?)` → 调用 `:8104` Qwen3-Embedding-0.6B
   - `local_forecast(series, horizon, model="timesfm3-mlx")` → 调用 `:8000` TimesFM/Chronos
4. **CLI Dispatch & Subtasks**：
   - `list_local_clis()` / `dispatch_cli_task(cli_name, prompt_or_args, cwd?, background=False)`
   - `get_task_status(task_id)` / `cancel_task(task_id)`
   - `spawn_subagent(role, prompt)`（复用自身轻量 Runtime 执行独立子任务）
5. **Skills & Web**：`load_skill(skill_name)`、`open_studio(studio_name)`、`web_search`（配置搜索 Key 时启用）

---

## 3. 本地离线推理 Service Supervisor 与 32GB 内存治理

### 3.1 服务注册表与端口规划

所有本地推理服务均以独立子进程托管，严格指定所属虚拟环境与工作目录（`RESEARCH_CLI_ROOT`）：

| Service ID | 能力类别 | 模型权重 (`checkpoints/`) | 隔离环境 | 端口 | 预估峰值内存 | 互斥级别 | 默认 Idle Unload |
|---|---|---|---|---|---|---|---|
| `qwen35-9b` | LLM（离线主脑） | `Qwen3.5-9B-OptiQ-4bit` | `.venv-optiq` | `8103` | ~7.5 GB | **Heavy**（与 `qwen35-4b` 端口互斥） | 15 min |
| `qwen35-4b` | LLM（轻量离线） | `Qwen3.5-4B-OptiQ-4bit` | `.venv-optiq` | `8103` | ~3.8 GB | **Medium**（与 `qwen35-9b` 端口互斥） | 15 min |
| `mflux-image` | 文生图 / 图生图 | `Qwen-Image-2.1-mflux-q4` | `.venv-mflux` | `8105` | ~8.0–10.0 GB | **Heavy** | 10 min |
| `embedding` | 文本向量化 | `Qwen3-Embedding-0.6B-bf16` | `.venv` | `8104` | ~1.5 GB | Light | 30 min |
| `stt` | 多语种语音识别 | `SenseVoiceSmall` | `.venv-tts` | `8101` | ~1.0 GB | Light | 30 min |
| `tts` | 声音克隆/合成 | `CosyVoice3-0.5B-fp16` / `CosyVoice2` | `.venv-cosyvoice` | `8102` | ~1.8 GB | Light | 20 min |
| `timeseries` | 时序预测 | `timesfm3-mlx` / `tsfm25` / `chronos2` | `.venv` | `8000` | ~2.5 GB | Medium | 20 min |

> 注：Moonlight Daemon 本身监听 `127.0.0.1:4800`，避免与 `agy --hub` (`:4400`)、`research-cli api_server` (`:8322`)、Streamlit (`:8501`) 及现有 Web Studio (`:8899`/`8900` 等) 冲突。

### 3.2 `mflux` 离线生图服务补齐（`:8105`）

`research-cli` 目前仅有 CLI 技能 `skills/local-image-generator` 而无常驻 HTTP 服务。Moonlight 在 `moonlight/services/mflux_worker.py` 提供轻量 FastAPI 包装，由 `RESEARCH_CLI_ROOT/.venv-mflux/bin/python` 启动，提供与 `stt_server`/`tts_server` 对齐的接口：
- `GET /health`（状态、是否常驻模型、峰值内存）
- `POST /load` / `POST /unload`（显式加载与释放 MLX Metal 缓存）
- `POST /generate`（文生图 / 图生图，返回归档后的图片路径、参数与耗时）

### 3.3 32GB Apple M1 Pro 内存治理规则

1. **预算上限**：默认设置 `local_models_memory_budget_gb = 16.0`（为 macOS 系统、浏览器、IDE 与外部 CLI 预留至少 16GB 空间，可在 `config.toml` 调整）。
2. **启动前预检**：拉起任一服务前，Supervisor 统计当前活跃本地模型估算占用 + 系统实时可用内存（`psutil`）。若超预算：
   - 若存在处于空闲态（无活跃请求）的 Heavy 服务（如 `qwen35-9b` 与 `mflux-image` 同时请求），默认执行 **LRU 自动卸载（`/unload` 或停止进程）** 并通知前端；
   - 若所有占用服务均正在执行推理，则排队等待或返回明确的内存不足预警，禁止强行 OOM。
3. **Lazy Start 与 Idle Auto-Unload**：
   - Agent 调用任意 `local_*` Built-in 工具时，Supervisor 自动检测对应端口健康状态；若未运行则拉起并等待 `/health` 就绪，过程向前端推送进度提示。
   - 后台守护协程每 30 秒检查各服务 `last_used_at`，超过各自 `idle_unload_minutes` 自动调用 `/unload`（支持热卸载的服务）或优雅 `SIGTERM` 停止进程。

---

## 4. 外部本地 CLI 注册与任务下发协议

### 4.1 声明式 CLI Adapter 结构

每个外部 CLI 在 `moonlight/dispatch/adapters/` 中以声明式规格 + 轻量解析器定义（并支持用户在 `~/.moonlight/clis.toml` 追加自定义 CLI）：

```toml
[cli.codex]
aliases = ["codex-cli"]
binary = "codex"
category = "coding-agent"
description = "OpenAI Codex CLI — 代码实现、重构与自动化代码审查"
health_cmd = ["codex", "--version"]
dispatch_mode = "non_interactive"
default_args = ["exec"]
supports_streaming = true
requires_approval_in_accept_edits = true
```

### 4.2 内置 6 个 CLI 适配要点

| CLI | 探测与健康检查 | 任务下发方式 | 输出解析与产物回流 |
|---|---|---|---|
| `media-cli` | `media-cli --json doctor` & `media-cli --json capabilities` | 子命令路由（`image`/`video`/`drama`/`audio`）并强制附带 `--json`；同步支持 `media-cli mcp` 桥接 | 解析标准 JSON Envelope，自动提取生成的图片/视频/音频文件路径并注入会话 `artifact.created` 事件 |
| `codex` (`codex-cli`) | `codex --version` / `codex doctor` | `codex exec "<prompt>"`（指定 `cwd` 为当前项目工作区）；代码审查走 `codex review` | 实时转发 stdout/stderr 流式日志，任务完成后汇总变更文件列表与最终结论 |
| `agy` (`antigravity-cli`) | `which agy` / 探活 | `agy -p "<prompt>" --output-format stream-json`（透传工作区与可选 `--mode`/`--model`） | 逐行解析 NDJSON `stream-json` 事件，映射为 Moonlight 统一任务进度卡片 |
| `hermes` (`hermes-cli`) | `hermes --version` | 非交互模式执行任务或通过 `hermes-acp` 协议桥接 | 流式日志捕获 + 终态输出摘要回传主会话 |
| `mas` | 检查 `~/.local/bin/mas` 可执行 | 下发多智能体研究/协作任务 | 实时日志流 + 提取产出报告路径 |
| `obsidian` | `obsidian` 可用性检测 | 执行本地知识库读写/检索命令 | 返回结构化文本/笔记链接 |

### 4.3 双模式派单体验

- **用户显式派单**：
  - Web UI / TUI 对话框输入 `@codex 帮我给 auth 模块补齐单测` 或 `@media-cli 生成一段赛博朋克雨夜 5 秒视频`；
  - 或命令行直调 `moonlight dispatch codex "..." --bg`。
- **主 Agent 自动路由**：
  - 主 Agent 在系统提示中实时获得当前可用 CLI 及其能力标签摘要；
  - 当任务明显更适合由专项 CLI 完成（如 Seedance 视频/短剧制作 → `media-cli`，大型独立代码审查/重构分支 → `codex`/`agy`），主 Agent 调用 `dispatch_cli_task`（在 `accept-edits` 模式下先弹出审批卡片显示完整命令与目标工作区，用户批准后执行）。
- **异步任务生命周期**：所有 CLI 任务落盘 `tasks` 表（`queued` / `running` / `succeeded` / `failed` / `cancelled`），支持后台并行、随时查看实时终端流、一键中止（`SIGINT` → `SIGTERM` → `SIGKILL` 优雅降级）与重试。

---

## 5. Capabilities Hub（本地能力中心与卡片说明规范）

Web UI（独立标签页 / 侧边栏入口）与 CLI（`moonlight capabilities`，支持 Rich 卡片面板与 `--json`）统一以**信息完备的说明卡片**呈现四大板块，让用户一眼看懂“有什么、干什么用、状态是否就绪、怎么调用”：

### 5.1 离线推理服务卡片（Offline Service Cards）

- 顶部展示本机硬件与统一内存仪表盘（已用 / 总计 32GB / 本地模型预算条）。
- 每张服务卡片包含：
  - **头部**：服务名 + 能力标签（LLM / 生图 / STT / TTS / Embedding / 时序预测）+ 状态灯（Stopped / Loading / Ready / Unloaded）
  - **说明区**：底层模型权重名、隔离 venv、端口、预估/实时内存占用、空闲自动卸载倒计时与一句话能力说明
  - **操作栏**：`一键启动 / 停止`、`预加载 / 释放显存 (Unload)`、`查看日志`、`Smoke Test`

### 5.2 本地外部 CLI 说明卡片（External CLI Cards）

每张外部 CLI 卡片由声明式 Adapter 元数据 + 实时探活（`--version` / `doctor` / `capabilities`）自动组装，包含以下固定结构：

- **头部标识**：CLI 图标 + 标准名称 + **兼容别名徽章**（如 `codex` / `codex-cli`、`agy` / `antigravity-cli`、`hermes` / `hermes-cli`）+ 实时健康状态灯（Ready / 需登录 / 未安装）+ 版本号与本地可执行路径
- **能力与职责说明**：
  - 一句话定位与**核心适用场景**（如 `media-cli`：文生图/图编辑/Seedance 2.6 视频/短剧/CosyVoice 声音克隆；`codex`：仓库级代码实现/重构/Review）
  - **能力标签 chips**（如 `streaming`、`--json`、`MCP`、`background-task`、`code-review`、`video-gen`）
  - **权限与费用提示**：明确标注在 `accept-edits` 模式下是否触发审批、是否消耗外部云端额度
  - **典型调用示例（Examples）**：提供 2–3 条可直接点击复用的自然语言或 `@cli` 示例（如 `@media-cli 生成一段 5 秒赛博朋克雨夜视频`、`@codex 审查当前分支改动`）
- **交互操作栏**：
  - `快捷派单`（打开带预设参数表单的派单抽屉）
  - `@cli 填入对话`（在主聊天框自动插入 `@<cli>` 前缀）
  - `运行 Doctor 体检`（展开实时诊断结果）
  - `任务记录`（跳转该 CLI 的运行中与历史任务流）

### 5.3 本地 Skills 说明卡片（Skill Cards）

自动扫描合并 `~/.moonlight/skills/`、`moonlight/skills/` 与 `RESEARCH_CLI_ROOT/skills/`（正确展开 `tech-reports-skills/` 下 6 个子技能，并自动解析每个 `SKILL.md` 的 YAML Frontmatter + 正文元数据），每张技能卡片包含：

- **头部标识**：技能名称 + **领域分类标签**（离线推理 / 图像视频 / 语音播客 / 科研报告 / 知识检索 / 开发效率）+ 来源标记（`research-cli` / `moonlight` / `user`）+ 依赖就绪状态灯（校验对应 venv、checkpoint 或 `.env` 密钥是否齐全）
- **能力与使用说明**：
  - **核心简介**（提炼自 Frontmatter `description`）
  - **何时触发 / 适用场景**（清晰说明什么任务会自动或建议命中该技能）
  - **依赖与路由分工提示**：显式标出所需隔离环境/模型（如 `.venv-mflux` + `Qwen-Image-2.1`）以及与相似技能的区分（如 `local-image-generator` 离线零费用 vs `image-generator` 云端精修；`picture-book` HTML 精排图册 vs `picture-book-creator` 儿童绘本）
  - **示例提示词（Prompt Examples）**：1–2 条可一键带入对话框的示例任务
- **交互操作栏**：
  - `在对话中启用`（挂载/插入 `@skill:<name>`）
  - `预览完整 SKILL.md`（侧滑抽屉渲染完整 Markdown 规范）
  - `一键试用示例`（自动带入示例 Prompt 开始对话）
- 顶部支持**关键词搜索、按领域分类筛选、按“本地离线 / 云端依赖 / 已就绪”过滤**。

### 5.4 Web Studios 卡片启动器（Web Studio Cards）

- 自动发现 `RESEARCH_CLI_ROOT/web/` 下 16 个工坊（`media_lab`、`local_ai_hub`、`drama_studio`、`image_studio`、`podcast_studio`、`picturebook_studio`、`speech_studio`、`voice_companion`、`knowledge_studio`、`math_studio`、`english_studio`、`timeseries_studio`、`threejs_studio`、`gallery3d_studio`、`billiards_studio`、`music_viz_studio`），按四大分组（门户综合 / 多媒体创作 / 知识科研 / 3D 交互）以卡片展示工坊说明、端口与运行状态。
- 操作栏支持：`一键拉起 / 停止`、`新标签页打开`、`Moonlight 内嵌 iframe 打开`。

### 5.5 本机核心能力实时测试中心（Live Capability Testing）

Capabilities Hub 与 CLI 均内置**“展示即测试”**能力，确保本机所有离线模型、外部 CLI、Skills、Obsidian 知识库、自进化引擎与云端 API 均随时可验证：

1. **逐卡片一键实测（Per-Card Test）**：
   - **离线模型卡片**：发送微负载实测并返回耗时、吞吐/内存增量与可视化预览——`Qwen3.5`（TTFT & tok/s）、`Qwen3-Embedding`（向量维度 & 样例相似度）、`SenseVoiceSmall STT`（内置样例音频或上传音频转写）、`CosyVoice2/3 TTS`（短句合成并内联试听 + RTF）、`mflux`（`fast` 档低步数生图预览）、`TimesFM/Chronos`（样例序列预测曲线）。
   - **外部 CLI 卡片**：运行实时健康探针（`media-cli --json doctor` / `codex doctor` / `agy` / `hermes --version` / `mas` / `obsidian`），输出通过项与修复建议。
   - **Skills 卡片**：校验依赖 venv / checkpoint / `.env` 密钥就绪度，支持一键干跑（Dry-Run）或带入示例 Prompt 验证触发。
   - **知识库 / 自进化 / API 卡片**：测试 Obsidian 索引与语义检索命中、测试 `skill-optimizer` / `rsi-cli` 离线 demo / `harness_rl` 环境导入、测试各角色 API 端点首包延迟与鉴权。
2. **一键全量体检与测试套件（Quick Check & Full Live Test）**：
   - **`Quick Check`（快速无 GPU 体检，<5s）**：并行校验 5 套 venv、模型权重路径、6 个外部 CLI、Obsidian Vault、自进化底座及各分级 API Key 连通性，输出绿/黄/红状态矩阵与 JSON/Markdown 报告。
   - **`Full Live Smoke Test`（端到端真实推理测试）**：按 32GB 内存预算**串行编排**拉起并实测离线模型与外部能力（测试完自动释放 Heavy 模型避免 OOM），实时流式回报每项通过状态、指标与输出样例。

---

## 6. 知识库、多层记忆与自进化引擎规格

### 6.1 知识库子系统（默认挂载本地 Obsidian Vault）

Moonlight 原生内置知识库引擎，支持挂载多个本地 Markdown 知识库，并**默认挂载用户本地 Obsidian 知识库**：

- **默认挂载配置**（`~/.moonlight/config.toml`）：
  - `name = "obsidian-personal"`
  - `path = "/Users/chenxiang/Downloads/knowledge/knowledge"`
  - `vault_id = "b18e201d8ad48da3"`
  - `index_file = "research/索引.md"`
  - `daily_dir = "daily"`（按 `YYYY/YYYY-MM/YYYY-MM-DD.md` 与 `templates/日记模板.md` 归档）
- **四层渐进式查询协议（严格遵守，避免把整库长文塞爆上下文）**：
  1. **L1 路由定位**：先读 `research/索引.md` 或扫描各笔记 YAML Frontmatter（`title` / `category` / `tags`），定位 1–2 篇候选文档；
  2. **L2 混合检索与大纲定位**：结合 `obsidian search` / `ripgrep` 关键词检索与**本地 `Qwen3-Embedding-0.6B`（`:8104`）+ FAISS 增量语义索引**，定位命中的章节标题与行号；
  3. **L3 局部行段精读**：仅按行号范围读取目标章节正文；
  4. **L4 双链与图表按需展开**：仅在必要时沿 `[[双向链接]]` 或读取单张关联图表 PNG，并在回答中显式标注来源笔记与章节标题。
- **写回与日记维护**：
  - 支持通过对话或 `/daily` 快捷记录当日工作进展到 `daily/YYYY/YYYY-MM/YYYY-MM-DD.md`；
  - 新建调研笔记自动填充合规 YAML Frontmatter（`title` / `category` / `date` / `status` / `images` / `tags`）并更新索引；
  - 重命名/移动笔记优先走 `obsidian` CLI 以保护双链不断裂。

### 6.2 多层记忆系统（Transparent Multi-Layer Memory）

| 层级 | 存储位置 | 生命周期与作用 |
|---|---|---|
| **工作记忆（Working Memory）** | SQLite / LangGraph Checkpointer | 当前会话消息、工具调用状态与 `/compact` 自动压缩摘要 |
| **情景记忆（Episodic Memory）** | `~/.moonlight/moonlight.db`（`memories` 表 + 本地向量索引） | 自动记录并召回过往任务的**成功经验、失败根因、用户纠正与避坑规则**（带来源会话 ID、置信度、命中次数与时间戳） |
| **用户画像与偏好（User Profile）** | `~/.moonlight/memory/USER_PROFILE.md` | 用户的编码风格、偏好模型、语言/输出习惯与常用工作流 |
| **项目级记忆（Project Memory）** | `<workspace>/AGENTS.md` & `.moonlight/memory.md` | 按当前工作区自动加载的仓库规范、架构约定与上下文 |
| **知识库沉淀（Archive to KB）** | Obsidian Vault（`research/` & `daily/`） | 支持一键把高价值会话总结或记忆条目归档成永久 Obsidian 笔记 |

- **全透明可控**：Web UI（`Knowledge & Memory` 页面）与 CLI（`moonlight memory list|search|add|edit|pin|delete`）支持浏览、全文/语义搜索、手动编辑、置顶高优先级规则和删除过期记忆，杜绝不可见的黑盒污染。

### 6.3 自进化引擎（Self-Evolution Engine — 三层带安全护栏）

Moonlight 采用**分层、可验证、可回滚、人机共治**的自进化架构，避免无护栏自改导致能力退化或奖励劫持：

| 进化层级 | 进化对象 | 触发方式与核心机制 | 安全护栏与晋升门禁 |
|---|---|---|---|
| **L1 经验与记忆反思** | Episodic Memory、`USER_PROFILE.md`、项目避坑规则 | 任务完成后或用户纠正时，手动触发 `/learn` 或后台低打扰反思（由 `lite`/`optimizer` 模型执行），提取结构化“触发条件 → 正确做法 → 反例教训” | 默认生成待确认提案卡片（用户一键 `Accept / Edit / Reject`）；每次写入保留快照可撤销 |
| **L2 轨迹驱动 Skill / Prompt 优化** | 本地 `SKILL.md`、System Prompt 片段、CLI Adapter 模板 | 自动记录 Agent 执行轨迹（Trajectory：工具调用序列、报错堆栈、重试步数、耗时、用户显式赞/踩反馈）；定期或按需运行 `moonlight evolve skill <name>`（复用 `skill-optimizer` 思路），基于真实失败轨迹诊断根因并生成候选补丁（Diff） | 必须通过样例集回归评测（对比旧版 vs 新版成功率与步数），展示完整 Diff 与指标对比，**经用户审批后才覆写并打版本标签（支持一键 Rollback）** |
| **L3 递归代码与本地模型自改进** | 算法/工具代码模块、本地 `Qwen3.5` 策略权重 | 深度桥接本机两大已有引擎：<br>• **`rsi-cli`**（`/Users/chenxiang/Downloads/Git/deep-mind/rsi-cli`）：SQLite 演化档案库 + 血缘谱系 + Pareto 前沿 + Train/Val/Holdout 三切分防过拟合 + UCB1 Meta-Optimizer<br>• **`research-cli/harness_rl`**：在 `.venv-optiq` 下基于积累的高质量轨迹对本地 `Qwen3.5-4B/9B` 执行 Apple Silicon MLX 小批量 GRPO 强化学习 | 强制执行 AST 静态安全审计、隔离 Git worktree / 子进程沙箱测试、Holdout 留出集门禁、算力/费用预算上限与 **HITL 人工合并审批**，严禁直接修改运行中的主分支代码 |

---

## 7. Web Chat UI 与 CLI/TUI 交互规格

### 7.1 Web Chat UI（对标 Antigravity / Codex）

采用三栏响应式深色/浅色主题工作台：

- **左栏（Navigation & Sessions）**：
  - 顶部工作区（Project CWD）切换器；
  - 全局导航：`Chat`、`Capabilities Hub`、`Knowledge & Memory`、`Evolution`、`Tasks`、`Settings (Models & APIs)`；
  - 会话列表：新建、搜索、置顶、重命名、归档、按工作区分组；
  - 左下角常驻**本地服务与内存迷你状态胶囊**（点击直达 Capabilities Hub）。
- **中栏（Conversation Stream）**：
  - 顶部条：当前模型选择器（支持按 Provider / 本地 Qwen3.5 快速切换 + 引擎切换 `deepagents`/`native`）、权限模式开关（`plan` / `accept-edits` / `auto`）、Token 用量与 `/compact` / `/learn` 快捷按钮；
  - 消息流：
    - 可折叠思考链（Thinking Block）；
    - 工具调用时间线卡片（支持代码文件彩色 Diff 对比、Shell 实时输出折叠、外部 CLI 派单实时进度与日志、Obsidian 知识库引用溯源卡片）；
    - 内联权限审批卡片（明确展示命令/改动与 Allow Once / Session / Deny）；
    - 多媒体内联渲染（图片灯箱、音频播放器、视频播放器、Markdown 表格、Mermaid 图表、代码块一键复制）+ 消息反馈按钮（👍/👎 供 L2 自进化轨迹打标）。
  - 底部输入框：支持 `/` 斜杠命令补全（`/mode`, `/model`, `/dispatch`, `/skill`, `/service`, `/kb`, `/daily`, `/learn`, `/evolve`, `/compact`, `/clear`）、`@` 引用补全（`@file`, `@cli`, `@skill`, `@service`, `@kb`, `@memory`）、拖拽上传图片/音频/文档附件、停止生成按钮。
- **右栏（Inspector Drawer，可折叠）**：
  - `Artifacts`：本会话生成的所有图片、音频、视频、HTML 报告、文档预览与快捷打开；
  - `Files Changed`：本会话修改的 Git Diff 汇总；
  - `Active Tasks`：当前后台 Shell、外部 CLI 与自进化评测任务实时状态；
  - `Context & Memory`：本次对话命中的知识库引用与情景记忆条目。

**新增核心管理视图**：
- **`Knowledge & Memory` 视图**：左侧浏览已挂载知识库树（默认选中本地 Obsidian Vault 的 `research/` 与 `daily/`）及快捷写日记入口，右侧提供混合语义搜索、笔记 Markdown 预览与透明记忆管理表（搜索/编辑/置顶/删除）。
- **`Evolution` 视图**：展示 L1 待确认反思提案、L2 Skill 轨迹健康度与优化 Diff/回归对比、L3 `rsi-cli` 演化谱系/Pareto 前沿与 `harness_rl` 训练任务状态，以及历史版本一键回滚。
- **`Settings -> Models & APIs` 视图**：图形化管理全部云端/本地 API Provider（增删改、脱敏密钥、Test Connection 延迟测速）、按能力角色（`Brain`/`Lite`/`Optimizer`/`Vision`/`Embed`/`Media`/`Search`）下拉绑定模型与 Fallback 降级链、配置 32GB 内存预算与知识库挂载路径。

### 7.2 终端 CLI / TUI 命令设计

安装后暴露全局命令 `moonlight`（建议软链至 `~/.local/bin/moonlight`）：

```bash
# 1. 交互式终端 TUI（默认连入或自动拉起 Daemon）
moonlight                              # 启动交互式 TUI（当前目录为工作区）
moonlight -c / --continue              # 续聊最近会话
moonlight -r <session_id>              # 恢复指定会话
moonlight --model local/qwen35-9b      # 指定本地离线模型启动
moonlight --mode plan|accept-edits|auto

# 2. 非交互打印模式（对齐 agy -p / codex exec，便于脚本与其他 Agent 嵌套调用）
moonlight -p "分析当前仓库架构" --output-format text|json|stream-json

# 3. Daemon 与 Web Chat UI 管理
moonlight hub [--port 4800] [--open]   # 启动 Daemon 并打开浏览器 Web UI
moonlight daemon start|stop|status|logs

# 4. 本地核心能力展示、体检与实测
moonlight doctor                                           # 静态环境、venv、权重、CLI、Obsidian 与 Key 体检
moonlight capabilities [--json]                            # 以 Rich 卡片/JSON 列出全部离线服务、CLI、Skills 与 Studios
moonlight test capabilities [--quick|--full|--target <id>] # 一键实测本机核心能力（含延迟、吞吐与诊断报告）
moonlight service list|start|stop|preload|unload <service_id>
moonlight studio list|start|stop <studio_id>

# 5. 外部 CLI 任务下发与队列管理
moonlight dispatch <cli> "<prompt>" [--cwd .] [--bg]
moonlight tasks list|logs|cancel <task_id>

# 6. 模型与 API 配置中心
moonlight models list|test|set-role <role> <provider/model>
moonlight config show|set|import-env

# 7. 知识库（默认 Obsidian）、记忆与自进化
moonlight kb list|search "<query>"|reindex|daily "<entry>"
moonlight memory list|search "<query>"|add|delete <id>
moonlight evolve reflect|skill <skill_name>|rsi <project>|history|rollback <version_id>
```

---

## 8. Daemon API 契约与持久化存储

### 8.1 Daemon 核心端点（`http://127.0.0.1:4800`）

| 分组 | 端点 | 说明 |
|---|---|---|
| 健康与能力测试 | `GET /health`, `GET /api/v1/doctor`, `GET /api/v1/system/memory`, `POST /api/v1/capabilities/test`, `WS /ws/tests/{run_id}` | 服务存活、环境体检、32GB 统一内存状态、单卡/全量能力实时测试流 |
| 会话与对话 | `GET/POST /api/v1/sessions`, `GET/PATCH/DELETE /api/v1/sessions/{id}`, `POST /api/v1/sessions/{id}/messages`, `POST /api/v1/sessions/{id}/cancel`, `WS /ws/sessions/{id}` | 多会话 CRUD、发送消息、中止生成、实时双向事件流 |
| 权限审批 | `POST /api/v1/sessions/{id}/approvals/{approval_id}` | 提交 `allow_once` / `allow_session` / `deny` |
| 模型与 API 配置 | `GET/PUT /api/v1/providers`, `POST /api/v1/providers/{id}/test`, `GET/PUT /api/v1/routing` | 多 Provider 配置、连通性测速、按角色模型路由与 Fallback |
| 离线服务 | `GET /api/v1/services`, `POST /api/v1/services/{id}/{start\|stop\|preload\|unload}`, `GET /api/v1/services/{id}/logs` | Service Supervisor 全生命周期控制 |
| CLI 派单与任务 | `GET /api/v1/clis`, `POST /api/v1/dispatch`, `GET /api/v1/tasks`, `GET /api/v1/tasks/{id}`, `POST /api/v1/tasks/{id}/cancel`, `WS /ws/tasks/{id}` | 外部 CLI 能力探测、派单与异步任务观测 |
| Skills & Studios | `GET /api/v1/skills`, `GET /api/v1/studios`, `POST /api/v1/studios/{id}/{start\|stop}` | 能力中心卡片数据与 Studio 启停 |
| 知识库与记忆 | `GET/POST /api/v1/kb/mounts`, `POST /api/v1/kb/search`, `POST /api/v1/kb/reindex`, `POST /api/v1/kb/daily`, `GET/POST/PATCH/DELETE /api/v1/memories` | 默认 Obsidian Vault 检索/日记写入、多库挂载与记忆 CRUD |
| 自进化引擎 | `GET /api/v1/evolution/proposals`, `POST /api/v1/evolution/reflect`, `POST /api/v1/evolution/skill-opt`, `POST /api/v1/evolution/proposals/{id}/{approve\|reject\|rollback}` | L1/L2/L3 自进化提案、Diff 审批与版本回滚 |
| OpenAI 兼容 | `POST /v1/chat/completions`, `GET /v1/models` | 供第三方工具/脚本无缝对接 Moonlight Agent |

### 8.2 `~/.moonlight/` 运行态目录与配置优先级

```text
~/.moonlight/
├── config.toml         # 主配置（RESEARCH_CLI_ROOT、Obsidian Vault 挂载、端口、Provider/角色路由、内存预算、默认权限模式）
├── .env                # Moonlight 独立密钥（优先读取，权限 0600，绝不写进日志/DB）
├── clis.toml           # 用户自定义/覆写的外部 CLI Adapter 配置
├── moonlight.db        # SQLite（sessions / messages / events / tasks / approvals / artifacts / memories / traces / evolution_proposals）
├── memory/             # 长期用户画像（USER_PROFILE.md）与情景记忆 Markdown/向量索引
├── kb_index/           # 知识库增量 FAISS 语义索引（基于本地 Qwen3-Embedding-0.6B）
├── evolution/          # 自进化快照、Skill 版本归档与评测 Trace 报告
├── skills/             # 用户自定义全局 Skills
└── logs/               # Daemon、离线服务与外部 CLI 任务日志文件
```

**环境变量加载优先级**：
1. 当前进程显式环境变量
2. `~/.moonlight/.env` 与 `moonlight/.env`
3. 白名单回退继承 `RESEARCH_CLI_ROOT/.env`（如 `BRAIN_API_*`、`OPENAI_*`、`GEMINI_*`、`ANTHROPIC_*`、多媒体生成 Key 等；不污染无关变量）

**产物归档规则**：
- 代码修改与项目文件：直接写入当前会话绑定的工作区（`session.cwd`）。
- 生成的多媒体与研究产物（图片、音频、视频、报告、图册）：默认按类别自动归档至 `outputs_root`（默认指向 `/Users/chenxiang/Downloads/Git/research-cli/outputs`，延续其既有分类目录规范，可在 `config.toml` 修改），并在会话 `artifacts` 表记录绝对路径以便前端预览与回溯。

---

## 9. 分阶段验收标准（Milestones & Acceptance Criteria）

| 阶段 | 核心交付 | 验收标准（Definition of Done） |
|---|---|---|
| **M0 骨架与底座** | `pyproject.toml`、`config.py`、`~/.moonlight/`、`moonlight doctor` | 运行 `moonlight doctor` 能正确识别本机 32GB M1 Pro、`research-cli` 5 套 venv、全部 `checkpoints/`、本地 Obsidian Vault、6 个本地 CLI 与 API Keys 健康状态；`pytest` 框架就绪 |
| **M1 Daemon + Runtime + CLI** | FastAPI Daemon、SQLite 存储、`AgentEngine` 抽象 + `deepagents` 默认引擎（含 `permissions` / `interrupt_on` 审批与 `native` 切换口）、按角色 Model Router、TUI & `-p` 模式 | 可通过 `moonlight` TUI 多轮对话完成读写文件与 Shell 执行；`accept-edits` 下危险命令能触发 `interrupt_on` 审批；`moonlight -p "..." --output-format stream-json` 正常输出合法 NDJSON |
| **M2 离线推理与内存治理** | Service Supervisor、`:8105` mflux 包装、32GB 内存守卫、Idle Unload、Built-in 离线工具 | CLI 一键启停 `stt`/`tts`/`qwen35`/`embedding`/`timeseries`/`mflux`；Agent 调用 `local_stt` / `local_image_gen` 时自动 Lazy Start；同时请求 `qwen35-9b` 与 `mflux-image` 触发内存预算保护；可切换 `local/qwen35-9b` 纯离线对话 |
| **M3 外部 CLI 任务下发** | 6 个声明式 CLI Adapter、异步 Task Runner、`@cli` & 自动路由、流式日志与取消 | 在会话中用 `@media-cli`、`@codex`、`@agy` 成功派单并实时看到流式进度；后台任务可中途 `cancel`；生成的媒体文件自动作为 Artifact 归档回传 |
| **M4 Web Chat UI、Hub 与 API 配置中心** | React/Vite 三栏工作台、审批流/Diff/Artifact 预览、Capabilities Hub 四板块说明卡片 + 实时能力测试中心、Settings Models & APIs 配置中心 | `moonlight hub` 拉起浏览器界面，与 CLI 实时共享同一会话消息流；Capabilities Hub 完整渲染离线服务/CLI/Skills/Studio 卡片并支持单卡 Smoke Test 与一键 Quick/Full 能力测试；Settings 可新增/测速 Provider 并按角色切换云端/本地模型 |
| **M5 知识库、记忆、自进化与发布** | 默认挂载本地 Obsidian 知识库（四层渐进检索 + 本地 Embedding 混合索引 + 日记读写）、多层记忆面板、L1/L2/L3 带护栏自进化引擎、MCP 互通、`/compact` 与全局 `moonlight` 安装 | 对话中通过 `@kb` 可精准引用本地 Obsidian 笔记章节并支持 `/daily` 写日记；记忆面板可检索/编辑/删除情景记忆；`/learn` 与 `moonlight evolve skill` 生成可审批/可回滚的优化提案并能桥接 `rsi-cli`；全套自动化测试通过 |
