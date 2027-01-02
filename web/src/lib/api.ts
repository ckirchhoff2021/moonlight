import type {
  ApprovalDecisionReq,
  AttachmentUploadResp,
  AutomationDTO,
  AutomationPresetDTO,
  AutomationRunDTO,
  AutomationWriteReq,
  AutomationsListResp,
  CLIDTO,
  CapabilityTestReq,
  CapabilityTestResp,
  CreateSessionReq,
  DirectInvokeReq,
  DirectInvokeResp,
  DispatchReq,
  DispatchResp,
  DoctorReportDTO,
  KBIndexNote,
  KBMountDTO,
  KBSearchHit,
  MemoryDTO,
  MoonlightConfigDTO,
  OfflineInputUploadResp,
  ProposalDTO,
  ProviderDTO,
  ProviderTestResp,
  ProviderWriteReq,
  RSIStatusDTO,
  RoutingDTO,
  SendMessageReq,
  SendMessageResp,
  ServiceDTO,
  SessionContextStats,
  SessionDTO,
  SessionDetailResp,
  SessionFilesResp,
  SkillDTO,
  StudioDTO,
  SystemMemoryDTO,
  TaskDTO,
  TraceDTO,
  UpdateSessionReq,
  VoiceTranscribeResp,
  WorkspaceBrowseResp,
  WorkspaceFilePreviewResp,
  WorkspacePickResp,
  WorkspaceTreeResp,
} from './types';

declare global {
  interface Window {
    __moonlightDesktop?: {
      isDesktopApp: boolean;
      pickFolder: (initialPath?: string) => Promise<WorkspacePickResp>;
    };
  }
}

export class ApiError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(`HTTP ${status}: ${detail}`);
    this.status = status;
    this.detail = detail;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  if (init?.body && !(init.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }
  const resp = await fetch(path, { ...init, headers });
  if (!resp.ok) {
    let detail = resp.statusText;
    try {
      const json = await resp.json();
      detail = json.detail || json.error || JSON.stringify(json);
    } catch {
      const txt = await resp.text().catch(() => '');
      if (txt) detail = txt;
    }
    throw new ApiError(resp.status, detail);
  }
  const text = await resp.text();
  if (!text) return {} as T;
  return JSON.parse(text) as T;
}

function unwrapArray<T>(data: T[] | { items?: T[]; [k: string]: unknown }, key?: string): T[] {
  if (Array.isArray(data)) return data;
  if (key && Array.isArray(data[key])) return data[key] as T[];
  if (Array.isArray(data.items)) return data.items;
  return [];
}

