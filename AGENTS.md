# Moonlight — Project Blueprint & Agent Guidelines

> 完整产品规格、协议契约、端口与内存预算表、UI/CLI 交互细则与分阶段验收标准见 [`docs/SPEC.md`](docs/SPEC.md)。修改架构或新增核心模块前，必须先查阅 `docs/SPEC.md`。

## 1. 核心愿景与产品定位

**Moonlight** 是一个面向 Apple Silicon 本地工作站、体验对标 **Antigravity / Codex** 的通用智能体平台，以**统一本地 Daemon** 同时驱动**终端 CLI/TUI** 与**浏览器 Web Chat UI**。

除通用编码与科研 Agent 能力外，Moonlight 将本机已沉淀的**本地离线推理模型**、**外部 Agent/多媒体 CLI**、**领域 Skills**、**本地 Obsidian 知识库**与 **Web Studio 工坊**整合为可视、可控、可一键拉起且可被 Agent 原生调度的 **Built-in 本地核心能力**，并内置**多层记忆、API 路由配置中心与带护栏的自进化闭环**。

## 2. 已锁定的核心架构决策

| 维度 | 决策 |
|---|---|
| **系统形态** | 统一本地 Daemon 架构（对标 `agy --hub` / `codex app-server`），默认监听 `127.0.0.1:4800`，同时驱动 CLI/TUI 与 Web Chat UI，跨端共享会话、任务队列与本地服务状态 |
| **技术栈** | 后端 Daemon：`Python 3.12+` + `FastAPI`（REST / SSE / WebSocket / OpenAI 兼容端点）<br>前端 Chat UI：`React` + `TypeScript` + `Vite` + `Tailwind CSS`（编译产物由 Daemon 静态托管）<br>CLI / TUI：`Python`（`Typer` + `Rich` / `Textual`），支持交互 TUI 与非交互 `-p/--print` 流式输出 |
| **Agent 核心引擎** | **可插拔 Runtime 架构（统一 `AgentEngine` 事件协议）**：默认引擎采用成熟的 **`deepagents`（0.7.34+）**（复用其 `LocalShellBackend`、原生 `skills`/`memory`、`permissions`、`interrupt_on` 人工审批、`AsyncSubAgent` 与 LangGraph SQLite Checkpointer），同时保留轻量 **`native` 原生异步引擎**可一键切换（适配本地 `Qwen3.5` 精简 Prompt 与零框架调试）；主脑默认云端 API，支持一键切换本地 `Qwen3.5` 离线运行 |
| **与 `research-cli` 关系** | **外部底座就地挂载**（通过 `RESEARCH_CLI_ROOT=/Users/chenxiang/Downloads/Git/research-cli` 引用），不搬迁模型权重与 5 套隔离 venv；Moonlight 仓库自身保持轻量独立，并按需补齐缺失的本地服务包装（如 `mflux` 离线生图） |
| **离线推理与内存治理** | 内置 **Service Supervisor**，面向本机 **Apple M1 Pro（32GB 统一内存）** 提供 UI/CLI 一键启停、预加载/卸载、实时内存监控、Agent 调用时 **Lazy Start**、空闲 **Auto-Unload** 与重型模型互斥预警 |
| **外部 CLI 编排** | 声明式 **CLI Adapter 注册表** + 异步 **Task Runner**；支持主 Agent 自动路由派单与用户 `@cli` / `/dispatch` 显式点名双模式，统一流式进度观测、后台取消/重试、产物回流及 MCP 桥接 |
| **能力中心与能力测试（Capabilities Hub）** | Web UI 与 CLI 统一以**结构化说明卡片**展示四大板块（① 离线推理服务 ② 外部 CLI ③ 本地 Skills ④ 16 个 Web Studios）及知识库/自进化/API 状态，并内置**本机核心能力实时测试中心**：每张卡片支持一键 `Smoke Test / 依赖体检`（展示延迟、吞吐与样例输出），顶部支持一键运行 `Quick Check`（无 GPU 快速全检）与 `Full Live Test`（按 32GB 内存预算串行实测全部本地模型、CLI、Obsidian 与自进化底座） |
| **权限与安全模式** | 三档模式：`plan`（只读规划）/ `accept-edits`（默认）/ `auto`；默认模式下文件读写与本地离线服务启停自动放行，破坏性 Shell 命令与收费/写操作外部 CLI 派单需弹窗审批 |
| **持久化与归档** | 运行态状态（SQLite 会话/事件/任务/记忆/演化档案/配置）存放在 `~/.moonlight/`（支持跨项目工作区）；代码改动落在当前工作区；API Key 优先读 `~/.moonlight/.env`（`0600` 权限脱敏管理），按白名单回退继承 `research-cli/.env`；多媒体/研究产物默认按类归档到 `/Users/chenxiang/Downloads/Git/research-cli/outputs`（可配置） |
| **API 选择与配置中心** | Web UI 与 CLI 提供多 Provider 配置中心（OpenAI / Anthropic / Gemini / DeepSeek / 火山方舟 Ark / OpenRouter / DashScope / 自定义 OpenAI 兼容 / 本地 Qwen3.5），支持连通性检测、Fallback 降级链，以及按角色路由（`Brain` / `Lite` / `Optimizer` / `Vision` / `Embed` / `Media` / `Search`），每个角色可自由选择云端 API 或本地离线服务 |
| **知识库（默认挂载 Obsidian）** | 内置知识库子系统，**默认挂载本地 Obsidian Vault**（`/Users/chenxiang/Downloads/knowledge/knowledge`，Vault ID `b18e201d8ad48da3`）并支持多库扩展；严格遵循四层渐进式查询协议（`research/索引.md` → 大纲/关键词 → 局部行段精读 → 双链扩展），融合 `obsidian` CLI 与本地 `Qwen3-Embedding`（`:8104`）+ FAISS 语义混合检索，支持研究笔记沉淀与每日日记维护 |
| **多层记忆系统** | 短期会话 Checkpointer + 长期语义/情景记忆（`~/.moonlight/memory/` 用户偏好、成败教训、向量召回）+ 工作区项目记忆（`AGENTS.md`）+ Obsidian 双向归档；Web UI / CLI 提供透明记忆管理面板（可查看、检索、编辑、置顶、删除） |
| **自进化引擎（带安全护栏）** | 三层渐进式自进化闭环：**L1 经验与记忆反思**（`/learn` 提炼教训入记忆）→ **L2 轨迹驱动 Skill/Prompt 优化**（采集执行 Trace，联动 `skill-optimizer` 生成改进 Diff 与回归验证）→ **L3 递归策略/代码/模型自改进**（桥接本机 `rsi-cli` 演化档案库/Pareto/Holdout 门禁与 `research-cli/harness_rl` 本地 MLX GRPO 训练）；所有晋升须过安全护栏与人工审批，支持一键回滚 |

