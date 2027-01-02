import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  BrainCircuit,
  Check,
  ChevronDown,
  Cpu,
  FolderOpen,
  Gauge,
  Loader2,
  Lock,
  Minimize2,
  PanelRightClose,
  PanelRightOpen,
  Play,
  Settings,
  Shield,
  Sparkles,
  Square,
  Wifi,
  WifiOff,
} from 'lucide-react';
import { api } from '../lib/api';
import { useApp } from '../lib/store';
import type { EngineKind, PermissionMode, ServiceDTO } from '../lib/types';
import { ChatStream } from '../components/ChatStream';
import { Composer } from '../components/Composer';
import { InspectorPanel } from '../components/InspectorPanel';

interface LocalQwenOption {
  serviceId: 'qwen35-4b' | 'qwen35-9b';
  value: string;
  label: string;
  memHint: string;
}

const LOCAL_QWEN_OPTIONS: LocalQwenOption[] = [
  {
    serviceId: 'qwen35-4b',
    value: 'local_qwen/qwen35-4b',
    label: 'Qwen3.5-4B',
    memHint: '~3.8 GB',
  },
  {
    serviceId: 'qwen35-9b',
    value: 'local_qwen/qwen35-9b',
    label: 'Qwen3.5-9B',
    memHint: '~7.5 GB',
  },
];