export const api = {
  // System & Health
  health: () => request<{ ok: boolean; status?: string; version?: string }>('/health'),
  doctor: () => request<DoctorReportDTO>('/api/v1/doctor'),
  systemMemory: () => request<SystemMemoryDTO>('/api/v1/system/memory'),
  getConfig: () => request<MoonlightConfigDTO>('/api/v1/config'),
  updateConfig: (patch: Partial<MoonlightConfigDTO>) =>
    request<MoonlightConfigDTO>('/api/v1/config', {
      method: 'PUT',
      body: JSON.stringify(patch),
    }),

  // Sessions
  listSessions: async (params?: { cwd?: string; include_archived?: boolean }): Promise<SessionDTO[]> => {
    const qs = new URLSearchParams();
    if (params?.cwd) qs.set('cwd', params.cwd);
    if (params?.include_archived) qs.set('include_archived', 'true');
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    const data = await request<SessionDTO[] | { sessions: SessionDTO[] }>(`/api/v1/sessions${suffix}`);
    return unwrapArray(data, 'sessions');
  },
  createSession: (req: CreateSessionReq) =>
    request<SessionDTO>('/api/v1/sessions', {
      method: 'POST',
      body: JSON.stringify(req),
    }),
  getSession: async (id: string): Promise<SessionDetailResp> => {
    const raw = await request<SessionDetailResp & Partial<SessionDTO>>(`/api/v1/sessions/${encodeURIComponent(id)}`);
    if (raw.session) return raw;
    const { messages = [], artifacts = [], pending_approvals = [], ...rest } = raw as SessionDetailResp & SessionDTO;
    return {
      session: rest as SessionDTO,
      messages,
      artifacts,
      pending_approvals,
    };
  },
  updateSession: (id: string, req: UpdateSessionReq) =>
    request<SessionDTO>(`/api/v1/sessions/${encodeURIComponent(id)}`, {
      method: 'PATCH',
      body: JSON.stringify(req),
    }),
  deleteSession: (id: string) =>
    request<{ ok: boolean }>(`/api/v1/sessions/${encodeURIComponent(id)}`, {
      method: 'DELETE',
    }),
  sendMessage: (sessionId: string, req: SendMessageReq) =>
    request<SendMessageResp>(`/api/v1/sessions/${encodeURIComponent(sessionId)}/messages`, {
      method: 'POST',
      body: JSON.stringify(req),
    }),
  uploadAttachment: (sessionId: string, file: File) => {
    const form = new FormData();
    form.append('file', file);
    return request<AttachmentUploadResp>(`/api/v1/sessions/${encodeURIComponent(sessionId)}/attachments`, {
      method: 'POST',
      body: form,
    });
  },
  getSessionFiles: (sessionId: string) =>
    request<SessionFilesResp>(`/api/v1/sessions/${encodeURIComponent(sessionId)}/files`),
  getSessionContext: (sessionId: string) =>
    request<SessionContextStats>(`/api/v1/sessions/${encodeURIComponent(sessionId)}/context`),
  sendFeedback: (sessionId: string, messageId: string, feedback: 1 | -1 | 0) =>
    request<{ ok: boolean }>(`/api/v1/sessions/${encodeURIComponent(sessionId)}/feedback`, {
      method: 'POST',
      body: JSON.stringify({ message_id: messageId, feedback }),
    }),
  compactSession: (sessionId: string) =>
    request<{
      ok: boolean;
      summary?: string;
      compacted_count?: number;
      context_stats?: SessionContextStats;
    }>(`/api/v1/sessions/${encodeURIComponent(sessionId)}/compact`, {
      method: 'POST',
    }),
  cancelSession: (sessionId: string, turnId?: string) =>
    request<{ ok: boolean }>(`/api/v1/sessions/${encodeURIComponent(sessionId)}/cancel`, {
      method: 'POST',
      body: JSON.stringify(turnId ? { turn_id: turnId } : {}),
    }),
  sessionEventsUrl: (sessionId: string) => `/api/v1/sessions/${encodeURIComponent(sessionId)}/events`,
  respondApproval: (sessionId: string, approvalId: string, req: ApprovalDecisionReq) =>
    request<{ ok: boolean }>(
      `/api/v1/sessions/${encodeURIComponent(sessionId)}/approvals/${encodeURIComponent(approvalId)}`,
      {
        method: 'POST',
        body: JSON.stringify(req),
      },
    ),

  // Artifacts & Local Media Previews
  artifactContentUrl: (artifactId: string) => `/api/v1/artifacts/${encodeURIComponent(artifactId)}/content`,
  mediaPreviewUrl: (filePath: string) => `/api/v1/media/preview?path=${encodeURIComponent(filePath)}`,

  // Workspace Folder Picker, Explorer & File Preview
  pickWorkspaceFolder: async (initialPath?: string): Promise<WorkspacePickResp> => {
    if (typeof window !== 'undefined' && window.__moonlightDesktop?.pickFolder) {
      return window.__moonlightDesktop.pickFolder(initialPath);
    }
    return request<WorkspacePickResp>('/api/v1/workspace/pick', {
      method: 'POST',
      body: JSON.stringify({ initial_path: initialPath || null }),
    });
  },
  browseWorkspaceDirs: (path?: string, showHidden = false) => {
    const qs = new URLSearchParams();
    if (path) qs.set('path', path);
    if (showHidden) qs.set('show_hidden', 'true');
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return request<WorkspaceBrowseResp>(`/api/v1/workspace/browse${suffix}`);
  },
  getWorkspaceTree: (
    cwd: string,
    opts?: { relPath?: string; showHidden?: boolean; query?: string },
  ) => {
    const qs = new URLSearchParams({ cwd });
    if (opts?.relPath) qs.set('rel_path', opts.relPath);
    if (opts?.showHidden) qs.set('show_hidden', 'true');
    if (opts?.query) qs.set('query', opts.query);
    return request<WorkspaceTreeResp>(`/api/v1/workspace/tree?${qs.toString()}`);
  },
  getWorkspaceFile: (cwd: string, relPath: string) => {
    const qs = new URLSearchParams({ cwd, rel_path: relPath });
    return request<WorkspaceFilePreviewResp>(`/api/v1/workspace/file?${qs.toString()}`);
  },
  workspaceRawUrl: (cwd: string, relPath: string) =>
    `/api/v1/workspace/raw?cwd=${encodeURIComponent(cwd)}&rel_path=${encodeURIComponent(relPath)}`,

  // Providers & Routing
  listProviders: async (): Promise<ProviderDTO[]> => {
    const data = await request<ProviderDTO[] | { providers: ProviderDTO[] }>('/api/v1/providers');
    return unwrapArray(data, 'providers');
  },
  saveProvider: (provider: ProviderWriteReq) =>
    request<ProviderDTO>('/api/v1/providers', {
      method: 'POST',
      body: JSON.stringify(provider),
    }),
  updateProvidersBulk: (providers: ProviderWriteReq[]) =>
    request<ProviderDTO[] | { providers: ProviderDTO[] }>('/api/v1/providers', {
      method: 'PUT',
      body: JSON.stringify({ providers }),
    }),
  updateProvider: (id: string, provider: Partial<ProviderWriteReq>) =>
    request<ProviderDTO>(`/api/v1/providers/${encodeURIComponent(id)}`, {
      method: 'PUT',
      body: JSON.stringify(provider),
    }),
  deleteProvider: (id: string) =>
    request<{ ok: boolean }>(`/api/v1/providers/${encodeURIComponent(id)}`, {
      method: 'DELETE',
    }),
  testProvider: (id: string) =>
    request<ProviderTestResp>(`/api/v1/providers/${encodeURIComponent(id)}/test`, {
      method: 'POST',
    }),
  importEnvProviders: () =>
    request<{ ok: boolean; imported?: string[]; providers?: ProviderDTO[] }>('/api/v1/providers/import-env', {
      method: 'POST',
    }),
  getRouting: () => request<RoutingDTO>('/api/v1/routing'),
  updateRouting: (routing: RoutingDTO) =>
    request<RoutingDTO>('/api/v1/routing', {
      method: 'PUT',
      body: JSON.stringify(routing),
    }),

  // Services
  listServices: async (): Promise<ServiceDTO[]> => {
    const data = await request<ServiceDTO[] | { services: ServiceDTO[] }>('/api/v1/services');
    return unwrapArray(data, 'services');
  },
  serviceAction: (id: string, action: 'start' | 'stop' | 'preload' | 'unload') =>
    request<ServiceDTO | { ok: boolean; service?: ServiceDTO }>(
      `/api/v1/services/${encodeURIComponent(id)}/${action}`,
      { method: 'POST' },
    ),
  getServiceLogs: (id: string, lines = 200) =>
    request<{ id: string; logs: string; lines?: string[] }>(
      `/api/v1/services/${encodeURIComponent(id)}/logs?lines=${lines}`,
    ),
  invokeServiceDirect: (id: string, req: DirectInvokeReq) =>
    request<DirectInvokeResp>(`/api/v1/services/${encodeURIComponent(id)}/invoke`, {
      method: 'POST',
      body: JSON.stringify(req),
    }),
  uploadOfflineInput: (file: File) => {
    const form = new FormData();
    form.append('file', file);
    return request<OfflineInputUploadResp>('/api/v1/services/upload-input', {
      method: 'POST',
      body: form,
    });
  },
  transcribeVoice: (
    audioBlob: Blob,
    opts?: { language?: string; executionMode?: 'auto' | 'code' | 'service'; filename?: string },
  ) => {
    const form = new FormData();
    form.append('audio', audioBlob, opts?.filename || 'voice.wav');
    form.append('language', opts?.language || 'auto');
    form.append('execution_mode', opts?.executionMode || 'auto');
    return request<VoiceTranscribeResp>('/api/v1/services/stt/transcribe', {
      method: 'POST',
      body: form,
    });
  },

  // CLIs & Tasks
  listCLIs: async (): Promise<CLIDTO[]> => {
    const data = await request<CLIDTO[] | { clis: CLIDTO[] }>('/api/v1/clis');
    return unwrapArray(data, 'clis');
  },
  dispatchCLI: (req: DispatchReq) =>
    request<DispatchResp>('/api/v1/dispatch', {
      method: 'POST',
      body: JSON.stringify(req),
    }),
  listTasks: async (): Promise<TaskDTO[]> => {
    const data = await request<TaskDTO[] | { tasks: TaskDTO[] }>('/api/v1/tasks');
    return unwrapArray(data, 'tasks');
  },
  getTask: (id: string) => request<TaskDTO>(`/api/v1/tasks/${encodeURIComponent(id)}`),
  cancelTask: (id: string) =>
    request<{ ok: boolean }>(`/api/v1/tasks/${encodeURIComponent(id)}/cancel`, {
      method: 'POST',
    }),

  // Skills & Studios & Testing
  listSkills: async (opts?: {
    cwd?: string;
    workspaceOnly?: boolean;
    activeOnly?: boolean;
    includeContent?: boolean;
  }): Promise<SkillDTO[]> => {
    const qs = new URLSearchParams();
    if (opts?.cwd) qs.set('cwd', opts.cwd);
    if (opts?.workspaceOnly) qs.set('workspace_only', 'true');
    if (opts?.activeOnly) qs.set('active_only', 'true');
    if (opts?.includeContent === false) qs.set('include_content', 'false');
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    const data = await request<SkillDTO[] | { skills: SkillDTO[] }>(`/api/v1/skills${suffix}`);
    return unwrapArray(data, 'skills');
  },
  mountSkill: (skillName: string, cwd: string, mode: 'symlink' | 'copy' = 'symlink') =>
    request<{ ok: boolean; skill_name: string; mode: string; workspace_path: string; skill?: SkillDTO }>(
      '/api/v1/skills/mount',
      {
        method: 'POST',
        body: JSON.stringify({ skill_name: skillName, cwd, mode }),
      },
    ),
  unmountSkill: (skillName: string, cwd: string) =>
    request<{ ok: boolean; skill_name: string; removed_path: string; skill?: SkillDTO }>(
      '/api/v1/skills/unmount',
      {
        method: 'POST',
        body: JSON.stringify({ skill_name: skillName, cwd }),
      },
    ),
  listStudios: async (): Promise<StudioDTO[]> => {
    const data = await request<StudioDTO[] | { studios: StudioDTO[] }>('/api/v1/studios');
    return unwrapArray(data, 'studios');
  },
  studioAction: (id: string, action: 'start' | 'stop') =>
    request<StudioDTO | { ok: boolean; studio?: StudioDTO }>(
      `/api/v1/studios/${encodeURIComponent(id)}/${action}`,
      { method: 'POST' },
    ),
  runCapabilityTest: (req: CapabilityTestReq) =>
    request<CapabilityTestResp>('/api/v1/capabilities/test', {
      method: 'POST',
      body: JSON.stringify(req),
    }),

  // Knowledge Base
  listKBMounts: async (): Promise<KBMountDTO[]> => {
    const data = await request<KBMountDTO[] | { mounts: KBMountDTO[] }>('/api/v1/kb/mounts');
    return unwrapArray(data, 'mounts');
  },
  addKBMount: (mount: KBMountDTO) =>
    request<KBMountDTO>('/api/v1/kb/mounts', {
      method: 'POST',
      body: JSON.stringify(mount),
    }),
  getKBIndex: (mount?: string) => {
    const qs = mount ? `?mount=${encodeURIComponent(mount)}` : '';
    return request<{ mount?: string; notes: KBIndexNote[]; index_markdown?: string }>(`/api/v1/kb/index${qs}`);
  },
  kbAssetUrl: (assetPath: string, notePath?: string, mount?: string) => {
    const qs = new URLSearchParams({ path: assetPath });
    if (notePath) qs.set('note_path', notePath);
    if (mount) qs.set('mount', mount);
    return `/api/v1/kb/asset?${qs.toString()}`;
  },
  searchKB: (query: string, mount?: string, top_k = 10) =>
    request<{ hits: KBSearchHit[]; mode?: string }>('/api/v1/kb/search', {
      method: 'POST',
      body: JSON.stringify({ query, mount, top_k }),
    }),
  readKBNote: (path: string, start_line?: number, end_line?: number, mount?: string) => {
    const qs = new URLSearchParams({ path });
    if (start_line !== undefined) qs.set('start_line', String(start_line));
    if (end_line !== undefined) qs.set('end_line', String(end_line));
    if (mount) qs.set('mount', mount);
    return request<{ path: string; title?: string; content: string; frontmatter?: Record<string, unknown> }>(
      `/api/v1/kb/read?${qs.toString()}`,
    );
  },
  reindexKB: (mount?: string) =>
    request<{ ok: boolean; indexed_files?: number; mode?: string }>('/api/v1/kb/reindex', {
      method: 'POST',
      body: JSON.stringify(mount ? { mount } : {}),
    }),
  appendDailyKB: (
    entry: string,
    section: 'done' | 'insights' | 'next' | 'log' = 'done',
    date?: string,
    mount?: string,
  ) =>
    request<{ ok: boolean; path?: string }>('/api/v1/kb/daily', {
      method: 'POST',
      body: JSON.stringify({ entry, section, date, mount }),
    }),
  createKBNote: (payload: {
    rel_path: string;
    title: string;
    category: string;
    body: string;
    tags?: string[];
    mount?: string;
  }) =>
    request<{ ok: boolean; path?: string }>('/api/v1/kb/notes', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  // Memories
  listMemories: async (params?: { layer?: string; query?: string; cwd?: string }): Promise<MemoryDTO[]> => {
    const qs = new URLSearchParams();
    if (params?.layer) qs.set('layer', params.layer);
    if (params?.query) qs.set('query', params.query);
    if (params?.cwd) qs.set('cwd', params.cwd);
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    const data = await request<MemoryDTO[] | { memories: MemoryDTO[] }>(`/api/v1/memories${suffix}`);
    return unwrapArray(data, 'memories');
  },
  addMemory: (payload: { layer: string; title: string; content: string; scope_cwd?: string | null; pinned?: boolean }) =>
    request<MemoryDTO>('/api/v1/memories', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  updateMemory: (
    id: string,
    payload: Partial<Pick<MemoryDTO, 'title' | 'content' | 'layer' | 'pinned' | 'scope_cwd'>>,
  ) =>
    request<MemoryDTO>(`/api/v1/memories/${encodeURIComponent(id)}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  deleteMemory: (id: string) =>
    request<{ ok: boolean }>(`/api/v1/memories/${encodeURIComponent(id)}`, {
      method: 'DELETE',
    }),
  exportMemoryToKB: (
    id: string,
    payload?: { rel_path?: string; category?: string; mount?: string },
  ) =>
    request<{ ok: boolean; path?: string }>(`/api/v1/memories/${encodeURIComponent(id)}/export-kb`, {
      method: 'POST',
      body: JSON.stringify(payload || {}),
    }),

  // Evolution
  listProposals: async (tier?: string): Promise<ProposalDTO[]> => {
    const qs = tier ? `?tier=${encodeURIComponent(tier)}` : '';
    const data = await request<ProposalDTO[] | { proposals: ProposalDTO[] }>(`/api/v1/evolution/proposals${qs}`);
    return unwrapArray(data, 'proposals');
  },
  listTraces: async (skillName?: string): Promise<TraceDTO[]> => {
    const qs = skillName ? `?skill_name=${encodeURIComponent(skillName)}` : '';
    const data = await request<TraceDTO[] | { traces: TraceDTO[] }>(`/api/v1/evolution/traces${qs}`);
    return unwrapArray(data, 'traces');
  },
  getRSIStatus: () => request<RSIStatusDTO>('/api/v1/evolution/rsi'),
  triggerReflect: (sessionId: string) =>
    request<{ ok: boolean; proposals?: ProposalDTO[] }>('/api/v1/evolution/reflect', {
      method: 'POST',
      body: JSON.stringify({ session_id: sessionId }),
    }),
  triggerSkillOpt: (skillName: string) =>
    request<{ ok: boolean; proposal?: ProposalDTO }>('/api/v1/evolution/skill-opt', {
      method: 'POST',
      body: JSON.stringify({ skill_name: skillName }),
    }),
  triggerRSI: (project: string, mode: 'rsi' | 'harness_rl' = 'rsi') =>
    request<{ ok: boolean; proposal?: ProposalDTO; task_id?: string }>('/api/v1/evolution/rsi', {
      method: 'POST',
      body: JSON.stringify({ project, mode }),
    }),
  actOnProposal: (id: string, action: 'approve' | 'reject' | 'rollback') =>
    request<ProposalDTO | { ok: boolean; proposal?: ProposalDTO }>(
      `/api/v1/evolution/proposals/${encodeURIComponent(id)}/${action}`,
      { method: 'POST' },
    ),

  // Automations
  listAutomations: (enabledOnly = false) =>
    request<AutomationsListResp>(`/api/v1/automations${enabledOnly ? '?enabled_only=true' : ''}`),
  listAutomationPresets: () =>
    request<{ presets: AutomationPresetDTO[] }>('/api/v1/automations/presets'),
  previewAutomationSchedule: (body: {
    schedule_kind: 'cron' | 'interval' | 'once';
    cron_expr?: string;
    interval_minutes?: number | null;
    run_at?: string | null;
    count?: number;
  }) =>
    request<{ ok: boolean; schedule_label: string; next_runs: string[] }>('/api/v1/automations/preview', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  createAutomation: (body: AutomationWriteReq) =>
    request<AutomationDTO>('/api/v1/automations', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  updateAutomation: (id: string, patch: Partial<AutomationWriteReq>) =>
    request<AutomationDTO>(`/api/v1/automations/${encodeURIComponent(id)}`, {
      method: 'PATCH',
      body: JSON.stringify(patch),
    }),
  deleteAutomation: (id: string) =>
    request<{ ok: boolean }>(`/api/v1/automations/${encodeURIComponent(id)}`, {
      method: 'DELETE',
    }),
  runAutomationNow: (id: string, wait = false) =>
    request<{ ok: boolean; run: AutomationRunDTO }>(`/api/v1/automations/${encodeURIComponent(id)}/run`, {
      method: 'POST',
      body: JSON.stringify({ wait }),
    }),
  listAutomationRuns: (id: string, limit = 30) =>
    request<AutomationRunDTO[]>(`/api/v1/automations/${encodeURIComponent(id)}/runs?limit=${limit}`),
};
