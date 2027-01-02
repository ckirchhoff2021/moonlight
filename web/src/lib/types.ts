export type EngineKind = 'deepagents' | 'native';
export type PermissionMode = 'plan' | 'accept-edits' | 'auto';
export type ApprovalDecision = 'allow_once' | 'allow_session' | 'deny';
export type RoleName =
  | 'brain'
  | 'lite'
  | 'optimizer'
  | 'vision'
  | 'embedding'
  | 'image'
  | 'video'
  | 'speech'
  | 'search';

export type NavPage =
  | 'chat'
  | 'capabilities'
  | 'knowledge'
  | 'evolution'
  | 'automations'
  | 'tasks'
  | 'settings';

export type EventType =
  | 'turn.started'
  | 'turn.completed'
  | 'turn.failed'
  | 'turn.cancelled'
  | 'assistant.thinking.delta'
  | 'assistant.text.delta'
  | 'tool.proposed'
  | 'tool.approval_required'
  | 'tool.approved'
  | 'tool.rejected'
  | 'tool.started'
  | 'tool.output.delta'
  | 'tool.completed'
  | 'dispatch.task.created'
  | 'dispatch.task.progress'
  | 'dispatch.task.completed'
  | 'artifact.created'
  | 'service.status.changed';

export interface MoonlightEvent {
  id: string;
  session_id: string;
  turn_id: string;
  type: EventType;
  timestamp: string;
  data: Record<string, unknown>;
}

export interface TokenUsage {
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
}

export interface SessionDTO {
  id: string;
  title: string;
  cwd: string;
  engine: EngineKind;
  mode: PermissionMode;
  model_override: string | null;
  pinned: boolean;
  archived: boolean;
  token_usage: TokenUsage;
  created_at: string;
  updated_at: string;
}

export interface CreateSessionReq {
  title?: string;
  cwd?: string;
  engine?: EngineKind;
  mode?: PermissionMode;
  model_override?: string | null;
  mount_skills?: string[];
  mount_mode?: 'symlink' | 'copy';
}

export interface UpdateSessionReq {
  title?: string;
  cwd?: string;
  engine?: EngineKind;
  mode?: PermissionMode;
  model_override?: string | null;
  pinned?: boolean;
  archived?: boolean;
}

export interface AttachmentRef {
  id: string;
  filename: string;
  path: string;
  mime_type: string;
}

export interface AttachmentUploadResp {
  id: string;
  filename: string;
  path: string;
  mime_type: string;
  size_bytes: number;
}

export interface SendMessageReq {
  content: string;
  attachments?: AttachmentRef[];
  mode?: PermissionMode;
  engine?: EngineKind;
  model_override?: string | null;
}

export interface SendMessageResp {
  turn_id: string;
  session_id: string;
  status: string;
}

export interface MessageDTO {
  id: string;
  session_id: string;
  turn_id: string;
  role: 'user' | 'assistant' | 'system' | 'tool';
  content: string;
  thinking?: string | null;
  tool_calls?: ToolCallRecord[];
  feedback?: number | null;
  created_at: string;
}

export interface ToolCallRecord {
  id?: string;
  tool_call_id?: string;
  tool_name: string;
  args?: Record<string, unknown>;
  status?: 'proposed' | 'approval_required' | 'approved' | 'rejected' | 'running' | 'completed' | 'failed';
  output?: string;
  diff?: string;
  error?: string;
  citations?: KBCitation[];
  task_id?: string;
  subagent_namespace?: string;
}

export interface SessionContextBreakdown {
  system_tokens: number;
  messages_tokens: number;
  tool_outputs_tokens: number;
}

export interface LoadedInstructionMeta {
  path: string;
  name: string;
  scope: string;
  chars: number;
  truncated?: boolean;
}

export interface SessionContextStats {
  context_tokens: number;
  context_limit: number;
  usage_ratio: number;
  usage_pct: number;
  status: 'ok' | 'warning' | 'critical';
  should_compact: boolean;
  warning_threshold_pct: number;
  critical_threshold_pct: number;
  message_count: number;
  active_message_count: number;
  compacted_times: number;
  model_id: string;
  breakdown: SessionContextBreakdown;
  cumulative_tokens: TokenUsage;
  loaded_instructions?: LoadedInstructionMeta[];
  loaded_pinned_memories?: number;
}

export interface SessionDetailResp {
  session: SessionDTO;
  messages: MessageDTO[];
  artifacts?: ArtifactDTO[];
  pending_approvals?: ApprovalItem[];
  context_stats?: SessionContextStats;
}

export interface VoiceTranscribeResp {
  ok: boolean;
  text: string;
  raw_text?: string;
  language?: string;
  emotion?: string;
  execution_mode?: string;
  latency_ms?: number;
}