export const ChatPage: React.FC = () => {
  const {
    activeSession,
    activeSessionId,
    draftEngine,
    draftMode,
    draftModelOverride,
    providers,
    services,
    skills,
    routing,
    contextStats,
    wsConnected,
    cwd,
    inspectorOpen,
    setInspectorOpen,
    setInspectorTab,
    setWorkspacePickerOpen,
    setMountSkillModalOpen,
    updateActiveSession,
    compactActiveSession,
    refreshServicesAndMemory,
    pushToast,
    setPage,
  } = useApp();

  const [learning, setLearning] = useState(false);
  const [compacting, setCompacting] = useState(false);
  const [modelMenuOpen, setModelMenuOpen] = useState(false);
  const [launchingServiceId, setLaunchingServiceId] = useState<string | null>(null);
  const modelMenuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!modelMenuOpen) return;
    const handleOutside = (e: MouseEvent) => {
      if (modelMenuRef.current && !modelMenuRef.current.contains(e.target as Node)) {
        setModelMenuOpen(false);
      }
    };
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setModelMenuOpen(false);
    };
    document.addEventListener('mousedown', handleOutside);
    document.addEventListener('keydown', handleKey);
    return () => {
      document.removeEventListener('mousedown', handleOutside);
      document.removeEventListener('keydown', handleKey);
    };
  }, [modelMenuOpen]);

  // Only show local .env models (fallback to research_brain if no local .env models configured)
  const envModelOptions = useMemo(() => {
    const localEnvProvs = providers.filter(
      (p) => p.enabled && p.source === 'local_env' && p.has_key && p.default_model,
    );
    const sourceList =
      localEnvProvs.length > 0
        ? localEnvProvs
        : providers.filter((p) => p.enabled && p.id === 'research_brain' && p.default_model);

    const opts: Array<{ value: string; label: string; modelId: string }> = [];
    const seen = new Set<string>();
    for (const p of sourceList) {
      const m = p.default_model || p.models[0];
      if (!m) continue;
      const val = `${p.id}/${m}`;
      if (!seen.has(val)) {
        seen.add(val);
        opts.push({ value: val, label: p.display_name, modelId: m });
      }
    }
    return opts;
  }, [providers]);

  const serviceById = useMemo(() => {
    const map = new Map<string, ServiceDTO>();
    for (const svc of services) map.set(svc.id, svc);
    return map;
  }, [services]);

  const currentEngine: EngineKind = activeSession?.engine || draftEngine;
  const currentMode: PermissionMode = activeSession?.mode || draftMode;
  const currentModel = activeSession ? (activeSession.model_override || '') : (draftModelOverride || '');
  const defaultBrain = routing?.brain?.primary || envModelOptions[0]?.value || '';
  const effectiveModel = currentModel || defaultBrain;
  const tokens = activeSession?.token_usage || { prompt_tokens: 0, completion_tokens: 0, total_tokens: 0 };
  const ctxTokens = contextStats?.context_tokens ?? tokens.total_tokens;
  const ctxLimit = contextStats?.context_limit ?? 128000;
  const ctxPct = contextStats?.usage_pct ?? Math.min(100, Math.round((ctxTokens / Math.max(1, ctxLimit)) * 1000) / 10);
  const ctxStatus = contextStats?.status ?? (ctxPct >= 80 ? 'critical' : ctxPct >= 65 ? 'warning' : 'ok');
  const formatK = (n: number) => {
    if (n >= 1_000_000) {
      const m = n / 1_000_000;
      return `${Number.isInteger(m) ? m.toFixed(0) : m.toFixed(1)}M`;
    }
    if (n >= 1000) {
      return `${(n / 1000).toFixed(n >= 10000 ? 0 : 1)}k`;
    }
    return `${n}`;
  };

  const activeModelDisplay = useMemo(() => {
    const envMatch = envModelOptions.find((o) => o.value === effectiveModel);
    if (envMatch) return envMatch.label;
    const localMatch = LOCAL_QWEN_OPTIONS.find((o) => o.value === effectiveModel);
    if (localMatch) {
      const svc = serviceById.get(localMatch.serviceId);
      const online = svc?.status === 'ready';
      return `${localMatch.label}${online ? '' : ' (Offline)'}`;
    }
    if (effectiveModel) {
      const parts = effectiveModel.split('/');
      return parts[parts.length - 1] || effectiveModel;
    }
    return 'Select Model';
  }, [effectiveModel, envModelOptions, serviceById]);

  const handleSelectEnvModel = async (value: string) => {
    const nextOverride = value === defaultBrain ? null : value;
    await updateActiveSession({ model_override: nextOverride });
    setModelMenuOpen(false);
  };

  const handleSelectLocalQwen = async (opt: LocalQwenOption) => {
    const svc = serviceById.get(opt.serviceId);
    if (svc?.status !== 'ready') {
      pushToast('info', `${opt.label} is offline. Click "Start" on the right to launch it first.`);
      return;
    }
    await updateActiveSession({ model_override: opt.value });
    setModelMenuOpen(false);
  };

  const handleLaunchLocalQwen = async (e: React.MouseEvent, opt: LocalQwenOption) => {
    e.stopPropagation();
    setLaunchingServiceId(opt.serviceId);
    try {
      pushToast('info', `Starting local ${opt.label} (:8103)...`);
      await api.serviceAction(opt.serviceId, 'start');
      await refreshServicesAndMemory();
      await updateActiveSession({ model_override: opt.value });
      pushToast('success', `${opt.label} is online and selected as active model`);
      setModelMenuOpen(false);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : `Failed to start ${opt.label}`);
    } finally {
      setLaunchingServiceId(null);
    }
  };

  const handleStopLocalQwen = async (e: React.MouseEvent, opt: LocalQwenOption) => {
    e.stopPropagation();
    setLaunchingServiceId(opt.serviceId);
    try {
      await api.serviceAction(opt.serviceId, 'stop');
      await refreshServicesAndMemory();
      if (effectiveModel === opt.value) {
        await updateActiveSession({ model_override: null });
      }
      pushToast('success', `Stopped ${opt.label} and freed unified memory`);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : `Failed to stop ${opt.label}`);
    } finally {
      setLaunchingServiceId(null);
    }
  };

  const handleLearn = async () => {
    if (!activeSessionId) {
      pushToast('info', 'Select or start a session first');
      return;
    }
    setLearning(true);
    try {
      const res = await api.triggerReflect(activeSessionId);
      const count = res.proposals?.length ?? 0;
      pushToast('success', `L1 reflection generated ${count} proposal(s)`);
      if (count > 0) setPage('evolution');
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Reflection failed');
    } finally {
      setLearning(false);
    }
  };

  const handleCompact = async () => {
    if (!activeSessionId) return;
    setCompacting(true);
    try {
      await compactActiveSession();
    } finally {
      setCompacting(false);
    }
  };

  const activeSkillsCount = useMemo(
    () => skills.filter((s) => s.active_in_session).length,
    [skills],
  );
  const workspaceSkillsCount = useMemo(
    () => skills.filter((s) => s.in_workspace).length,
    [skills],
  );

  return (
    <div className="flex h-full flex-1 flex-col overflow-hidden">
      {/* Top Bar */}
      <header className="ml-header flex min-h-[3rem] flex-wrap items-center justify-between gap-2 border-b px-4 py-1.5">
        <div className="flex items-center gap-2 min-w-0">
          <h1 className="truncate text-sm font-semibold tracking-tight max-w-[160px] sm:max-w-[220px]">
            {activeSession?.title || 'New Chat'}
          </h1>
          {activeSession ? (
            <button
              type="button"
              onClick={() => {
                setInspectorTab('files');
                setInspectorOpen(true);
              }}
              title={`Locked Session Workspace: ${activeSession.cwd}\n(Workspace directory is locked once a session is created. Start a new session to work in another folder.)`}
              className="hidden sm:inline-flex items-center gap-1.5 rounded-lg border px-2 py-0.5 text-[11px] font-mono ml-subtle hover:opacity-95 transition-opacity max-w-[210px]"
            >
              <Lock className="h-2.5 w-2.5 shrink-0 opacity-60" />
              <FolderOpen className="h-3 w-3 shrink-0" style={{ color: 'var(--ml-accent-fg)' }} />
              <span className="truncate">
                {activeSession.cwd.split('/').filter(Boolean).pop() || activeSession.cwd}
              </span>
            </button>
          ) : (
            <button
              type="button"
              onClick={() => setWorkspacePickerOpen(true)}
              title={`Default Project Directory: ${cwd} (click to choose before starting session)`}
              className="hidden sm:inline-flex items-center gap-1.5 rounded-lg border px-2 py-0.5 text-[11px] font-mono ml-subtle hover:opacity-95 transition-opacity max-w-[200px]"
            >
              <FolderOpen className="h-3 w-3 shrink-0" style={{ color: 'var(--ml-accent-fg)' }} />
              <span className="truncate">
                {cwd.split('/').filter(Boolean).pop() || cwd}
              </span>
            </button>
          )}
          <button
            type="button"
            onClick={() => setMountSkillModalOpen(true)}
            title={`Active skills for this session: ${workspaceSkillsCount} project + ${Math.max(0, activeSkillsCount - workspaceSkillsCount)} user global. Click to mount skills from library into .agents/skills/`}
            className="hidden sm:inline-flex items-center gap-1 rounded-lg border px-2 py-0.5 text-[11px] font-medium ml-subtle hover:opacity-95 transition-opacity"
          >
            <Sparkles className="h-3 w-3 text-emerald-500" />
            <span>Skills</span>
            <span className="rounded px-1 py-0.2 font-mono text-[10px] ml-accent-soft">
              {activeSkillsCount}
            </span>
          </button>
          <button
            type="button"
            onClick={() => {
              setInspectorTab('files');
              setInspectorOpen(true);
            }}
            title="Preview project files in Inspector"
            className="hidden md:inline-flex items-center rounded-lg px-1.5 py-0.5 text-[10px] font-medium opacity-65 hover:opacity-100 ml-subtle transition-opacity"
          >
            Files
          </button>
          <span
            title={wsConnected ? 'WebSocket connected' : 'WebSocket disconnected'}
            className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-medium ${
              wsConnected
                ? 'bg-emerald-500/12 text-emerald-500'
                : 'ml-subtle opacity-60'
            }`}
          >
            {wsConnected ? <Wifi className="h-2.5 w-2.5" /> : <WifiOff className="h-2.5 w-2.5" />}
            {wsConnected ? 'Live' : 'Idle'}
          </span>
        </div>

        {/* Controls */}
        <div className="flex flex-wrap items-center gap-1.5">
          {/* Compact Model Selector (.env Main Models + Deployable Local Qwen3.5) */}
          <div ref={modelMenuRef} className="relative">
            <button
              type="button"
              onClick={() => {
                const next = !modelMenuOpen;
                setModelMenuOpen(next);
                if (next) void refreshServicesAndMemory();
              }}
              className="flex items-center gap-1.5 rounded-lg border bg-slate-50 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:bg-slate-900/70 dark:text-slate-200 dark:hover:bg-slate-800"
              title={effectiveModel || 'Select primary model'}
            >
              <BrainCircuit className="h-3.5 w-3.5 text-indigo-500 shrink-0" />
              <span className="max-w-[160px] truncate">{activeModelDisplay}</span>
              <ChevronDown className="h-3 w-3 text-slate-400 shrink-0" />
            </button>

            {modelMenuOpen && (
              <div className="ml-card absolute right-0 z-40 mt-1.5 w-80 overflow-hidden rounded-xl border shadow-2xl">
                {/* Section 1: Local .env Models */}
                <div className="border-b px-3 py-2">
                  <div className="mb-1.5 text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                    Primary Models (.env)
                  </div>
                  {envModelOptions.length === 0 ? (
                    <div className="px-2 py-1.5 text-xs text-slate-400">
                      No models configured in local .env
                    </div>
                  ) : (
                    <div className="space-y-0.5">
                      {envModelOptions.map((opt) => {
                        const selected = effectiveModel === opt.value;
                        return (
                          <button
                            key={opt.value}
                            type="button"
                            onClick={() => void handleSelectEnvModel(opt.value)}
                            className={`flex w-full items-center justify-between gap-2 rounded-lg px-2 py-1.5 text-left text-xs transition-colors ${
                              selected
                                ? 'ml-accent-soft'
                                : 'hover:bg-slate-100 dark:hover:bg-slate-800/80'
                            }`}
                          >
                            <div className="min-w-0">
                              <div className="flex items-center gap-1.5 font-medium">
                                <span className="h-1.5 w-1.5 rounded-full bg-emerald-500 shrink-0" />
                                <span className="truncate">{opt.label}</span>
                                {opt.value === defaultBrain && (
                                  <span className="rounded bg-slate-100 px-1 py-0.5 text-[9px] text-slate-500 dark:bg-slate-800">
                                    Default
                                  </span>
                                )}
                              </div>
                              <div className="truncate pl-3 font-mono text-[10px] text-slate-400">
                                {opt.modelId}
                              </div>
                            </div>
                            {selected && <Check className="h-3.5 w-3.5 shrink-0 text-indigo-500" />}
                          </button>
                        );
                      })}
                    </div>
                  )}
                </div>

                {/* Section 2: Deployable Local Qwen3.5 (4B & 9B) */}
                <div className="border-b px-3 py-2">
                  <div className="mb-1.5 flex items-center justify-between text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                    <span>Deployable Local Models (MLX)</span>
                    <span className="font-mono normal-case">:8103</span>
                  </div>
                  <div className="space-y-1">
                    {LOCAL_QWEN_OPTIONS.map((opt) => {
                      const svc = serviceById.get(opt.serviceId);
                      const isOnline = svc?.status === 'ready';
                      const isStarting = svc?.status === 'starting' || launchingServiceId === opt.serviceId;
                      const selected = effectiveModel === opt.value && isOnline;

                      return (
                        <div
                          key={opt.serviceId}
                          onClick={() => void handleSelectLocalQwen(opt)}
                          className={`flex items-center justify-between gap-2 rounded-lg px-2 py-1.5 text-xs transition-colors ${
                            isOnline
                              ? selected
                                ? 'cursor-pointer ml-accent-soft'
                                : 'cursor-pointer hover:bg-slate-100 dark:hover:bg-slate-800/80'
                              : 'cursor-not-allowed ml-subtle text-slate-400'
                          }`}
                        >
                          <div className="min-w-0">
                            <div className="flex items-center gap-1.5 font-medium">
                              <span
                                className={`h-2 w-2 rounded-full shrink-0 ${
                                  isOnline
                                    ? 'bg-emerald-500'
                                    : isStarting
                                      ? 'bg-amber-500 animate-pulse'
                                      : 'bg-slate-300 dark:bg-slate-600'
                                }`}
                              />
                              <span className={isOnline ? '' : 'opacity-70'}>
                                {opt.label}
                              </span>
                              <span className="font-mono text-[10px] text-slate-400">{opt.memHint}</span>
                            </div>
                            <div className="pl-3.5 text-[10px] text-slate-400">
                              {isOnline ? 'Online · Ready to select' : isStarting ? 'Starting service...' : 'Offline · Start to enable'}
                            </div>
                          </div>

                          <div className="flex items-center gap-1 shrink-0">
                            {selected && <Check className="h-3.5 w-3.5 text-indigo-500" />}
                            {isOnline ? (
                              <button
                                type="button"
                                disabled={isStarting}
                                onClick={(e) => void handleStopLocalQwen(e, opt)}
                                className="flex items-center gap-0.5 rounded-md border px-1.5 py-0.5 text-[10px] text-slate-500 hover:border-rose-400 hover:text-rose-600 dark:hover:text-rose-400"
                                title={`Stop ${opt.label} and free memory`}
                              >
                                <Square className="h-2.5 w-2.5 fill-current" />
                                Stop
                              </button>
                            ) : (
                              <button
                                type="button"
                                disabled={isStarting}
                                onClick={(e) => void handleLaunchLocalQwen(e, opt)}
                                className="flex items-center gap-1 rounded-md bg-emerald-600 px-2 py-0.5 text-[10px] font-medium text-white hover:bg-emerald-500 disabled:opacity-50"
                              >
                                {isStarting ? (
                                  <Loader2 className="h-2.5 w-2.5 animate-spin" />
                                ) : (
                                  <Play className="h-2.5 w-2.5 fill-current" />
                                )}
                                {isStarting ? 'Starting' : 'Start'}
                              </button>
                            )}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>

                {/* Footer shortcut to Settings */}
                <button
                  type="button"
                  onClick={() => {
                    setModelMenuOpen(false);
                    setPage('settings');
                  }}
                  className="flex w-full items-center justify-center gap-1.5 px-3 py-2 text-[11px] font-medium text-slate-500 hover:bg-slate-50 hover:text-indigo-600 dark:hover:bg-slate-900"
                >
                  <Settings className="h-3 w-3" />
                  Manage API Providers & Routing
                </button>
              </div>
            )}
          </div>

          {/* Engine Toggle */}
          <div className="flex items-center rounded-lg border bg-slate-50 p-0.5 text-[11px] dark:bg-slate-900/70">
            <Cpu className="mx-1.5 h-3.5 w-3.5 text-slate-400" />
            {(['deepagents', 'native'] as EngineKind[]).map((eng) => (
              <button
                key={eng}
                onClick={() => void updateActiveSession({ engine: eng })}
                className={`rounded-md px-2 py-0.5 font-medium transition-colors ${
                  currentEngine === eng
                    ? 'bg-indigo-600 text-white'
                    : 'text-slate-500 hover:text-slate-800 dark:text-slate-400 dark:hover:text-slate-200'
                }`}
              >
                {eng}
              </button>
            ))}
          </div>

          {/* Permission Mode Toggle */}
          <div className="flex items-center rounded-lg border bg-slate-50 p-0.5 text-[11px] dark:bg-slate-900/70">
            <Shield className="mx-1.5 h-3.5 w-3.5 text-amber-500" />
            {(['plan', 'accept-edits', 'auto'] as PermissionMode[]).map((m) => (
              <button
                key={m}
                onClick={() => void updateActiveSession({ mode: m })}
                className={`rounded-md px-2 py-0.5 font-medium transition-colors ${
                  currentMode === m
                    ? m === 'auto'
                      ? 'bg-amber-600 text-white'
                      : m === 'plan'
                        ? 'bg-sky-600 text-white'
                        : 'bg-emerald-600 text-white'
                    : 'text-slate-500 hover:text-slate-800 dark:text-slate-400 dark:hover:text-slate-200'
                }`}
              >
                {m}
              </button>
            ))}
          </div>

          {/* Context Window Token Meter */}
          <button
            type="button"
            onClick={() => {
              setInspectorTab('context');
              setInspectorOpen(true);
            }}
            title={
              `Active Context: ${ctxTokens.toLocaleString()} / ${ctxLimit.toLocaleString()} tok (${ctxPct}%)\n` +
              (contextStats
                ? `System & Skills: ${contextStats.breakdown.system_tokens.toLocaleString()} | Messages: ${contextStats.breakdown.messages_tokens.toLocaleString()} | Tools: ${contextStats.breakdown.tool_outputs_tokens.toLocaleString()}\nActive msgs: ${contextStats.active_message_count}/${contextStats.message_count} · Compacted: ${contextStats.compacted_times}x\n`
                : '') +
              `Cumulative API Usage — Prompt: ${tokens.prompt_tokens.toLocaleString()} | Completion: ${tokens.completion_tokens.toLocaleString()}`
            }
            className={`hidden md:flex items-center gap-1.5 rounded-lg border px-2 py-1 font-mono text-[11px] transition-colors ${
              ctxStatus === 'critical'
                ? 'border-rose-500/50 bg-rose-500/12 text-rose-400'
                : ctxStatus === 'warning'
                  ? 'border-amber-500/50 bg-amber-500/12 text-amber-400'
                  : 'ml-subtle opacity-85 hover:opacity-100'
            }`}
          >
            {ctxStatus === 'critical' || ctxStatus === 'warning' ? (
              <AlertTriangle className="h-3 w-3 shrink-0" />
            ) : (
              <Gauge className="h-3 w-3 shrink-0 opacity-70" />
            )}
            <span>
              {formatK(ctxTokens)}/{formatK(ctxLimit)}
            </span>
            <span className="h-1.5 w-10 overflow-hidden rounded-full bg-black/15 dark:bg-white/15">
              <span
                className={`block h-full rounded-full transition-all ${
                  ctxStatus === 'critical'
                    ? 'bg-rose-500'
                    : ctxStatus === 'warning'
                      ? 'bg-amber-500'
                      : 'bg-emerald-500'
                }`}
                style={{ width: `${Math.min(100, Math.max(3, ctxPct))}%` }}
              />
            </span>
            <span className="text-[10px] opacity-75">{Math.round(ctxPct)}%</span>
          </button>

          {/* /compact & /learn Actions */}
          <button
            disabled={!activeSessionId || compacting}
            onClick={() => void handleCompact()}
            title={
              contextStats?.should_compact
                ? `Context window is ${ctxPct}% full — click to compact older turns (/compact)`
                : 'Compact older conversation turns (/compact)'
            }
            className={`flex items-center gap-1 rounded-lg border px-2 py-1 text-xs font-medium transition-colors disabled:opacity-40 ${
              contextStats?.should_compact
                ? ctxStatus === 'critical'
                  ? 'border-rose-500/60 bg-rose-500/15 text-rose-400 hover:bg-rose-500/25'
                  : 'border-amber-500/60 bg-amber-500/15 text-amber-400 hover:bg-amber-500/25'
                : 'text-slate-600 hover:bg-slate-100 dark:text-slate-300 dark:hover:bg-slate-800'
            }`}
          >
            {compacting ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Minimize2 className="h-3.5 w-3.5" />}
            <span className="hidden sm:inline">/compact</span>
          </button>

          <button
            disabled={!activeSessionId || learning}
            onClick={() => void handleLearn()}
            title="Extract L1 reflection lessons (/learn)"
            className="flex items-center gap-1 rounded-lg border px-2 py-1 text-xs font-medium text-violet-600 hover:bg-violet-500/10 dark:text-violet-300 disabled:opacity-40"
          >
            <Sparkles className="h-3.5 w-3.5" />
            <span className="hidden sm:inline">/learn</span>
          </button>

          <button
            onClick={() => setInspectorOpen(!inspectorOpen)}
            title={inspectorOpen ? 'Hide Inspector' : 'Show Inspector'}
            className="rounded-lg border p-1.5 text-slate-500 hover:bg-slate-100 dark:text-slate-400 dark:hover:bg-slate-800"
          >
            {inspectorOpen ? <PanelRightClose className="h-4 w-4" /> : <PanelRightOpen className="h-4 w-4" />}
          </button>
        </div>
      </header>

      {/* Main Content + Collapsible Inspector */}
      <div className="flex flex-1 min-w-0 gap-0 overflow-hidden">
        <div className="flex flex-1 min-w-0 flex-col overflow-hidden">
          <ChatStream />
          <Composer />
        </div>
        <InspectorPanel />
      </div>
    </div>
  );
};
