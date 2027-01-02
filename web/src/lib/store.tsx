import React, { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react';
import { api } from './api';
import { getThemeMeta, isValidThemeId, type ThemeId } from './themes';
import { SessionSocket } from './ws';
import type {
  ApprovalDecision,
  ApprovalItem,
  ArtifactDTO,
  AttachmentRef,
  CLIDTO,
  EngineKind,
  KBCitation,
  MessageDTO,
  MoonlightEvent,
  NavPage,
  PermissionMode,
  ProviderDTO,
  RoutingDTO,
  ServiceDTO,
  SessionContextStats,
  SessionDTO,
  SessionFilesResp,
  SkillDTO,
  StreamTurnBlock,
  SystemMemoryDTO,
  TaskDTO,
  ToolCallRecord,
} from './types';

export interface ToastItem {
  id: string;
  kind: 'info' | 'success' | 'error';
  message: string;
}

interface AppContextValue {
  theme: 'dark' | 'light';
  themeId: ThemeId;
  setThemeId: (id: ThemeId) => void;
  toggleTheme: () => void;
  page: NavPage;
  setPage: (p: NavPage) => void;
  cwd: string;
  setCwd: (cwd: string) => void;
  recentWorkspaces: string[];
  workspacePickerOpen: boolean;
  setWorkspacePickerOpen: (v: boolean) => void;
  newSessionModalOpen: boolean;
  setNewSessionModalOpen: (v: boolean) => void;
  newSessionInitialCwd: string | null;
  openNewSessionModal: (initialCwd?: string) => void;
  mountSkillModalOpen: boolean;
  setMountSkillModalOpen: (v: boolean) => void;
  selectWorkspace: (path: string, opts?: { createNewSession?: boolean }) => Promise<void>;
  openNativeFolderPicker: (opts?: { createNewSession?: boolean }) => Promise<void>;
  sessions: SessionDTO[];
  activeSessionId: string | null;
  activeSession: SessionDTO | null;
  draftEngine: EngineKind;
  draftMode: PermissionMode;
  draftModelOverride: string | null;
  messages: MessageDTO[];
  artifacts: ArtifactDTO[];
  sessionFiles: SessionFilesResp | null;
  contextStats: SessionContextStats | null;
  pendingApprovals: ApprovalItem[];
  streamTurn: StreamTurnBlock | null;
  wsConnected: boolean;
  daemonOnline: boolean;
  inspectorOpen: boolean;
  setInspectorOpen: (v: boolean) => void;
  inspectorTab: 'artifacts' | 'files' | 'tasks' | 'context';
  setInspectorTab: (t: 'artifacts' | 'files' | 'tasks' | 'context') => void;
  composerDraft: string;
  setComposerDraft: (s: string) => void;
  injectToChat: (text: string) => void;

  // Global cached resources
  systemMemory: SystemMemoryDTO | null;
  services: ServiceDTO[];
  clis: CLIDTO[];
  skills: SkillDTO[];
  providers: ProviderDTO[];
  routing: RoutingDTO | null;
  tasks: TaskDTO[];
  toasts: ToastItem[];
  pushToast: (kind: ToastItem['kind'], message: string) => void;
  dismissToast: (id: string) => void;

  // Actions
  refreshAll: () => Promise<void>;
  refreshSessions: () => Promise<void>;
  refreshServicesAndMemory: () => Promise<void>;
  refreshSkills: (targetCwd?: string) => Promise<void>;
  refreshTasks: () => Promise<void>;
  refreshSessionFiles: () => Promise<void>;
  refreshSessionContext: () => Promise<void>;
  selectSession: (id: string) => Promise<void>;
  createNewSession: (opts?: {
    title?: string;
    cwd?: string;
    engine?: EngineKind;
    mode?: PermissionMode;
    mount_skills?: string[];
    mount_mode?: 'symlink' | 'copy';
  }) => Promise<SessionDTO | null>;
  deleteSessionById: (id: string) => Promise<void>;
  updateActiveSession: (patch: {
    title?: string;
    cwd?: string;
    engine?: EngineKind;
    mode?: PermissionMode;
    model_override?: string | null;
    pinned?: boolean;
    archived?: boolean;
  }) => Promise<void>;
  sendChatMessage: (content: string, attachments?: AttachmentRef[]) => Promise<void>;
  cancelActiveTurn: () => Promise<void>;
  respondToApproval: (approvalId: string, decision: ApprovalDecision, reason?: string) => Promise<void>;
  sendFeedback: (messageId: string, feedback: 1 | -1 | 0) => Promise<void>;
  compactActiveSession: () => Promise<void>;
}

const AppContext = createContext<AppContextValue | null>(null);

const DEFAULT_CWD = '/Users/chenxiang/Downloads/Git/moonlight';

export const AppProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [themeId, setThemeIdState] = useState<ThemeId>(() => {
    const saved = localStorage.getItem('moonlight_theme_id');
    if (isValidThemeId(saved)) return saved;
    const legacy = localStorage.getItem('moonlight_theme');
    return legacy === 'light' ? 'paper' : 'moonlight';
  });
  const theme: 'dark' | 'light' = getThemeMeta(themeId).mode;
  const [page, setPage] = useState<NavPage>('chat');
  const [cwd, setCwd] = useState<string>(() => localStorage.getItem('moonlight_cwd') || DEFAULT_CWD);
  const [recentWorkspaces, setRecentWorkspaces] = useState<string[]>(() => {
    try {
      const raw = localStorage.getItem('moonlight_recent_workspaces');
      if (raw) {
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed)) return parsed.filter((x): x is string => typeof x === 'string' && x.trim().length > 0);
      }
    } catch {
      // ignore
    }
    return [
      '/Users/chenxiang/Downloads/Git/moonlight',
      '/Users/chenxiang/Downloads/Git/research-cli',
      '/Users/chenxiang/Downloads/knowledge/knowledge',
    ];
  });
  const [workspacePickerOpen, setWorkspacePickerOpen] = useState(false);
  const [newSessionModalOpen, setNewSessionModalOpen] = useState(false);
  const [newSessionInitialCwd, setNewSessionInitialCwd] = useState<string | null>(null);
  const [mountSkillModalOpen, setMountSkillModalOpen] = useState(false);
  const [sessions, setSessions] = useState<SessionDTO[]>([]);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [activeSession, setActiveSession] = useState<SessionDTO | null>(null);
  const [draftEngine, setDraftEngine] = useState<EngineKind>('deepagents');
  const [draftMode, setDraftMode] = useState<PermissionMode>('accept-edits');
  const [draftModelOverride, setDraftModelOverride] = useState<string | null>(null);
  const [messages, setMessages] = useState<MessageDTO[]>([]);
  const [artifacts, setArtifacts] = useState<ArtifactDTO[]>([]);
  const [sessionFiles, setSessionFiles] = useState<SessionFilesResp | null>(null);
  const [contextStats, setContextStats] = useState<SessionContextStats | null>(null);
  const [pendingApprovals, setPendingApprovals] = useState<ApprovalItem[]>([]);
  const [streamTurn, setStreamTurn] = useState<StreamTurnBlock | null>(null);
  const [wsConnected, setWsConnected] = useState(false);
  const [daemonOnline, setDaemonOnline] = useState(true);
  const [inspectorOpen, setInspectorOpen] = useState(true);
  const [inspectorTab, setInspectorTab] = useState<'artifacts' | 'files' | 'tasks' | 'context'>('files');
  const [composerDraft, setComposerDraft] = useState('');

  const [systemMemory, setSystemMemory] = useState<SystemMemoryDTO | null>(null);
  const [services, setServices] = useState<ServiceDTO[]>([]);
  const [clis, setClis] = useState<CLIDTO[]>([]);
  const [skills, setSkills] = useState<SkillDTO[]>([]);
  const [providers, setProviders] = useState<ProviderDTO[]>([]);
  const [routing, setRouting] = useState<RoutingDTO | null>(null);
  const [tasks, setTasks] = useState<TaskDTO[]>([]);
  const [toasts, setToasts] = useState<ToastItem[]>([]);

  const socketRef = useRef<SessionSocket | null>(null);
  const socketSessionIdRef = useRef<string | null>(null);
  const activeSessionIdRef = useRef<string | null>(null);
  activeSessionIdRef.current = activeSessionId;

  useEffect(() => {
    const root = document.documentElement;
    const meta = getThemeMeta(themeId);
    root.dataset.theme = themeId;
    if (meta.mode === 'dark') {
      root.classList.add('dark');
    } else {
      root.classList.remove('dark');
    }
    localStorage.setItem('moonlight_theme_id', themeId);
    localStorage.setItem('moonlight_theme', meta.mode);
    const desktopBridge = (
      window as unknown as {
        __moonlightDesktop?: { setTheme?: (mode: 'dark' | 'light', bgHex: string) => void };
      }
    ).__moonlightDesktop;
    desktopBridge?.setTheme?.(meta.mode, meta.swatches[0]);
  }, [themeId]);

  useEffect(() => {
    localStorage.setItem('moonlight_cwd', cwd);
  }, [cwd]);

  const recordRecentWorkspace = useCallback((path: string) => {
    const cleaned = path.trim();
    if (!cleaned) return;
    setRecentWorkspaces((prev) => {
      const next = [cleaned, ...prev.filter((p) => p !== cleaned)].slice(0, 12);
      try {
        localStorage.setItem('moonlight_recent_workspaces', JSON.stringify(next));
      } catch {
        // ignore
      }
      return next;
    });
  }, []);

  const setThemeId = useCallback((id: ThemeId) => {
    setThemeIdState(id);
  }, []);

  const toggleTheme = useCallback(() => {
    setThemeIdState((prev) => (getThemeMeta(prev).mode === 'dark' ? 'paper' : 'moonlight'));
  }, []);

  const dismissToast = useCallback((id: string) => {
    setToasts((prev) => prev.filter((t) => t.id !== id));
  }, []);

  const pushToast = useCallback((kind: ToastItem['kind'], message: string) => {
    const id = `${Date.now()}_${Math.random().toString(36).slice(2, 7)}`;
    setToasts((prev) => [...prev.slice(-4), { id, kind, message }]);
    window.setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id));
    }, 4500);
  }, []);

  const injectToChat = useCallback((text: string) => {
    setComposerDraft((prev) => (prev ? `${prev.trimEnd()} ${text}` : text));
    setPage('chat');
  }, []);

  const refreshServicesAndMemory = useCallback(async () => {
    const [memRes, svcRes] = await Promise.allSettled([api.systemMemory(), api.listServices()]);
    if (memRes.status === 'fulfilled') setSystemMemory(memRes.value);
    if (svcRes.status === 'fulfilled') setServices(svcRes.value);
  }, []);

  const refreshSkills = useCallback(
    async (targetCwd?: string) => {
      try {
        const list = await api.listSkills({ cwd: targetCwd || activeSession?.cwd || cwd });
        setSkills(list);
      } catch {
        // ignore offline
      }
    },
    [activeSession?.cwd, cwd],
  );

  const refreshTasks = useCallback(async () => {
    try {
      const list = await api.listTasks();
      setTasks(list);
    } catch {
      // ignore offline
    }
  }, []);

  const refreshSessions = useCallback(async () => {
    try {
      const list = await api.listSessions({ include_archived: true });
      setSessions(list);
      setDaemonOnline(true);
    } catch {
      setDaemonOnline(false);
    }
  }, []);

  const refreshSessionFiles = useCallback(async () => {
    const sid = activeSessionIdRef.current;
    if (!sid) return;
    try {
      const files = await api.getSessionFiles(sid);
      setSessionFiles(files);
    } catch {
      // ignore
    }
  }, []);

  const refreshSessionContext = useCallback(async () => {
    const sid = activeSessionIdRef.current;
    if (!sid) {
      setContextStats(null);
      return;
    }
    try {
      const stats = await api.getSessionContext(sid);
      setContextStats(stats);
    } catch {
      // ignore
    }
  }, []);

  const loadSessionDetail = useCallback(async (id: string) => {
    try {
      const detail = await api.getSession(id);
      setActiveSession(detail.session);
      setMessages(detail.messages || []);
      setArtifacts(detail.artifacts || []);
      setPendingApprovals(detail.pending_approvals || []);
      setContextStats(detail.context_stats || null);
      if (detail.session?.cwd) {
        setCwd(detail.session.cwd);
      }
      api.getSessionFiles(id).then(setSessionFiles).catch(() => {});
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Failed to load session');
    }
  }, [pushToast]);

  const selectSession = useCallback(
    async (id: string) => {
      setActiveSessionId(id);
      setStreamTurn(null);
      await loadSessionDetail(id);
    },
    [loadSessionDetail],
  );

  const openNewSessionModal = useCallback((initialCwd?: string) => {
    setNewSessionInitialCwd(initialCwd?.trim() || null);
    setNewSessionModalOpen(true);
  }, []);

  const createNewSession = useCallback(
    async (opts?: {
      title?: string;
      cwd?: string;
      engine?: EngineKind;
      mode?: PermissionMode;
      mount_skills?: string[];
      mount_mode?: 'symlink' | 'copy';
    }) => {
      try {
        const targetCwd = opts?.cwd || cwd;
        const created = await api.createSession({
          title: opts?.title || 'New Session',
          cwd: targetCwd,
          engine: opts?.engine || draftEngine,
          mode: opts?.mode || draftMode,
          model_override: draftModelOverride,
          mount_skills: opts?.mount_skills,
          mount_mode: opts?.mount_mode,
        });
        if (created.cwd) {
          setCwd(created.cwd);
          recordRecentWorkspace(created.cwd);
        }
        await refreshSessions();
        setActiveSessionId(created.id);
        setActiveSession(created);
        setMessages([]);
        setArtifacts([]);
        setPendingApprovals([]);
        setStreamTurn(null);
        setPage('chat');
        setInspectorOpen(true);
        setInspectorTab('files');
        api.getSessionFiles(created.id).then(setSessionFiles).catch(() => {});
        api.getSessionContext(created.id).then(setContextStats).catch(() => {});
        void refreshSkills(created.cwd || targetCwd);
        return created;
      } catch (err) {
        pushToast('error', err instanceof Error ? err.message : 'Failed to create session');
        return null;
      }
    },
    [cwd, draftEngine, draftMode, draftModelOverride, pushToast, recordRecentWorkspace, refreshSessions, refreshSkills],
  );

  const deleteSessionById = useCallback(
    async (id: string) => {
      try {
        await api.deleteSession(id);
        const remaining = sessions.filter((s) => s.id !== id);
        setSessions(remaining);
        if (activeSessionIdRef.current === id) {
          const next = remaining.find((s) => !s.archived) || remaining[0];
          if (next) {
            setActiveSessionId(next.id);
            setStreamTurn(null);
            await loadSessionDetail(next.id);
          } else {
            setActiveSessionId(null);
            setActiveSession(null);
            setMessages([]);
            setArtifacts([]);
            setSessionFiles(null);
            setContextStats(null);
            setPendingApprovals([]);
            setStreamTurn(null);
          }
        }
      } catch (err) {
        pushToast('error', err instanceof Error ? err.message : 'Failed to delete session');
      }
    },
    [loadSessionDetail, pushToast, sessions],
  );

  const refreshAll = useCallback(async () => {
    try {
      await api.health();
      setDaemonOnline(true);
    } catch {
      setDaemonOnline(false);
    }
    const [sessRes, memRes, svcRes, cliRes, skillRes, provRes, routRes, taskRes] = await Promise.allSettled([
      api.listSessions({ include_archived: true }),
      api.systemMemory(),
      api.listServices(),
      api.listCLIs(),
      api.listSkills({ cwd }),
      api.listProviders(),
      api.getRouting(),
      api.listTasks(),
    ]);
    if (sessRes.status === 'fulfilled') {
      setSessions(sessRes.value);
      if (!activeSessionIdRef.current && sessRes.value.length > 0) {
        const first = sessRes.value.find((s) => !s.archived) || sessRes.value[0];
        setActiveSessionId(first.id);
        void loadSessionDetail(first.id);
      }
    }
    if (memRes.status === 'fulfilled') setSystemMemory(memRes.value);
    if (svcRes.status === 'fulfilled') setServices(svcRes.value);
    if (cliRes.status === 'fulfilled') setClis(cliRes.value);
    if (skillRes.status === 'fulfilled') setSkills(skillRes.value);
    if (provRes.status === 'fulfilled') setProviders(provRes.value);
    if (routRes.status === 'fulfilled') setRouting(routRes.value);
    if (taskRes.status === 'fulfilled') setTasks(taskRes.value);
  }, [loadSessionDetail]);

  useEffect(() => {
    void refreshSkills(activeSession?.cwd || cwd);
  }, [activeSession?.cwd, cwd, refreshSkills]);

  useEffect(() => {
    void refreshAll();
    const timer = window.setInterval(() => {
      void refreshServicesAndMemory();
      void refreshTasks();
    }, 8000);
    return () => window.clearInterval(timer);
  }, [refreshAll, refreshServicesAndMemory, refreshTasks]);

  const handleMoonlightEvent = useCallback(
    (ev: MoonlightEvent) => {
      const d = ev.data || {};
      switch (ev.type) {
        case 'turn.started': {
          setStreamTurn({
            turnId: ev.turn_id,
            thinking: '',
            text: '',
            tools: [],
            approvals: [],
            artifacts: [],
            citations: [],
            status: 'running',
          });
          break;
        }
        case 'assistant.thinking.delta': {
          const delta = String(d.delta ?? d.text ?? '');
          setStreamTurn((prev) =>
            prev
              ? { ...prev, thinking: prev.thinking + delta }
              : {
                  turnId: ev.turn_id,
                  thinking: delta,
                  text: '',
                  tools: [],
                  approvals: [],
                  artifacts: [],
                  citations: [],
                  status: 'running',
                },
          );
          break;
        }
        case 'assistant.text.delta': {
          const delta = String(d.delta ?? d.text ?? '');
          setStreamTurn((prev) =>
            prev
              ? { ...prev, text: prev.text + delta }
              : {
                  turnId: ev.turn_id,
                  thinking: '',
                  text: delta,
                  tools: [],
                  approvals: [],
                  artifacts: [],
                  citations: [],
                  status: 'running',
                },
          );
          break;
        }
        case 'tool.proposed':
        case 'tool.started': {
          const toolName = String(d.tool_name || d.name || 'tool');
          const toolCallId = String(d.tool_call_id || d.call_id || `${toolName}_${ev.id}`);
          const args = (d.args as Record<string, unknown>) || {};
          const nextStatus: ToolCallRecord['status'] = ev.type === 'tool.proposed' ? 'proposed' : 'running';
          setStreamTurn((prev) => {
            const base: StreamTurnBlock = prev || {
              turnId: ev.turn_id || 'resumed',
              thinking: '',
              text: '',
              tools: [],
              approvals: [],
              artifacts: [],
              citations: [],
              status: 'running',
            };
            const idx = base.tools.findIndex(
              (t) => (t.tool_call_id && t.tool_call_id === toolCallId) || (t.tool_name === toolName && t.status === 'proposed'),
            );
            const tools = [...base.tools];
            if (idx >= 0) {
              tools[idx] = { ...tools[idx], tool_call_id: toolCallId, status: nextStatus, args: { ...tools[idx].args, ...args } };
            } else {
              tools.push({ tool_call_id: toolCallId, tool_name: toolName, args, status: nextStatus, output: '' });
            }
            return { ...base, tools };
          });
          break;
        }
        case 'tool.output.delta': {
          const toolCallId = String(d.tool_call_id || d.call_id || '');
          const toolName = String(d.tool_name || '');
          const delta = String(d.delta ?? d.output ?? '');
          setStreamTurn((prev) => {
            const base: StreamTurnBlock = prev || {
              turnId: ev.turn_id || 'resumed',
              thinking: '',
              text: '',
              tools: [],
              approvals: [],
              artifacts: [],
              citations: [],
              status: 'running',
            };
            let matched = false;
            const tools = base.tools.map((t) => {
              if ((toolCallId && t.tool_call_id === toolCallId) || (!toolCallId && t.tool_name === toolName && t.status === 'running')) {
                matched = true;
                return { ...t, output: (t.output || '') + delta };
              }
              return t;
            });
            if (!matched && (toolName || toolCallId)) {
              tools.push({
                tool_call_id: toolCallId,
                tool_name: toolName || 'tool',
                status: 'running',
                output: delta,
              });
            }
            return { ...base, tools };
          });
          break;
        }
        case 'tool.completed':
        case 'tool.rejected': {
          const toolCallId = String(d.tool_call_id || d.call_id || '');
          const toolName = String(d.tool_name || d.name || '');
          const outputStr = typeof d.output === 'string' ? d.output : d.output ? JSON.stringify(d.output, null, 2) : '';
          const diffStr = typeof d.diff === 'string' ? d.diff : undefined;
          const citations = Array.isArray(d.citations) ? (d.citations as KBCitation[]) : undefined;
          const hasFailed = d.ok === false || Boolean(d.error);
          const status: ToolCallRecord['status'] =
            ev.type === 'tool.rejected' ? 'rejected' : hasFailed ? 'failed' : 'completed';
          const errMsg = d.error
            ? String(d.error)
            : d.ok === false
              ? outputStr || 'Tool failed (ok=false)'
              : undefined;
          if (ev.type === 'tool.rejected') {
            const aid = String(d.approval_id || d.id || '');
            if (aid) {
              setPendingApprovals((prev) => prev.filter((a) => a.id !== aid));
            }
          }
          setStreamTurn((prev) => {
            const base: StreamTurnBlock = prev || {
              turnId: ev.turn_id || 'resumed',
              thinking: '',
              text: '',
              tools: [],
              approvals: [],
              artifacts: [],
              citations: [],
              status: 'running',
            };
            let matched = false;
            const tools = base.tools.map((t) => {
              if (!matched && ((toolCallId && t.tool_call_id === toolCallId) || (t.tool_name === toolName && t.status !== 'completed'))) {
                matched = true;
                return {
                  ...t,
                  status,
                  output: outputStr || t.output,
                  diff: diffStr || t.diff,
                  error: errMsg,
                  citations: citations || t.citations,
                };
              }
              return t;
            });
            if (!matched && toolName) {
              tools.push({
                tool_call_id: toolCallId,
                tool_name: toolName,
                status,
                output: outputStr,
                diff: diffStr,
                error: errMsg,
                citations,
              });
            }
            const nextCitations = citations ? [...base.citations, ...citations] : base.citations;
            const aid = ev.type === 'tool.rejected' ? String(d.approval_id || d.id || '') : '';
            const nextApprovals = aid
              ? base.approvals.map((a) => (a.id === aid ? { ...a, status: 'deny' as ApprovalDecision } : a))
              : base.approvals;
            return { ...base, tools, citations: nextCitations, approvals: nextApprovals };
          });
          void refreshSessionFiles();
          break;
        }
        case 'tool.approval_required': {
          const approval: ApprovalItem = {
            id: String(d.approval_id || d.id || ev.id),
            approval_id: String(d.approval_id || d.id || ev.id),
            session_id: ev.session_id,
            turn_id: ev.turn_id,
            tool_name: String(d.tool_name || 'tool'),
            action_category: String(d.action_category || 'shell'),
            args: (d.args as Record<string, unknown>) || {},
            command_preview: String(d.command_preview || JSON.stringify(d.args || {})),
            status: 'pending',
            created_at: ev.timestamp,
          };
          setPendingApprovals((prev) => [...prev.filter((a) => a.id !== approval.id), approval]);
          setStreamTurn((prev) =>
            prev
              ? { ...prev, approvals: [...prev.approvals.filter((a) => a.id !== approval.id), approval] }
              : {
                  turnId: ev.turn_id || 'resumed',
                  thinking: '',
                  text: '',
                  tools: [],
                  approvals: [approval],
                  artifacts: [],
                  citations: [],
                  status: 'running',
                },
          );
          break;
        }
        case 'tool.approved': {
          const aid = String(d.approval_id || d.id || '');
          const dec = (d.decision as ApprovalDecision) || 'allow_once';
          setPendingApprovals((prev) => prev.filter((a) => a.id !== aid));
          setStreamTurn((prev) => {
            const base: StreamTurnBlock = prev || {
              turnId: ev.turn_id || 'resumed',
              thinking: '',
              text: '',
              tools: [],
              approvals: [],
              artifacts: [],
              citations: [],
              status: 'running',
            };
            return {
              ...base,
              approvals: base.approvals.map((a) => (a.id === aid ? { ...a, status: dec } : a)),
            };
          });
          break;
        }
        case 'artifact.created': {
          const art = (d.artifact as ArtifactDTO) || (d as unknown as ArtifactDTO);
          if (art?.id) {
            setArtifacts((prev) => [...prev.filter((a) => a.id !== art.id), art]);
            setStreamTurn((prev) => {
              const base: StreamTurnBlock = prev || {
                turnId: ev.turn_id || 'resumed',
                thinking: '',
                text: '',
                tools: [],
                approvals: [],
                artifacts: [],
                citations: [],
                status: 'running',
              };
              return { ...base, artifacts: [...base.artifacts.filter((a) => a.id !== art.id), art] };
            });
          }
          break;
        }
        case 'dispatch.task.created':
        case 'dispatch.task.progress':
        case 'dispatch.task.completed': {
          void refreshTasks();
          break;
        }
        case 'service.status.changed': {
          void refreshServicesAndMemory();
          break;
        }
        case 'turn.completed':
        case 'turn.failed':
        case 'turn.cancelled': {
          const finalStatus =
            ev.type === 'turn.completed' ? 'completed' : ev.type === 'turn.cancelled' ? 'cancelled' : 'failed';
          setStreamTurn((prev) =>
            prev
              ? {
                  ...prev,
                  status: finalStatus,
                  error: d.error ? String(d.error) : undefined,
                }
              : null,
          );
          if (ev.type === 'turn.completed' && d.context_stats && typeof d.context_stats === 'object') {
            setContextStats(d.context_stats as SessionContextStats);
          }
          if (ev.type === 'turn.failed' && d.error) {
            pushToast('error', String(d.error));
          }
          const sid = activeSessionIdRef.current;
          if (sid) {
            void loadSessionDetail(sid).then(() => {
              setStreamTurn(null);
            });
            void refreshSessions();
          }
          break;
        }
      }
    },
    [loadSessionDetail, pushToast, refreshServicesAndMemory, refreshSessionFiles, refreshSessions, refreshTasks],
  );

  const openSessionSocket = useCallback(
    (sessionId: string): SessionSocket => {
      if (socketRef.current && socketSessionIdRef.current === sessionId) {
        return socketRef.current;
      }
      if (socketRef.current) {
        socketRef.current.close();
        socketRef.current = null;
        socketSessionIdRef.current = null;
        setWsConnected(false);
      }
      const sock = new SessionSocket(
        sessionId,
        (msg) => {
          if (msg.type === 'pong') return;
          handleMoonlightEvent(msg);
        },
        (connected) => setWsConnected(connected),
      );
      socketRef.current = sock;
      socketSessionIdRef.current = sessionId;
      return sock;
    },
    [handleMoonlightEvent],
  );

  // Connect WebSocket for active session
  useEffect(() => {
    if (!activeSessionId) {
      if (socketRef.current) {
        socketRef.current.close();
        socketRef.current = null;
        socketSessionIdRef.current = null;
        setWsConnected(false);
      }
      return;
    }
    const sock = openSessionSocket(activeSessionId);
    return () => {
      if (socketRef.current === sock) {
        sock.close();
        socketRef.current = null;
        socketSessionIdRef.current = null;
      }
    };
  }, [activeSessionId, openSessionSocket]);

  const updateActiveSession = useCallback(
    async (patch: {
      title?: string;
      engine?: EngineKind;
      mode?: PermissionMode;
      model_override?: string | null;
      pinned?: boolean;
      archived?: boolean;
    }) => {
      if (!activeSessionId) {
        if (patch.engine !== undefined) setDraftEngine(patch.engine);
        if (patch.mode !== undefined) setDraftMode(patch.mode);
        if (patch.model_override !== undefined) setDraftModelOverride(patch.model_override);
        return;
      }
      try {
        const updated = await api.updateSession(activeSessionId, patch);
        setActiveSession(updated);
        setSessions((prev) => prev.map((s) => (s.id === updated.id ? updated : s)));
        if (patch.model_override !== undefined) {
          void refreshSessionContext();
        }
      } catch (err) {
        pushToast('error', err instanceof Error ? err.message : 'Failed to update session');
      }
    },
    [activeSessionId, pushToast, refreshSessionContext],
  );

  const sendChatMessage = useCallback(
    async (content: string, attachments?: AttachmentRef[]) => {
      let targetSessionId = activeSessionId;
      let targetSession = activeSession;
      if (!targetSessionId) {
        const created = await createNewSession({ title: content.slice(0, 42) || 'New Session' });
        if (!created) return;
        targetSessionId = created.id;
        targetSession = created;
      }

      // Ensure WebSocket is connected for targetSessionId before sending fast turns
      const sock = openSessionSocket(targetSessionId);
      const wsReady = await sock.waitForOpen(1200);

      // Optimistic user message display (including attached image/audio chips)
      const optimisticContent =
        attachments && attachments.length > 0
          ? `${content ? `${content}\n\n` : ''}[Attachments]\n${attachments
              .map((a) => `- ${a.filename}: ${a.path} (${a.mime_type})`)
              .join('\n')}`
          : content;
      const optimisticUser: MessageDTO = {
        id: `local_${Date.now()}`,
        session_id: targetSessionId,
        turn_id: `pending_${Date.now()}`,
        role: 'user',
        content: optimisticContent,
        created_at: new Date().toISOString(),
      };
      setMessages((prev) => [...prev, optimisticUser]);
      setStreamTurn({
        turnId: optimisticUser.turn_id,
        thinking: '',
        text: '',
        tools: [],
        approvals: [],
        artifacts: [],
        citations: [],
        status: 'running',
      });

      try {
        const resp = await api.sendMessage(targetSessionId, {
          content,
          attachments,
          mode: targetSession?.mode ?? draftMode,
          engine: targetSession?.engine ?? draftEngine,
          model_override: targetSession?.model_override ?? draftModelOverride,
        });
        setStreamTurn((prev) => (prev ? { ...prev, turnId: resp.turn_id } : prev));
        if (!wsReady) {
          // Fallback reconcile in case WS missed events while connecting
          window.setTimeout(() => {
            if (activeSessionIdRef.current === targetSessionId) {
              void loadSessionDetail(targetSessionId).then(() => {
                setStreamTurn((curr) => (curr?.turnId === resp.turn_id && curr.status === 'running' ? null : curr));
              });
              void refreshSessions();
            }
          }, 1200);
        }
      } catch (err) {
        setStreamTurn(null);
        pushToast('error', err instanceof Error ? err.message : 'Failed to send message');
      }
    },
    [
      activeSession,
      activeSessionId,
      createNewSession,
      draftEngine,
      draftMode,
      draftModelOverride,
      loadSessionDetail,
      openSessionSocket,
      pushToast,
      refreshSessions,
    ],
  );

  const cancelActiveTurn = useCallback(async () => {
    if (!activeSessionId) return;
    try {
      await api.cancelSession(activeSessionId, streamTurn?.turnId);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Cancel failed');
    }
  }, [activeSessionId, pushToast, streamTurn?.turnId]);

  const respondToApproval = useCallback(
    async (approvalId: string, decision: ApprovalDecision, reason?: string) => {
      if (!activeSessionId) return;
      try {
        await api.respondApproval(activeSessionId, approvalId, { decision, reason });
        setPendingApprovals((prev) => prev.filter((a) => a.id !== approvalId));
        setStreamTurn((prev) =>
          prev
            ? {
                ...prev,
                approvals: prev.approvals.map((a) => (a.id === approvalId ? { ...a, status: decision, reason } : a)),
              }
            : prev,
        );
      } catch (err) {
        pushToast('error', err instanceof Error ? err.message : 'Failed to submit approval');
      }
    },
    [activeSessionId, pushToast],
  );

  const sendFeedback = useCallback(
    async (messageId: string, feedback: 1 | -1 | 0) => {
      if (!activeSessionId) return;
      try {
        await api.sendFeedback(activeSessionId, messageId, feedback);
        setMessages((prev) => prev.map((m) => (m.id === messageId ? { ...m, feedback } : m)));
        pushToast('success', feedback === 1 ? 'Marked helpful for L2 traces' : 'Feedback saved');
      } catch (err) {
        pushToast('error', err instanceof Error ? err.message : 'Feedback failed');
      }
    },
    [activeSessionId, pushToast],
  );

  const compactActiveSession = useCallback(async () => {
    if (!activeSessionId) return;
    try {
      const res = await api.compactSession(activeSessionId);
      if (res.context_stats) {
        setContextStats(res.context_stats);
      }
      await loadSessionDetail(activeSessionId);
      const savedMsg =
        typeof res.compacted_count === 'number' && res.compacted_count > 0
          ? `Compacted ${res.compacted_count} older message(s)`
          : res.summary
            ? 'Session compacted'
            : 'Context is already compact';
      pushToast('success', savedMsg);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Compaction failed');
    }
  }, [activeSessionId, loadSessionDetail, pushToast]);

  const selectWorkspace = useCallback(
    async (nextPath: string, opts?: { createNewSession?: boolean }) => {
      const cleaned = nextPath.trim();
      if (!cleaned) return;
      const folderName = cleaned.split('/').filter(Boolean).pop() || cleaned;
      recordRecentWorkspace(cleaned);

      if (opts?.createNewSession) {
        const created = await createNewSession({ title: `${folderName} Session`, cwd: cleaned });
        if (created) {
          api.getSessionFiles(created.id).then(setSessionFiles).catch(() => {});
          pushToast('success', `Opened new session in ${folderName}`);
        }
        return;
      }

      const sid = activeSessionIdRef.current;
      if (sid) {
        if (activeSession?.cwd === cleaned) {
          return;
        }
        // Codex standard: existing session cwd is locked; open New Session modal prefilled with target folder
        openNewSessionModal(cleaned);
        pushToast(
          'info',
          `Current session workspace is locked — configure a new session in "${folderName}"`,
        );
        return;
      }

      setCwd(cleaned);
      pushToast('success', `Workspace set to ${folderName}`);
    },
    [activeSession?.cwd, createNewSession, openNewSessionModal, pushToast, recordRecentWorkspace],
  );

  const openNativeFolderPicker = useCallback(
    async (opts?: { createNewSession?: boolean }) => {
      try {
        const res = await api.pickWorkspaceFolder(cwd);
        if (res.ok && res.path) {
          await selectWorkspace(res.path, opts);
        } else if (!res.cancelled) {
          // Fall back to the in-app Folder Browser modal if native picker isn't available
          setWorkspacePickerOpen(true);
        }
      } catch {
        setWorkspacePickerOpen(true);
      }
    },
    [cwd, selectWorkspace],
  );

  // Listen for Cmd+O / Cmd+N events dispatched by Moonlight.app menu bar
  useEffect(() => {
    const onWorkspace = (ev: Event) => {
      const detail = (ev as CustomEvent<{ path?: string }>).detail;
      if (detail?.path) {
        void selectWorkspace(detail.path);
      }
    };
    const onNewSession = () => {
      openNewSessionModal();
    };
    window.addEventListener('moonlight:workspace-selected', onWorkspace);
    window.addEventListener('moonlight:new-session-modal', onNewSession);
    return () => {
      window.removeEventListener('moonlight:workspace-selected', onWorkspace);
      window.removeEventListener('moonlight:new-session-modal', onNewSession);
    };
  }, [openNewSessionModal, selectWorkspace]);

  return (
    <AppContext.Provider
      value={{
        theme,
        themeId,
        setThemeId,
        toggleTheme,
        page,
        setPage,
        cwd,
        setCwd,
        recentWorkspaces,
        workspacePickerOpen,
        setWorkspacePickerOpen,
        newSessionModalOpen,
        setNewSessionModalOpen,
        newSessionInitialCwd,
        openNewSessionModal,
        mountSkillModalOpen,
        setMountSkillModalOpen,
        selectWorkspace,
        openNativeFolderPicker,
        sessions,
        activeSessionId,
        activeSession,
        draftEngine,
        draftMode,
        draftModelOverride,
        messages,
        artifacts,
        sessionFiles,
        contextStats,
        pendingApprovals,
        streamTurn,
        wsConnected,
        daemonOnline,
        inspectorOpen,
        setInspectorOpen,
        inspectorTab,
        setInspectorTab,
        composerDraft,
        setComposerDraft,
        injectToChat,
        systemMemory,
        services,
        clis,
        skills,
        providers,
        routing,
        tasks,
        toasts,
        pushToast,
        dismissToast,
        refreshAll,
        refreshSessions,
        refreshServicesAndMemory,
        refreshSkills,
        refreshTasks,
        refreshSessionFiles,
        refreshSessionContext,
        selectSession,
        createNewSession,
        deleteSessionById,
        updateActiveSession,
        sendChatMessage,
        cancelActiveTurn,
        respondToApproval,
        sendFeedback,
        compactActiveSession,
      }}
    >
      {children}
    </AppContext.Provider>
  );
};

export function useApp(): AppContextValue {
  const ctx = useContext(AppContext);
  if (!ctx) throw new Error('useApp must be used inside AppProvider');
  return ctx;
}