export interface ApprovalItem {
  id: string;
  approval_id?: string;
  session_id: string;
  turn_id: string;
  tool_name: string;
  action_category: string;
  args: Record<string, unknown>;
  command_preview: string;
  status: 'pending' | ApprovalDecision;
  reason?: string;
  created_at?: string;
}

export interface ApprovalDecisionReq {
  decision: ApprovalDecision;
  reason?: string;
}

export interface SessionFileChange {
  path: string;
  status: 'M' | 'A' | 'D' | '?';
  diff: string;
}

export interface SessionFilesResp {
  cwd: string;
  is_git_repo: boolean;
  files: SessionFileChange[];
}

export interface ArtifactDTO {
  id: string;
  session_id: string | null;
  task_id: string | null;
  kind: string;
  path: string;
  mime_type: string;
  title: string;
  metadata?: Record<string, unknown>;
  created_at: string;
}

export interface ProviderDTO {
  id: string;
  kind: 'openai_compat' | 'anthropic' | 'gemini' | 'local_mlx' | string;
  display_name: string;
  base_url: string;
  api_key_env: string;
  has_key: boolean;
  api_key_preview: string;
  default_model: string;
  models: string[];
  enabled: boolean;
  source?: 'local_env' | 'builtin' | 'local_mlx' | string;
}

export interface ProviderWriteReq extends Omit<ProviderDTO, 'has_key' | 'api_key_preview'> {
  api_key?: string;
}

export interface ProviderTestResp {
  ok: boolean;
  latency_ms: number | null;
  models: string[];
  error?: string | null;
}

export interface RoleRouteConfig {
  primary: string;
  fallbacks: string[];
}

export type RoutingDTO = Record<RoleName, RoleRouteConfig>;

export type ServiceStatus = 'stopped' | 'starting' | 'ready' | 'unloaded' | 'error';

export interface ServiceDTO {
  id: string;
  name: string;
  category: string;
  port: number;
  venv: string;
  model_name: string;
  est_memory_gb: number;
  tier: 'light' | 'medium' | 'heavy' | string;
  status: ServiceStatus;
  loaded: boolean;
  pid: number | null;
  last_used_at: string | null;
  idle_unload_minutes: number;
  description?: string;
}

export type DirectExecutionMode = 'code' | 'auto' | 'service';

export interface DirectInvokeReq {
  instruction: string;
  params?: Record<string, unknown>;
  execution_mode?: DirectExecutionMode;
}

export interface DirectInvokeResp {
  ok: boolean;
  service_id: string;
  kind: 'text' | 'image' | 'audio' | 'embedding' | 'forecast' | 'error' | string;
  execution_mode?: DirectExecutionMode | string;
  latency_ms: number;
  output_text: string;
  output_path?: string | null;
  artifact_id?: string | null;
  media_url?: string | null;
  metrics: Record<string, unknown>;
  data: Record<string, unknown>;
  error?: string | null;
}

export interface OfflineInputUploadResp {
  ok: boolean;
  path: string;
  filename: string;
  mime_type: string;
  size_bytes: number;
}

export interface CLIDTO {
  name: string;
  aliases: string[];
  binary: string;
  resolved_path: string | null;
  available: boolean;
  version: string | null;
  category: string;
  description: string;
  capabilities_tags: string[];
  requires_approval_in_accept_edits: boolean;
  cost_warning: string;
  examples: string[];
}

export interface DispatchReq {
  cli_name: string;
  prompt_or_args: string | string[];
  cwd?: string;
  session_id?: string;
  background?: boolean;
}

export interface DispatchResp {
  task_id: string;
  status: string;
}

export type TaskStatus = 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled';

export interface TaskDTO {
  id: string;
  session_id: string | null;
  source: string;
  cli_name: string;
  command: string[];
  cwd: string;
  status: TaskStatus;
  exit_code: number | null;
  summary: string;
  artifacts: ArtifactDTO[];
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  logs?: string;
}

export interface SkillDTO {
  name: string;
  category: string;
  source: string;
  path: string;
  description: string;
  when_to_trigger: string;
  required_venv: string | null;
  required_env: string[];
  ready: boolean;
  missing_deps: string[];
  examples: string[];
  content_md?: string;
  tags?: string[];
  in_workspace?: boolean;
  active_in_session?: boolean;
  mounted_in_workspace?: boolean;
  mount_type?: 'symlink' | 'copy' | 'local' | null;
  workspace_path?: string | null;
  source_dir?: string;
}

export interface StudioDTO {
  id: string;
  name: string;
  group: string;
  port: number;
  url: string;
  description: string;
  status: 'stopped' | 'running' | 'error';
  pid: number | null;
}

