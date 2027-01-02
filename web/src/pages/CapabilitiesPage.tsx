import React, { useEffect, useMemo, useRef, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import {
  Activity,
  AlertCircle,
  CheckCircle2,
  Cpu,
  ExternalLink,
  Eye,
  FileText,
  FlaskConical,
  Globe,
  Loader2,
  Play,
  Power,
  RefreshCw,
  Search,
  Send,
  Sparkles,
  Square,
  Terminal,
  Upload,
  X,
  Zap,
} from 'lucide-react';
import { api } from '../lib/api';
import { useApp } from '../lib/store';
import { connectTestSocket } from '../lib/ws';
import { DirectOfflineTestModal } from '../components/DirectOfflineTestModal';
import type {
  CLIDTO,
  CapabilityTestResultItem,
  ServiceDTO,
  SkillDTO,
  StudioDTO,
  TestWSServerMsg,
} from '../lib/types';

type HubSection = 'all' | 'services' | 'clis' | 'skills' | 'studios';

export const CapabilitiesPage: React.FC = () => {
  const {
    systemMemory,
    services,
    clis,
    skills,
    refreshServicesAndMemory,
    refreshSkills,
    refreshSessionFiles,
    refreshAll,
    refreshTasks,
    injectToChat,
    setPage,
    cwd,
    pushToast,
  } = useApp();

  const [section, setSection] = useState<HubSection>('all');
  const [studios, setStudios] = useState<StudioDTO[]>([]);
  const [busyAction, setBusyAction] = useState<string | null>(null);

  // Live Capability Test state
  const [testRunId, setTestRunId] = useState<string | null>(null);
  const [testRunning, setTestRunning] = useState(false);
  const [testTotal, setTestTotal] = useState(0);
  const [testItems, setTestItems] = useState<CapabilityTestResultItem[]>([]);
  const [testSummary, setTestSummary] = useState<Record<string, unknown> | null>(null);
  const testSocketRef = useRef<ReturnType<typeof connectTestSocket> | null>(null);

  // Modals / Drawers
  const [logService, setLogService] = useState<{ svc: ServiceDTO; logs: string } | null>(null);
  const [directTestService, setDirectTestService] = useState<ServiceDTO | null>(null);
  const [dispatchCLI, setDispatchCLI] = useState<CLIDTO | null>(null);
  const [dispatchPrompt, setDispatchPrompt] = useState('');
  const [dispatchCwd, setDispatchCwd] = useState(cwd);
  const [dispatchBg, setDispatchBg] = useState(true);
  const [drawerSkill, setDrawerSkill] = useState<SkillDTO | null>(null);
  const [embedStudio, setEmbedStudio] = useState<StudioDTO | null>(null);

  // Skill filters
  const [skillQuery, setSkillQuery] = useState('');
  const [skillCategory, setSkillCategory] = useState('all');
  const [skillFilterMode, setSkillFilterMode] = useState<
    'all' | 'active' | 'workspace' | 'library' | 'ready' | 'offline'
  >('all');

  const handleMountSkill = async (skillName: string, mode: 'symlink' | 'copy' = 'symlink') => {
    setBusyAction(`mount_${skillName}`);
    try {
      await api.mountSkill(skillName, cwd, mode);
      await refreshSkills(cwd);
      void refreshSessionFiles();
      pushToast('success', `Mounted "${skillName}" to ${cwd.split('/').pop()}/.agents/skills (${mode})`);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : `Mount ${skillName} failed`);
    } finally {
      setBusyAction(null);
    }
  };

  const handleUnmountSkill = async (skillName: string) => {
    setBusyAction(`unmount_${skillName}`);
    try {
      await api.unmountSkill(skillName, cwd);
      await refreshSkills(cwd);
      void refreshSessionFiles();
      pushToast('info', `Unmounted "${skillName}" from workspace`);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : `Unmount ${skillName} failed`);
    } finally {
      setBusyAction(null);
    }
  };

  const loadStudios = async () => {
    try {
      const list = await api.listStudios();
      setStudios(list);
    } catch {
      // ignore offline
    }
  };

  useEffect(() => {
    void loadStudios();
    return () => {
      testSocketRef.current?.close();
    };
  }, []);

  const startCapabilityTest = async (
    mode: 'quick' | 'full' | 'single',
    category?: 'service' | 'cli' | 'skill' | 'kb' | 'evolution' | 'provider',
    targetId?: string,
  ) => {
    testSocketRef.current?.close();
    setTestRunning(true);
    setTestItems([]);
    setTestSummary(null);
    setTestTotal(0);

    try {
      const resp = await api.runCapabilityTest({ mode, category, target_id: targetId });
      setTestRunId(resp.run_id);
      if (resp.results && resp.results.length > 0) {
        setTestItems(resp.results);
        setTestTotal(resp.results.length);
      }
      if (resp.summary) setTestSummary(resp.summary);
      if (resp.status === 'completed' || resp.status === 'done') {
        setTestRunning(false);
        return;
      }

      let completedReceived = false;
      const sock = connectTestSocket(
        resp.run_id,
        (msg: TestWSServerMsg) => {
          if (msg.type === 'test.started') {
            setTestTotal(msg.total);
          } else if (msg.type === 'test.item') {
            setTestItems((prev) => {
              const key = `${msg.category}:${msg.id}`;
              const idx = prev.findIndex((x) => `${x.category}:${x.id}` === key);
              if (idx >= 0) {
                const next = [...prev];
                next[idx] = msg;
                return next;
              }
              return [...prev, msg];
            });
          } else if (msg.type === 'test.completed') {
            completedReceived = true;
            setTestSummary(msg.summary);
            setTestRunning(false);
            void refreshAll();
          }
        },
        (connected) => {
          if (!connected && !completedReceived) {
            setTestRunning(false);
          }
        },
      );
      testSocketRef.current = sock;
    } catch (err) {
      setTestRunning(false);
      pushToast('error', err instanceof Error ? err.message : 'Capability test failed');
    }
  };

  const handleServiceAction = async (svc: ServiceDTO, action: 'start' | 'stop' | 'preload' | 'unload') => {
    setBusyAction(`svc:${svc.id}:${action}`);
    try {
      await api.serviceAction(svc.id, action);
      await refreshServicesAndMemory();
      pushToast('success', `${svc.name}: ${action} completed`);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : `Failed to ${action} ${svc.name}`);
    } finally {
      setBusyAction(null);
    }
  };

  const handleOpenServiceLogs = async (svc: ServiceDTO) => {
    try {
      const res = await api.getServiceLogs(svc.id, 200);
      const text = res.logs || (res.lines ? res.lines.join('\n') : '') || 'No log output yet.';
      setLogService({ svc, logs: text });
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Failed to fetch logs');
    }
  };

  const handleStudioAction = async (st: StudioDTO, action: 'start' | 'stop') => {
    setBusyAction(`studio:${st.id}:${action}`);
    try {
      await api.studioAction(st.id, action);
      await loadStudios();
      pushToast('success', `${st.name} ${action}ped`);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : `Failed to ${action} ${st.name}`);
    } finally {
      setBusyAction(null);
    }
  };

  const handleQuickDispatchSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!dispatchCLI || !dispatchPrompt.trim()) return;
    setBusyAction(`dispatch:${dispatchCLI.name}`);
    try {
      const res = await api.dispatchCLI({
        cli_name: dispatchCLI.name,
        prompt_or_args: dispatchPrompt.trim(),
        cwd: dispatchCwd.trim() || cwd,
        background: dispatchBg,
      });
      await refreshTasks();
      pushToast('success', `Dispatched ${dispatchCLI.name} (Task ${res.task_id})`);
      setDispatchCLI(null);
      setDispatchPrompt('');
      setPage('tasks');
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Dispatch failed');
    } finally {
      setBusyAction(null);
    }
  };

  const skillCategories = useMemo(() => {
    const cats = new Set<string>();
    for (const s of skills) if (s.category) cats.add(s.category);
    return ['all', ...Array.from(cats).sort()];
  }, [skills]);

  const filteredSkills = useMemo(() => {
    const q = skillQuery.trim().toLowerCase();
    return skills.filter((s) => {
      if (skillCategory !== 'all' && s.category !== skillCategory) return false;
      if (skillFilterMode === 'active' && !s.active_in_session) return false;
      if (skillFilterMode === 'workspace' && !s.in_workspace) return false;
      if (skillFilterMode === 'library' && s.active_in_session) return false;
      if (skillFilterMode === 'ready' && !s.ready) return false;
      if (skillFilterMode === 'offline' && s.required_env.length > 0) return false;
      if (!q) return true;
      return (
        s.name.toLowerCase().includes(q) ||
        s.description.toLowerCase().includes(q) ||
        s.when_to_trigger.toLowerCase().includes(q) ||
        s.category.toLowerCase().includes(q)
      );
    });
  }, [skills, skillQuery, skillCategory, skillFilterMode]);

  const studioGroups = useMemo(() => {
    const map = new Map<string, StudioDTO[]>();
    for (const st of studios) {
      const grp = st.group || 'General';
      map.set(grp, [...(map.get(grp) || []), st]);
    }
    return Array.from(map.entries());
  }, [studios]);

  const totalGb = systemMemory?.total_gb ?? 32;
  const usedGb = systemMemory?.used_gb ?? 0;
  const localActiveGb = systemMemory?.active_local_models_gb ?? 0;
  const budgetGb = systemMemory?.local_models_budget_gb ?? 16;
  const usedPct = Math.min(100, (usedGb / Math.max(1, totalGb)) * 100);
  const budgetPct = Math.min(100, (localActiveGb / Math.max(1, budgetGb)) * 100);

  return (
    <div className="flex-1 overflow-y-auto p-5 md:p-7 space-y-6">
      {/* Header + Memory Gauge + Live Test Actions */}
      <div className="flex flex-col gap-4 rounded-2xl border bg-white p-5 shadow-sm dark:bg-[#10141e]">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <h1 className="text-lg font-semibold text-slate-900 dark:text-slate-100">Capabilities Hub</h1>
            <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
              Apple Silicon 32GB local MLX services, external CLI orchestrators, local skills & 16 Web Studios
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              onClick={() => void refreshAll().then(loadStudios)}
              className="flex items-center gap-1.5 rounded-xl border px-3 py-1.5 text-xs font-medium hover:bg-slate-100 dark:hover:bg-slate-800"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              Refresh
            </button>
            <button
              disabled={testRunning}
              onClick={() => void startCapabilityTest('quick')}
              className="flex items-center gap-1.5 rounded-xl border border-emerald-500/40 bg-emerald-500/10 px-3.5 py-1.5 text-xs font-semibold text-emerald-700 hover:bg-emerald-500/20 dark:text-emerald-300 disabled:opacity-50"
            >
              <Zap className="h-3.5 w-3.5" />
              Quick Check (&lt;5s)
            </button>
            <button
              disabled={testRunning}
              onClick={() => void startCapabilityTest('full')}
              className="flex items-center gap-1.5 rounded-xl bg-indigo-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-indigo-500 disabled:opacity-50"
            >
              {testRunning ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <FlaskConical className="h-3.5 w-3.5" />}
              Full Live Test
            </button>
          </div>
        </div>

        {/* 32GB Unified Memory Gauge */}
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          <div className="rounded-xl border bg-slate-50 p-3.5 dark:bg-slate-900/60">
            <div className="flex items-center justify-between text-xs">
              <span className="font-medium text-slate-700 dark:text-slate-200">System Unified Memory (Apple M1 Pro)</span>
              <span className="font-mono font-semibold">
                {usedGb.toFixed(1)} / {totalGb.toFixed(0)} GB ({Math.round(usedPct)}%)
              </span>
            </div>
            <div className="mt-2 h-2.5 w-full overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800">
              <div
                className={`h-full rounded-full transition-all ${
                  usedPct > 85 ? 'bg-rose-500' : usedPct > 65 ? 'bg-amber-500' : 'bg-indigo-500'
                }`}
                style={{ width: `${usedPct}%` }}
              />
            </div>
            <div className="mt-1.5 text-[11px] text-slate-500 dark:text-slate-400">
              Available: {(systemMemory?.available_gb ?? totalGb - usedGb).toFixed(1)} GB
            </div>
          </div>

          <div className="rounded-xl border bg-slate-50 p-3.5 dark:bg-slate-900/60">
            <div className="flex items-center justify-between text-xs">
              <span className="font-medium text-slate-700 dark:text-slate-200">Local Models Budget Guard</span>
              <span className="font-mono font-semibold">
                {localActiveGb.toFixed(1)} / {budgetGb.toFixed(0)} GB budget
              </span>
            </div>
            <div className="mt-2 h-2.5 w-full overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800">
              <div
                className={`h-full rounded-full transition-all ${
                  budgetPct > 90 ? 'bg-rose-500' : budgetPct > 70 ? 'bg-amber-500' : 'bg-emerald-500'
                }`}
                style={{ width: `${budgetPct}%` }}
              />
            </div>
            <div className="mt-1.5 text-[11px] text-slate-500 dark:text-slate-400">
              Heavy models (`Qwen3.5-9B`, `mflux`) auto-evict via LRU when exceeding budget
            </div>
          </div>
        </div>

        {/* Live Test Stream Panel */}
        {(testRunning || testItems.length > 0 || testRunId) && (
          <div className="rounded-xl border border-indigo-500/30 bg-indigo-500/5 p-3.5 space-y-2.5">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2 text-xs font-semibold text-indigo-700 dark:text-indigo-300">
                {testRunning ? <Loader2 className="h-4 w-4 animate-spin" /> : <Activity className="h-4 w-4" />}
                Live Capability Test {testRunId ? `(${testRunId})` : ''}
              </div>
              <div className="flex items-center gap-3 text-xs">
                <span className="font-mono text-slate-500">
                  {testItems.length}
                  {testTotal ? ` / ${testTotal}` : ''} checks
                </span>
                {!testRunning && (
                  <button
                    onClick={() => {
                      setTestRunId(null);
                      setTestItems([]);
                      setTestSummary(null);
                    }}
                    className="text-slate-400 hover:text-slate-700 dark:hover:text-slate-200"
                  >
                    <X className="h-4 w-4" />
                  </button>
                )}
              </div>
            </div>
            {testItems.length > 0 && (
              <div className="grid grid-cols-1 gap-2 md:grid-cols-2 lg:grid-cols-3 max-h-64 overflow-y-auto">
                {testItems.map((item) => (
                  <div
                    key={`${item.category}:${item.id}`}
                    className="rounded-lg border bg-white p-2.5 text-xs dark:bg-[#0e121b]"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono font-semibold truncate">
                        [{item.category}] {item.id}
                      </span>
                      {item.ok ? (
                        <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-500" />
                      ) : (
                        <AlertCircle className="h-4 w-4 shrink-0 text-rose-500" />
                      )}
                    </div>
                    <div className="mt-1 flex items-center justify-between text-[11px] text-slate-500">
                      <span>{item.status || (item.ok ? 'passed' : 'failed')}</span>
                      {item.latency_ms !== undefined && item.latency_ms !== null && (
                        <span className="font-mono">{item.latency_ms.toFixed(0)} ms</span>
                      )}
                    </div>
                    {item.error && <div className="mt-1 text-[11px] text-rose-500 line-clamp-2">{item.error}</div>}
                    {item.preview !== undefined && item.preview !== null && (
                      <div className="mt-1 truncate font-mono text-[10px] text-slate-400">
                        {typeof item.preview === 'string' ? item.preview : JSON.stringify(item.preview)}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
            {testSummary && (
              <div className="flex flex-wrap items-center gap-1.5 text-[11px] font-mono tabular-nums">
                {Object.entries(testSummary).map(([k, v]) => (
                  <span
                    key={k}
                    className="ml-subtle inline-flex items-center gap-1 rounded-lg border px-2 py-0.5"
                  >
                    <span className="opacity-65">{k}:</span>
                    <span className="font-semibold">
                      {typeof v === 'object' && v !== null ? JSON.stringify(v) : String(v)}
                    </span>
                  </span>
                ))}
              </div>
            )}
          </div>
        )}
      </div>

      {/* Section Filter Tabs */}
      <div className="flex flex-wrap gap-2">
        {[
          { id: 'all' as HubSection, label: 'All Capabilities' },
          { id: 'services' as HubSection, label: `Offline Services (${services.length})` },
          { id: 'clis' as HubSection, label: `External CLIs (${clis.length})` },
          { id: 'skills' as HubSection, label: `Local Skills (${skills.length})` },
          { id: 'studios' as HubSection, label: `Web Studios (${studios.length})` },
        ].map((tab) => (
          <button
            key={tab.id}
            onClick={() => setSection(tab.id)}
            className={`rounded-xl px-3.5 py-1.5 text-xs font-medium transition-colors ${
              section === tab.id
                ? 'bg-indigo-600 text-white'
                : 'border bg-white text-slate-600 hover:bg-slate-100 dark:bg-[#10141e] dark:text-slate-300 dark:hover:bg-slate-800'
            }`}
          >
            {tab.label}
          </button>
        ))}
      </div>

      {/* 1. Offline Inference Services */}
      {(section === 'all' || section === 'services') && (
        <section className="space-y-3">
          <div className="flex items-center gap-2">
            <Cpu className="h-4 w-4 text-indigo-500" />
            <h2 className="text-sm font-semibold">1. Offline Inference Services (Isolated Venvs)</h2>
          </div>
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
            {services.map((svc) => {
              const isReady = svc.status === 'ready';
              const isStarting = svc.status === 'starting';
              return (
                <div key={svc.id} className="flex flex-col justify-between rounded-2xl border bg-white p-4 dark:bg-[#10141e]">
                  <div>
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <div className="flex items-center gap-2">
                          <span
                            className={`h-2.5 w-2.5 rounded-full ${
                              isReady
                                ? 'bg-emerald-500'
                                : isStarting
                                  ? 'bg-amber-500 animate-pulse'
                                  : svc.status === 'error'
                                    ? 'bg-rose-500'
                                    : 'bg-slate-400'
                            }`}
                          />
                          <h3 className="text-sm font-semibold">{svc.name}</h3>
                        </div>
                        <div className="mt-1 flex flex-wrap gap-1.5 text-[10px]">
                          <span className="rounded bg-indigo-500/10 px-1.5 py-0.5 font-medium text-indigo-600 dark:text-indigo-300">
                            {svc.category}
                          </span>
                          <span
                            className={`rounded px-1.5 py-0.5 font-medium uppercase ${
                              svc.tier === 'heavy'
                                ? 'bg-rose-500/10 text-rose-600 dark:text-rose-300'
                                : svc.tier === 'medium'
                                  ? 'bg-amber-500/10 text-amber-600 dark:text-amber-300'
                                  : 'bg-emerald-500/10 text-emerald-600 dark:text-emerald-300'
                            }`}
                          >
                            {svc.tier}
                          </span>
                          <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono dark:bg-slate-800">
                            :{svc.port}
                          </span>
                        </div>
                      </div>
                      <span className="font-mono text-xs font-semibold text-slate-600 dark:text-slate-300">
                        ~{svc.est_memory_gb} GB
                      </span>
                    </div>

                    <div className="mt-3 space-y-1 text-xs text-slate-500 dark:text-slate-400">
                      <div className="truncate font-mono text-[11px]" title={svc.model_name}>
                        Model: {svc.model_name}
                      </div>
                      <div className="flex items-center justify-between text-[11px]">
                        <span>Venv: {svc.venv}</span>
                        <span>Idle unload: {svc.idle_unload_minutes}m</span>
                      </div>
                      {svc.description && <p className="pt-1 text-[11px] leading-relaxed">{svc.description}</p>}
                    </div>
                  </div>

                  <div className="mt-4 flex flex-wrap items-center gap-1.5 border-t pt-3">
                    {isReady || isStarting ? (
                      <button
                        disabled={busyAction === `svc:${svc.id}:stop`}
                        onClick={() => void handleServiceAction(svc, 'stop')}
                        className="flex items-center gap-1 rounded-lg bg-rose-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-rose-500 disabled:opacity-50"
                      >
                        <Square className="h-3 w-3 fill-current" />
                        Stop
                      </button>
                    ) : (
                      <button
                        disabled={busyAction === `svc:${svc.id}:start`}
                        onClick={() => void handleServiceAction(svc, 'start')}
                        className="flex items-center gap-1 rounded-lg bg-emerald-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-emerald-500 disabled:opacity-50"
                      >
                        <Play className="h-3 w-3 fill-current" />
                        Start
                      </button>
                    )}

                    <button
                      disabled={busyAction === `svc:${svc.id}:${svc.loaded ? 'unload' : 'preload'}`}
                      onClick={() => void handleServiceAction(svc, svc.loaded ? 'unload' : 'preload')}
                      className="flex items-center gap-1 rounded-lg border px-2 py-1 text-[11px] hover:bg-slate-100 dark:hover:bg-slate-800 disabled:opacity-50"
                    >
                      <Upload className="h-3 w-3" />
                      {svc.loaded ? 'Unload' : 'Preload'}
                    </button>

                    <button
                      onClick={() => void handleOpenServiceLogs(svc)}
                      className="flex items-center gap-1 rounded-lg border px-2 py-1 text-[11px] hover:bg-slate-100 dark:hover:bg-slate-800"
                    >
                      <FileText className="h-3 w-3" />
                      Logs
                    </button>

                    <button
                      onClick={() => setDirectTestService(svc)}
                      className="ml-auto flex items-center gap-1 rounded-lg bg-indigo-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-indigo-500"
                      title="Run offline model directly with custom instruction (no cloud LLM required)"
                    >
                      <Sparkles className="h-3 w-3" />
                      Offline Test
                    </button>

                    <button
                      disabled={testRunning}
                      onClick={() => void startCapabilityTest('single', 'service', svc.id)}
                      className="flex items-center gap-1 rounded-lg border border-indigo-500/40 bg-indigo-500/10 px-2 py-1 text-[11px] font-medium text-indigo-600 hover:bg-indigo-500/20 dark:text-indigo-300 disabled:opacity-50"
                    >
                      <FlaskConical className="h-3 w-3" />
                      Smoke
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      )}

      {/* 2. External CLIs */}
      {(section === 'all' || section === 'clis') && (
        <section className="space-y-3">
          <div className="flex items-center gap-2">
            <Terminal className="h-4 w-4 text-emerald-500" />
            <h2 className="text-sm font-semibold">2. External Local CLIs</h2>
          </div>
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
            {clis.map((cli) => (
              <div key={cli.name} className="flex flex-col justify-between rounded-2xl border bg-white p-4 dark:bg-[#10141e]">
                <div>
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <div className="flex flex-wrap items-center gap-2">
                        <span
                          className={`h-2.5 w-2.5 rounded-full ${cli.available ? 'bg-emerald-500' : 'bg-rose-500'}`}
                        />
                        <h3 className="font-mono text-sm font-bold">{cli.name}</h3>
                        {cli.aliases.map((a) => (
                          <span
                            key={a}
                            className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] text-slate-500 dark:bg-slate-800 dark:text-slate-400"
                          >
                            {a}
                          </span>
                        ))}
                      </div>
                      <div className="mt-1 truncate font-mono text-[11px] text-slate-400">
                        {cli.resolved_path || cli.binary} {cli.version ? `• ${cli.version}` : ''}
                      </div>
                    </div>
                    <span className="rounded-md bg-slate-100 px-2 py-0.5 text-[10px] font-medium dark:bg-slate-800">
                      {cli.category}
                    </span>
                  </div>

                  <p className="mt-2.5 text-xs leading-relaxed text-slate-600 dark:text-slate-300">
                    {cli.description}
                  </p>

                  {cli.capabilities_tags.length > 0 && (
                    <div className="mt-2.5 flex flex-wrap gap-1">
                      {cli.capabilities_tags.map((tag) => (
                        <span
                          key={tag}
                          className="rounded-full border px-2 py-0.5 text-[10px] text-slate-500 dark:text-slate-400"
                        >
                          {tag}
                        </span>
                      ))}
                    </div>
                  )}

                  {(cli.requires_approval_in_accept_edits || cli.cost_warning) && (
                    <div className="mt-2.5 rounded-lg bg-amber-500/10 px-2.5 py-1.5 text-[11px] text-amber-700 dark:text-amber-300">
                      {cli.requires_approval_in_accept_edits && 'Requires approval in accept-edits mode. '}
                      {cli.cost_warning}
                    </div>
                  )}

                  {cli.examples.length > 0 && (
                    <div className="mt-3 space-y-1">
                      <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">Examples</div>
                      {cli.examples.slice(0, 2).map((ex, i) => (
                        <button
                          key={i}
                          onClick={() => injectToChat(ex)}
                          className="block w-full truncate rounded-lg border bg-slate-50 px-2.5 py-1 text-left font-mono text-[11px] text-slate-600 hover:border-indigo-500/50 hover:text-indigo-600 dark:bg-slate-900/60 dark:text-slate-300"
                          title={`Insert into chat: ${ex}`}
                        >
                          {ex}
                        </button>
                      ))}
                    </div>
                  )}
                </div>

                <div className="mt-4 flex flex-wrap items-center gap-1.5 border-t pt-3">
                  <button
                    disabled={!cli.available}
                    onClick={() => {
                      setDispatchCLI(cli);
                      setDispatchCwd(cwd);
                      setDispatchPrompt('');
                    }}
                    className="flex items-center gap-1 rounded-lg bg-indigo-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-indigo-500 disabled:opacity-40"
                  >
                    <Send className="h-3 w-3" />
                    Quick Dispatch
                  </button>
                  <button
                    onClick={() => injectToChat(`@${cli.name} `)}
                    className="rounded-lg border px-2.5 py-1 text-[11px] hover:bg-slate-100 dark:hover:bg-slate-800"
                  >
                    @{cli.name} in Chat
                  </button>
                  <button
                    onClick={() => setPage('tasks')}
                    className="rounded-lg border px-2.5 py-1 text-[11px] hover:bg-slate-100 dark:hover:bg-slate-800"
                  >
                    Tasks
                  </button>
                  <button
                    disabled={testRunning}
                    onClick={() => void startCapabilityTest('single', 'cli', cli.name)}
                    className="ml-auto flex items-center gap-1 rounded-lg border border-indigo-500/40 bg-indigo-500/10 px-2.5 py-1 text-[11px] font-medium text-indigo-600 hover:bg-indigo-500/20 dark:text-indigo-300"
                  >
                    <FlaskConical className="h-3 w-3" />
                    Doctor / Test
                  </button>
                </div>
              </div>
            ))}
          </div>
        </section>
      )}

      {/* 3. Local Skills */}
      {(section === 'all' || section === 'skills') && (
        <section className="space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <Sparkles className="h-4 w-4 text-violet-500" />
              <h2 className="text-sm font-semibold">3. Local Skills ({filteredSkills.length})</h2>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <div className="relative">
                <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-400" />
                <input
                  value={skillQuery}
                  onChange={(e) => setSkillQuery(e.target.value)}
                  placeholder="Search skills..."
                  className="rounded-xl border bg-white pl-8 pr-3 py-1.5 text-xs outline-none focus:border-indigo-500 dark:bg-[#10141e]"
                />
              </div>
              <select
                value={skillCategory}
                onChange={(e) => setSkillCategory(e.target.value)}
                className="rounded-xl border bg-white px-2.5 py-1.5 text-xs outline-none dark:bg-[#10141e]"
              >
                {skillCategories.map((c) => (
                  <option key={c} value={c}>
                    {c === 'all' ? 'All Categories' : c}
                  </option>
                ))}
              </select>
              <select
                value={skillFilterMode}
                onChange={(e) => setSkillFilterMode(e.target.value as typeof skillFilterMode)}
                className="rounded-xl border bg-white px-2.5 py-1.5 text-xs outline-none dark:bg-[#10141e]"
              >
                <option value="all">All Skills</option>
                <option value="active">Active in Session (Workspace + Global)</option>
                <option value="workspace">In Workspace (.agents/skills)</option>
                <option value="library">Library Only (Mount to Activate)</option>
                <option value="ready">Ready Only</option>
                <option value="offline">Offline Only (No API Key)</option>
              </select>
            </div>
          </div>

          <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
            {filteredSkills.map((sk) => (
              <div key={`${sk.source}:${sk.name}`} className="flex flex-col justify-between rounded-2xl border bg-white p-4 dark:bg-[#10141e]">
                <div>
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <div className="flex items-center gap-2">
                        <span
                          className={`h-2 w-2 rounded-full ${sk.ready ? 'bg-emerald-500' : 'bg-amber-500'}`}
                        />
                        <h3 className="font-mono text-sm font-semibold">{sk.name}</h3>
                      </div>
                      <div className="mt-1 flex flex-wrap gap-1.5 text-[10px]">
                        <span className="rounded bg-violet-500/10 px-1.5 py-0.5 font-medium text-violet-600 dark:text-violet-300">
                          {sk.category || 'general'}
                        </span>
                        <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono dark:bg-slate-800">
                          {sk.source_dir || sk.source}
                        </span>
                        {sk.in_workspace ? (
                          <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 font-mono font-semibold text-emerald-600 dark:text-emerald-300">
                            {sk.mounted_in_workspace ? `Mounted (${sk.mount_type})` : 'In Workspace'}
                          </span>
                        ) : sk.active_in_session ? (
                          <span className="rounded bg-sky-500/15 px-1.5 py-0.5 font-mono font-semibold text-sky-600 dark:text-sky-300">
                            User Global
                          </span>
                        ) : (
                          <span className="rounded bg-slate-500/15 px-1.5 py-0.5 font-mono text-slate-500 dark:text-slate-400">
                            Library (Not Loaded)
                          </span>
                        )}
                        {sk.required_venv && (
                          <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono dark:bg-slate-800">
                            {sk.required_venv}
                          </span>
                        )}
                      </div>
                    </div>
                    <span
                      className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${
                        sk.ready
                          ? 'bg-emerald-500/10 text-emerald-600 dark:text-emerald-300'
                          : 'bg-amber-500/10 text-amber-600 dark:text-amber-300'
                      }`}
                    >
                      {sk.ready ? 'Ready' : 'Missing Deps'}
                    </span>
                  </div>

                  <p className="mt-2.5 text-xs leading-relaxed text-slate-600 dark:text-slate-300 line-clamp-3">
                    {sk.description}
                  </p>

                  {sk.when_to_trigger && (
                    <div className="mt-2 rounded-lg bg-slate-50 p-2 text-[11px] text-slate-500 dark:bg-slate-900/60 dark:text-slate-400">
                      <span className="font-semibold">When to use:</span> {sk.when_to_trigger}
                    </div>
                  )}

                  {sk.missing_deps.length > 0 && (
                    <div className="mt-2 text-[11px] text-amber-600 dark:text-amber-400">
                      Missing: {sk.missing_deps.join(', ')}
                    </div>
                  )}
                </div>

                <div className="mt-4 flex flex-wrap items-center gap-1.5 border-t pt-3">
                  <button
                    onClick={() => injectToChat(`@skill:${sk.name} `)}
                    className="rounded-lg bg-indigo-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-indigo-500"
                  >
                    Use in Chat
                  </button>
                  {!sk.in_workspace ? (
                    <button
                      disabled={busyAction === `mount_${sk.name}`}
                      onClick={() => void handleMountSkill(sk.name, 'symlink')}
                      title={`Mount into ${cwd}/.agents/skills/${sk.name} (Codex standard symlink)`}
                      className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-2.5 py-1 text-[11px] font-medium text-emerald-600 hover:bg-emerald-500/20 dark:text-emerald-300 disabled:opacity-45"
                    >
                      {busyAction === `mount_${sk.name}` ? 'Mounting...' : 'Mount to Project'}
                    </button>
                  ) : sk.mounted_in_workspace ? (
                    <button
                      disabled={busyAction === `unmount_${sk.name}`}
                      onClick={() => void handleUnmountSkill(sk.name)}
                      title={`Remove mount from ${cwd}/.agents/skills/${sk.name}`}
                      className="rounded-lg border border-rose-500/35 bg-rose-500/10 px-2.5 py-1 text-[11px] font-medium text-rose-500 hover:bg-rose-500/20 disabled:opacity-45"
                    >
                      Unmount
                    </button>
                  ) : null}
                  {sk.examples.length > 0 && (
                    <button
                      onClick={() => injectToChat(`@skill:${sk.name} ${sk.examples[0]}`)}
                      className="rounded-lg border px-2 py-1 text-[11px] hover:bg-slate-100 dark:hover:bg-slate-800"
                    >
                      Try Example
                    </button>
                  )}
                  <button
                    onClick={() => setDrawerSkill(sk)}
                    className="flex items-center gap-1 rounded-lg border px-2 py-1 text-[11px] hover:bg-slate-100 dark:hover:bg-slate-800"
                  >
                    <Eye className="h-3 w-3" />
                    SKILL.md
                  </button>
                  <button
                    disabled={testRunning}
                    onClick={() => void startCapabilityTest('single', 'skill', sk.name)}
                    className="ml-auto flex items-center gap-1 rounded-lg border border-indigo-500/40 bg-indigo-500/10 px-2 py-1 text-[11px] text-indigo-600 dark:text-indigo-300"
                  >
                    <FlaskConical className="h-3 w-3" />
                    Test
                  </button>
                </div>
              </div>
            ))}
          </div>
        </section>
      )}

      {/* 4. Web Studios */}
      {(section === 'all' || section === 'studios') && (
        <section className="space-y-4">
          <div className="flex items-center gap-2">
            <Globe className="h-4 w-4 text-sky-500" />
            <h2 className="text-sm font-semibold">4. Web Studios Launcher ({studios.length})</h2>
          </div>
          {studioGroups.map(([group, list]) => (
            <div key={group} className="space-y-2.5">
              <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">{group}</h3>
              <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-4">
                {list.map((st) => {
                  const running = st.status === 'running';
                  return (
                    <div key={st.id} className="flex flex-col justify-between rounded-2xl border bg-white p-3.5 dark:bg-[#10141e]">
                      <div>
                        <div className="flex items-center justify-between gap-2">
                          <div className="flex items-center gap-2 min-w-0">
                            <span
                              className={`h-2 w-2 rounded-full shrink-0 ${
                                running ? 'bg-emerald-500' : st.status === 'error' ? 'bg-rose-500' : 'bg-slate-400'
                              }`}
                            />
                            <span className="truncate text-xs font-semibold">{st.name}</span>
                          </div>
                          <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] dark:bg-slate-800">
                            :{st.port}
                          </span>
                        </div>
                        <p className="mt-2 text-[11px] leading-relaxed text-slate-500 dark:text-slate-400 line-clamp-2">
                          {st.description}
                        </p>
                      </div>
                      <div className="mt-3 flex items-center gap-1.5 border-t pt-2.5">
                        <button
                          disabled={busyAction === `studio:${st.id}:${running ? 'stop' : 'start'}`}
                          onClick={() => void handleStudioAction(st, running ? 'stop' : 'start')}
                          className={`flex items-center gap-1 rounded-lg px-2.5 py-1 text-[11px] font-medium text-white ${
                            running ? 'bg-rose-600 hover:bg-rose-500' : 'bg-emerald-600 hover:bg-emerald-500'
                          }`}
                        >
                          <Power className="h-3 w-3" />
                          {running ? 'Stop' : 'Start'}
                        </button>
                        <a
                          href={st.url}
                          target="_blank"
                          rel="noreferrer"
                          className="flex items-center gap-1 rounded-lg border px-2 py-1 text-[11px] hover:bg-slate-100 dark:hover:bg-slate-800"
                        >
                          <ExternalLink className="h-3 w-3" />
                          Open
                        </a>
                        <button
                          onClick={() => setEmbedStudio(st)}
                          className="ml-auto rounded-lg border px-2 py-1 text-[11px] hover:bg-slate-100 dark:hover:bg-slate-800"
                        >
                          Embed
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          ))}
        </section>
      )}

      {/* Direct Offline Instruction Test Modal (no LLM required) */}
      {directTestService && (
        <DirectOfflineTestModal
          service={directTestService}
          onClose={() => setDirectTestService(null)}
          onCompleted={() => void refreshServicesAndMemory()}
        />
      )}

      {/* Service Logs Modal */}
      {logService && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 backdrop-blur-sm">
          <div className="flex max-h-[80vh] w-full max-w-3xl flex-col rounded-2xl border bg-white shadow-2xl dark:bg-[#10141e]">
            <div className="flex items-center justify-between border-b px-4 py-3">
              <div className="text-sm font-semibold">
                {logService.svc.name} — Service Logs
              </div>
              <button onClick={() => setLogService(null)} className="rounded p-1 text-slate-400 hover:text-slate-700">
                <X className="h-4 w-4" />
              </button>
            </div>
            <pre className="flex-1 overflow-auto bg-slate-950 p-4 font-mono text-xs text-slate-200 whitespace-pre-wrap">
              {logService.logs}
            </pre>
          </div>
        </div>
      )}

      {/* Quick Dispatch Modal */}
      {dispatchCLI && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 backdrop-blur-sm">
          <form
            onSubmit={(e) => void handleQuickDispatchSubmit(e)}
            className="w-full max-w-lg rounded-2xl border bg-white p-5 shadow-2xl dark:bg-[#10141e] space-y-4"
          >
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold">Quick Dispatch — {dispatchCLI.name}</h3>
              <button type="button" onClick={() => setDispatchCLI(null)} className="text-slate-400 hover:text-slate-600">
                <X className="h-4 w-4" />
              </button>
            </div>
            <div>
              <label className="block text-xs font-medium text-slate-500 mb-1">Prompt / Arguments</label>
              <textarea
                required
                rows={4}
                value={dispatchPrompt}
                onChange={(e) => setDispatchPrompt(e.target.value)}
                placeholder={dispatchCLI.examples[0] || `Enter task for ${dispatchCLI.name}...`}
                className="w-full rounded-xl border bg-slate-50 p-2.5 text-xs outline-none focus:border-indigo-500 dark:bg-slate-900"
              />
            </div>
            <div>
              <label className="block text-xs font-medium text-slate-500 mb-1">Working Directory</label>
              <input
                value={dispatchCwd}
                onChange={(e) => setDispatchCwd(e.target.value)}
                className="w-full rounded-xl border bg-slate-50 px-3 py-1.5 font-mono text-xs outline-none focus:border-indigo-500 dark:bg-slate-900"
              />
            </div>
            <label className="flex items-center gap-2 text-xs">
              <input type="checkbox" checked={dispatchBg} onChange={(e) => setDispatchBg(e.target.checked)} />
              Run in background task queue
            </label>
            <div className="flex justify-end gap-2 pt-2">
              <button
                type="button"
                onClick={() => setDispatchCLI(null)}
                className="rounded-xl border px-3.5 py-1.5 text-xs"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={busyAction === `dispatch:${dispatchCLI.name}`}
                className="rounded-xl bg-indigo-600 px-4 py-1.5 text-xs font-medium text-white hover:bg-indigo-500"
              >
                Dispatch Task
              </button>
            </div>
          </form>
        </div>
      )}

      {/* SKILL.md Drawer */}
      {drawerSkill && (
        <div className="fixed inset-0 z-50 flex justify-end bg-black/50 backdrop-blur-sm">
          <div className="flex h-full w-full max-w-2xl flex-col border-l bg-white shadow-2xl dark:bg-[#0e121b]">
            <div className="flex items-center justify-between border-b px-5 py-3.5">
              <div>
                <div className="font-mono text-sm font-bold">{drawerSkill.name}</div>
                <div className="truncate font-mono text-[11px] text-slate-400">{drawerSkill.path}</div>
              </div>
              <button onClick={() => setDrawerSkill(null)} className="rounded p-1.5 hover:bg-slate-100 dark:hover:bg-slate-800">
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="flex-1 overflow-y-auto p-5 prose prose-sm dark:prose-invert max-w-none">
              <ReactMarkdown remarkPlugins={[remarkGfm]}>
                {drawerSkill.content_md || `# ${drawerSkill.name}\n\n${drawerSkill.description}`}
              </ReactMarkdown>
            </div>
          </div>
        </div>
      )}

      {/* Embedded Web Studio Iframe Modal */}
      {embedStudio && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm">
          <div className="flex h-[88vh] w-full max-w-6xl flex-col overflow-hidden rounded-2xl border bg-white shadow-2xl dark:bg-[#10141e]">
            <div className="flex items-center justify-between border-b px-4 py-2.5">
              <div className="flex items-center gap-2 text-sm font-semibold">
                <Globe className="h-4 w-4 text-sky-500" />
                {embedStudio.name}
                <span className="font-mono text-xs text-slate-400">{embedStudio.url}</span>
              </div>
              <div className="flex items-center gap-2">
                <a
                  href={embedStudio.url}
                  target="_blank"
                  rel="noreferrer"
                  className="flex items-center gap-1 rounded-lg border px-2.5 py-1 text-xs"
                >
                  <ExternalLink className="h-3.5 w-3.5" /> Open Tab
                </a>
                <button onClick={() => setEmbedStudio(null)} className="rounded p-1 text-slate-400 hover:text-slate-600">
                  <X className="h-4 w-4" />
                </button>
              </div>
            </div>
            <iframe src={embedStudio.url} title={embedStudio.name} className="flex-1 w-full bg-white" />
          </div>
        </div>
      )}
    </div>
  );
};