## 3. 本机资源与能力底座清单

### 3.1 `research-cli` 挂载底座（`/Users/chenxiang/Downloads/Git/research-cli`）

- **5 套严格隔离虚拟环境（严禁混装，尤其是 `mlx-audio` 与 `mlx-audio-plus` 共用 `mlx_audio` 命名空间）**：
  - `.venv`：时序预测服务（`servers/main.py`）、本地 Embedding 服务（`servers/embedding_server.py`，已装 `mlx-embeddings`）、Web Studio 网关与通用工具
  - `.venv-optiq`：Qwen3.5 MLX/OptiQ 推理与 `harness_rl` 强化学习训练
  - `.venv-tts`：官方 `mlx-audio`（`SenseVoiceSmall` STT、`Qwen3-TTS`）
  - `.venv-cosyvoice`：`mlx-audio-plus`（`CosyVoice2` / `CosyVoice3` 零样本声音克隆）
  - `.venv-mflux`：本地离线图像生成（`mflux` + `Qwen-Image-2.1-mflux-q4`）
- **本地模型与常驻服务端口约定**：
  - `:8000` — 时序预测：`TimesFM 3.0 MLX` / `TimesFM 2.5` / `Chronos-2`（`servers/main.py`）
  - `:8101` — 语音识别：`SenseVoiceSmall`（`servers/stt_server.py`，`.venv-tts`）
  - `:8102` — 语音合成/克隆：`CosyVoice2-0.5B` / `CosyVoice3-0.5B`（`servers/tts_server.py`，`.venv-cosyvoice`）
  - `:8103` — 本地 LLM：`Qwen3.5-4B-OptiQ-4bit` / `Qwen3.5-9B-OptiQ-4bit`（`servers/qwen_server.py`，`.venv-optiq`）
  - `:8104` — 本地向量化：`Qwen3-Embedding-0.6B-bf16`（`servers/embedding_server.py`，`.venv`）
  - `:8105` — 本地离线生图：`Qwen-Image-2.1-mflux-q4`（Moonlight 侧新增轻量服务包装，运行于 `.venv-mflux`）