export interface CapabilityTestReq {
  mode: 'quick' | 'full' | 'single';
  category?: 'service' | 'cli' | 'skill' | 'kb' | 'evolution' | 'provider' | 'studio';
  target_id?: string;
}

export interface CapabilityTestResultItem {
  id: string;
  category: string;
  status?: string;
  ok: boolean;
  latency_ms?: number | null;
  metrics?: Record<string, unknown>;
  preview?: unknown;
  error?: string | null;
}

export interface CapabilityTestResp {
  run_id: string;
  status: string;
  results?: CapabilityTestResultItem[];
  summary?: Record<string, unknown>;
}

export interface SystemMemoryDTO {
  total_gb: number;
  used_gb: number;
  available_gb: number;
  percent: number;
  local_models_budget_gb: number;
  active_local_models_gb: number;
  active_services?: string[];
}

export interface KBMountDTO {
  name: string;
  path: string;
  vault_id?: string | null;
  index_file?: string;
  daily_dir?: string;
  daily_template?: string;
  is_default?: boolean;
}

export interface KBIndexNote {
  path: string;
  title: string;
  category?: string;
  tags?: string[];
  date?: string;
  summary?: string;
  section?: string;
}

export interface KBSearchHit {
  path: string;
  title: string;
  score: number;
  heading?: string;
  start_line?: number;
  end_line?: number;
  snippet: string;
  mode?: string;
}

export interface KBCitation {
  path: string;
  title?: string;
  heading?: string;
  start_line?: number;
  end_line?: number;
  snippet?: string;
}

export type MemoryLayer = 'working' | 'episodic' | 'user_profile' | 'project' | 'kb_archive';

export interface MemoryDTO {
  id: string;
  layer: MemoryLayer | string;
  scope_cwd: string | null;
  title: string;
  content: string;
  source_session_id: string | null;
  confidence: number;
  hit_count: number;
  pinned: boolean;
  created_at: string;
  updated_at: string;
}

export interface ProposalDTO {
  id: string;
  tier: 'L1' | 'L2' | 'L3';
  target_type: string;
  target_path: string;
  summary: string;
  diff_text: string;
  metrics_before: Record<string, unknown>;
  metrics_after: Record<string, unknown>;
  status: 'pending' | 'approved' | 'rejected' | 'rolled_back';
  snapshot_path: string | null;
  created_at: string;
  resolved_at: string | null;
}

export interface TraceToolStep {
  tool_name?: string;
  name?: string;
  status?: string;
}

export interface TraceDTO {
  id: string;
  session_id: string;
  turn_id: string;
  skill_name: string | null;
  engine: string;
  model_used: string;
  tool_sequence: Array<string | TraceToolStep>;
  errors: string[];
  step_count: number;
  duration_ms: number;
  feedback: number | null;
  created_at: string;
}

export interface RSIStatusDTO {
  available?: boolean;
  projects?: Array<{
    name: string;
    path?: string;
    generations?: number;
    best_score?: number;
    pareto_count?: number;
    lineage?: Array<Record<string, unknown>>;
  }>;
  harness_rl?: {
    available?: boolean;
    status?: string;
    checkpoint?: string;
    metrics?: Record<string, unknown>[];
  };
  [key: string]: unknown;
}

export interface MoonlightConfigDTO {
  research_cli_root: string;
  rsi_cli_root: string;
  outputs_root: string;
  daemon?: { host: string; port: number };
  runtime: {
    default_engine: EngineKind;
    default_mode: PermissionMode;
    max_turns: number;
    compact_token_threshold: number;
  };
  memory_budget: {
    total_ram_gb: number;
    local_models_memory_budget_gb: number;
    idle_check_interval_sec: number;
  };
  kb_mounts?: KBMountDTO[];
  [key: string]: unknown;
}

export interface DoctorReportDTO {
  ok?: boolean;
  hardware?: Record<string, unknown>;
  venvs?: Array<Record<string, unknown>>;
  checkpoints?: Array<Record<string, unknown>>;
  clis?: Array<Record<string, unknown>>;
  obsidian?: Record<string, unknown>;
  evolution?: Record<string, unknown>;
  api_keys?: Array<Record<string, unknown>>;
  [key: string]: unknown;
}

export type SessionWSServerMsg =
  | MoonlightEvent
  | { type: 'pong' };

export type TaskWSServerMsg =
  | { type: 'task.log'; line: string; stream?: 'stdout' | 'stderr' }
  | { type: 'task.status'; status: TaskStatus; exit_code?: number | null; summary?: string }
  | { type: 'artifact.created'; artifact: ArtifactDTO };

export type TestWSServerMsg =
  | { type: 'test.started'; run_id: string; total: number }
  | ({ type: 'test.item' } & CapabilityTestResultItem)
  | { type: 'test.completed'; run_id: string; summary: Record<string, unknown> };

// UI-level stream item model rendered in ChatPage
export interface StreamTurnBlock {
  turnId: string;
  thinking: string;
  text: string;
  tools: ToolCallRecord[];
  approvals: ApprovalItem[];
  artifacts: ArtifactDTO[];
  citations: KBCitation[];
  status: 'running' | 'completed' | 'failed' | 'cancelled';
  error?: string;
}

// Workspace Folder Picker, Tree Explorer & File Preview
export interface WorkspacePickResp {
  ok: boolean;
  cancelled?: boolean;
  path?: string;
  error?: string;
}

export interface WorkspaceBookmark {
  label: string;
  path: string;
}

export interface WorkspaceDirEntry {
  name: string;
  path: string;
  is_git_repo: boolean;
}

export interface WorkspaceBrowseResp {
  path: string;
  name: string;
  parent: string | null;
  is_git_repo: boolean;
  bookmarks: WorkspaceBookmark[];
  directories: WorkspaceDirEntry[];
}

export interface WorkspaceTreeEntry {
  name: string;
  rel_path: string;
  is_dir: boolean;
  size: number;
  ext: string;
  is_binary_hint: boolean;
  git_status: 'M' | 'A' | 'D' | '?' | null;
}

export interface WorkspaceTreeResp {
  cwd: string;
  rel_path: string;
  is_git_repo: boolean;
  query: string;
  entries: WorkspaceTreeEntry[];
  truncated: boolean;
}

export interface WorkspaceFilePreviewResp {
  cwd: string;
  rel_path: string;
  name: string;
  kind: 'code' | 'markdown' | 'text' | 'image' | 'audio' | 'video' | 'pdf' | 'binary';
  language: string;
  mime_type: string;
  size_bytes: number;
  line_count: number;
  truncated: boolean;
  content: string | null;
  preview_url: string | null;
}

export type AutomationScheduleKind = 'cron' | 'interval' | 'once';
export type AutomationActionKind = 'agent_prompt' | 'cli_dispatch' | 'capability_check';

export interface AutomationDTO {
  id: string;
  name: string;
  description: string;
  enabled: boolean;
  schedule_kind: AutomationScheduleKind;
  cron_expr: string;
  interval_minutes: number | null;
  run_at: string | null;
  action_kind: AutomationActionKind;
  prompt: string;
  cwd: string;
  engine: EngineKind;
  mode: PermissionMode;
  model_override: string | null;
  cli_name: string;
  cli_args: string[];
  reuse_session: boolean;
  session_id: string | null;
  max_runs: number | null;
  run_count: number;
  last_run_at: string | null;
  last_status: '' | 'running' | 'succeeded' | 'failed';
  last_summary: string;
  next_run_at: string | null;
  schedule_label?: string;
  is_running_now?: boolean;
  created_at: string;
  updated_at: string;
}

export interface AutomationRunDTO {
  id: string;
  automation_id: string;
  trigger: 'schedule' | 'manual';
  status: 'running' | 'succeeded' | 'failed';
  session_id: string | null;
  task_id: string | null;
  summary: string;
  error: string;
  duration_ms: number;
  started_at: string;
  finished_at: string | null;
}

export interface AutomationPresetDTO {
  id: string;
  name: string;
  description: string;
  schedule_kind: AutomationScheduleKind;
  cron_expr?: string;
  interval_minutes?: number | null;
  run_at?: string | null;
  schedule_label?: string;
  action_kind: AutomationActionKind;
  prompt: string;
  cli_name?: string;
  cwd: string;
  engine: EngineKind;
  mode: PermissionMode;
  reuse_session?: boolean;
}

export interface AutomationSchedulerStatus {
  running: boolean;
  poll_interval_sec: number;
  started_at: string | null;
  active_run_ids: string[];
}

export interface AutomationsListResp {
  scheduler: AutomationSchedulerStatus;
  automations: AutomationDTO[];
  recent_runs: AutomationRunDTO[];
}

export interface AutomationWriteReq {
  name: string;
  description?: string;
  enabled?: boolean;
  schedule_kind: AutomationScheduleKind;
  cron_expr?: string;
  interval_minutes?: number | null;
  run_at?: string | null;
  action_kind: AutomationActionKind;
  prompt?: string;
  cwd?: string;
  engine?: EngineKind;
  mode?: PermissionMode;
  model_override?: string | null;
  cli_name?: string;
  cli_args?: string[];
  reuse_session?: boolean;
  max_runs?: number | null;
}