- **Skills 与 Studios**：挂载 `research-cli/skills/`（18+ 技能，含 `tech-reports-skills/` 6 个子技能）与 `research-cli/web/`（`media_lab`、`local_ai_hub`、`drama_studio`、`image_studio`、`knowledge_studio` 等 16 个工坊）。

### 3.2 本机外部 CLI 注册目标

| 标准名 | 兼容别名 | 本机路径 | 推荐非交互/集成协议 |
|---|---|---|---|
| `media-cli` | — | `~/.local/bin/media-cli` | `media-cli --json ...` / `media-cli capabilities` / `media-cli mcp` |
| `codex` | `codex-cli` | `/opt/homebrew/bin/codex` | `codex exec ...` / `codex review` / `codex doctor` |
| `agy` | `antigravity-cli` | `~/.local/bin/agy` | `agy -p --output-format stream-json ...` |
| `hermes` | `hermes-cli` | `~/.local/bin/hermes` | `hermes` / `hermes-acp` |
| `mas` | `multi-agents` | `~/.local/bin/mas` | 多智能体协作命令行入口 |
| `obsidian` | `obsidian-cli` | `~/.local/bin/obsidian` | 本地 Obsidian 知识库 CLI |

### 3.3 本地知识库与自进化挂载底座

- **默认挂载 Obsidian 知识库**：`/Users/chenxiang/Downloads/knowledge/knowledge`（Vault `b18e201d8ad48da3`），包含 `research/索引.md`、`daily/YYYY/YYYY-MM/YYYY-MM-DD.md`、`知识库总览.base`、`日记总览.base`、`AGENTS.md` 与 `skills/local-knowledge-base/`；读写遵循其四层渐进式查询协议与 YAML Frontmatter 规范。
- **自进化底座**：联动 `research-cli/skills/skill-optimizer`（轨迹采集与 Skill 评测优化）、`/Users/chenxiang/Downloads/Git/deep-mind/rsi-cli`（SQLite 演化谱系 + Pareto 前沿 + Train/Val/Holdout 防奖励劫持 + UCB1 Meta-Optimizer + AST 安全审计）与 `research-cli/harness_rl`（Apple Silicon MLX 小批量 GRPO 本地强化学习）。

## 4. 目标目录结构

```text
moonlight/
├── AGENTS.md                   # 本文件：项目总蓝图与 Agent 开发铁律
├── docs/
│   └── SPEC.md                 # 详细产品与技术规格说明书
├── pyproject.toml              # uv 管理的 Python 项目配置（独立 .venv）
├── moonlight/                  # Python 核心包
│   ├── config.py               # 配置加载（~/.moonlight/config.toml + Provider/角色路由 + .env 回退链）
│   ├── daemon/                 # FastAPI Daemon（REST / WS / SSE / OpenAI 兼容 API）
│   ├── runtime/                # 可插拔 AgentEngine（deepagents 默认引擎 + native 轻量引擎）、Model Router 与权限审批桥接
│   ├── storage/                # SQLite 持久化（会话、消息、事件、任务、记忆、轨迹与演化档案）
│   ├── memory/                 # 多层记忆引擎（长期语义/情景记忆、向量召回、自动提炼与透明管理）
│   ├── knowledge/              # 知识库引擎（默认挂载本地 Obsidian Vault、四层渐进检索、FAISS 混合索引、日记读写）
│   ├── evolution/              # 自进化引擎（L1 /learn 反思、L2 Trace/Skill 优化、L3 rsi-cli & harness_rl 桥接与安全护栏）
│   ├── tools/                  # Built-in 工具（文件、终端、搜索、离线推理、知识库、记忆、CLI 派单、子任务）
│   ├── services/               # Service Supervisor（5 venv 进程托管、32GB 内存治理、mflux 包装）
│   ├── dispatch/               # CLI Adapter 注册表、异步 Task Runner、流式日志解析与 MCP 桥接
│   ├── capabilities/           # Skills 扫描器、Web Studios 启动器、Doctor 环境体检
│   └── cli/                    # Typer + Rich/Textual 终端入口（TUI / print / subcommands）
├── web/                        # React + TypeScript + Vite + Tailwind Chat UI
│   ├── src/
│   │   ├── components/         # 侧边栏、聊天流、工具卡片/Diff、审批弹窗、Artifact 预览
│   │   ├── pages/              # Chat、Capabilities Hub（四板块卡片）、Knowledge & Memory、Evolution、Tasks、API & Settings
│   │   └── lib/                # WS/SSE 客户端、状态 store、类型契约
│   └── package.json
└── tests/                      # pytest 后端与集成测试（mock 外部 CLI 与 GPU 服务）
```

## 5. 分阶段开发里程碑

- **M0 — 工程骨架与配置底座**：初始化 `uv` + Python 包结构、`~/.moonlight/` 状态目录、`config.toml` / `.env` 回退链、`moonlight doctor` 环境与本地能力体检。
- **M1 — Daemon + 可插拔 Agent Runtime + CLI MVP**：SQLite 会话持久化、统一 `AgentEngine` 协议、`deepagents` 默认引擎接入（含 `permissions` + `interrupt_on` 三档审批与 `native` 切换接口）、云端模型路由、`moonlight` TUI 与 `-p --output-format stream-json`。
- **M2 — Service Supervisor & 离线 Built-in 能力**：纳管 5 套 venv 与 `:8000`/`:8101`-`:8104` 服务、补齐 `:8105` `mflux` 服务、32GB 内存监控与 Idle Unload、Agent 离线 Built-in 工具与 Qwen3.5 离线主脑切换。
- **M3 — 外部 CLI Adapter & 异步任务下发**：实现 `media-cli`/`codex`/`agy`/`hermes`/`mas`/`obsidian` 声明式 Adapter、自动路由 + `@cli` / `/dispatch`、后台任务队列、实时流式输出与产物回流。
- **M4 — React Web Chat UI & Capabilities Hub**：打造类 Antigravity/Codex 的三栏工作台、流式思考/工具/Diff/审批流、多媒体 Artifact 预览、**API 选择与配置中心**，以及 Capabilities Hub 四板块卡片式展示与**一键能力实时测试（单卡 Smoke Test + Quick/Full 全检）**。
- **M5 — 知识库、多层记忆与自进化闭环**：默认挂载本地 Obsidian 知识库（四层渐进检索 + 本地 Embedding 混合检索 + 日记/笔记读写）、多层记忆管理面板、三层带护栏自进化引擎（L1 `/learn` 反思、L2 Trace/Skill 优化、L3 `rsi-cli` & `harness_rl` 桥接）、MCP 互通、`/compact` 与全局打包安装（`~/.local/bin/moonlight`）。

## 6. 工程约定与避坑铁律

1. **绝不污染隔离环境**：Moonlight 自身依赖只装在 `moonlight/.venv`；调用本地离线推理必须显式路由到 `research-cli` 对应的独立 venv，严禁把 `mlx-audio`、`mlx-audio-plus`、`mlx-optiq`、`mflux` 混装进同一环境。
2. **尊重 32GB 统一内存边界**：任何本地服务启动前必须检查内存预算；`Qwen3.5-9B` 与 `Qwen-Image-2.1-mflux-q4` 等重型模型默认启用互斥预警或空闲自动卸载，禁止默认开机全量预加载。
3. **单一真理源与端间一致**：所有会话状态、权限审批、任务进度、服务生命周期由 Daemon 统一维护并经事件流推送，CLI/TUI 与 Web UI 只是同一状态机的不同视图，禁止双写分叉。
4. **可测性优先**：核心测试运行 `.venv/bin/pytest -v`；单元测试默认 mock 外部 CLI 进程与 Metal GPU 模型加载，确保无 GPU/无网络环境下也能快速通过 CI。
5. **非破坏性集成**：不得破坏 `research-cli`、`media-cli` 与本地 Obsidian 知识库的既有目录结构、环境变量名、双链关系或端口约定。
6. **自进化安全红线**：任何自进化对记忆规则、Skill、Prompt 或代码的修改都必须保留版本快照支持回滚；L2/L3 进化严禁绕过 Holdout 校验与人工审批直接覆写主干文件，API Key 严禁落入 SQLite、Trace 或日志明文。
