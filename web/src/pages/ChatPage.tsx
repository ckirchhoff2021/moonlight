import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  BrainCircuit,
  Check,
  ChevronDown,
  Cpu,
  Loader2,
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
    routing,
    wsConnected,
    inspectorOpen,
    setInspectorOpen,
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

  const activeModelDisplay = useMemo(() => {
    const envMatch = envModelOptions.find((o) => o.value === effectiveModel);
    if (envMatch) return envMatch.label;
    const localMatch = LOCAL_QWEN_OPTIONS.find((o) => o.value === effectiveModel);
    if (localMatch) {
      const svc = serviceById.get(localMatch.serviceId);
      const online = svc?.status === 'ready';
      return `${localMatch.label}${online ? '' : ' (离线)'}`;
    }
    if (effectiveModel) {
      const parts = effectiveModel.split('/');
      return parts[parts.length - 1] || effectiveModel;
    }
    return '选择模型';
  }, [effectiveModel, envModelOptions, serviceById]);

  const handleSelectEnvModel = async (value: string) => {
    const nextOverride = value === defaultBrain ? null : value;
    await updateActiveSession({ model_override: nextOverride });
    setModelMenuOpen(false);
  };

  const handleSelectLocalQwen = async (opt: LocalQwenOption) => {
    const svc = serviceById.get(opt.serviceId);
    if (svc?.status !== 'ready') {
      pushToast('info', `${opt.label} 当前未在线，请先点击右侧「拉起」按钮部署服务`);
      return;
    }
    await updateActiveSession({ model_override: opt.value });
    setModelMenuOpen(false);
  };

  const handleLaunchLocalQwen = async (e: React.MouseEvent, opt: LocalQwenOption) => {
    e.stopPropagation();
    setLaunchingServiceId(opt.serviceId);
    try {
      pushToast('info', `正在拉起本地 ${opt.label} (:8103)...`);
      await api.serviceAction(opt.serviceId, 'start');
      await refreshServicesAndMemory();
      await updateActiveSession({ model_override: opt.value });
      pushToast('success', `${opt.label} 已上线并切换为当前模型`);
      setModelMenuOpen(false);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : `拉起 ${opt.label} 失败`);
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
      pushToast('success', `已停止 ${opt.label} 并释放内存`);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : `停止 ${opt.label} 失败`);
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

  return (
    <div className="flex h-full flex-1 flex-col overflow-hidden">
      {/* Top Bar */}
      <header className="flex flex-wrap items-center justify-between gap-2 border-b bg-white/90 px-4 py-2.5 backdrop-blur dark:bg-[#0c0f16]/90">
        <div className="flex items-center gap-2.5 min-w-0">
          <h1 className="truncate text-sm font-semibold text-slate-900 dark:text-slate-100 max-w-[200px] sm:max-w-xs">
            {activeSession?.title || 'New Chat'}
          </h1>
          <span
            title={wsConnected ? 'WebSocket connected' : 'WebSocket disconnected'}
            className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-medium ${
              wsConnected
                ? 'bg-emerald-500/10 text-emerald-600 dark:text-emerald-400'
                : 'bg-slate-200 text-slate-500 dark:bg-slate-800 dark:text-slate-400'
            }`}
          >
            {wsConnected ? <Wifi className="h-3 w-3" /> : <WifiOff className="h-3 w-3" />}
            {wsConnected ? 'Live' : 'Idle'}
          </span>
        </div>

        {/* Controls */}
        <div className="flex flex-wrap items-center gap-2">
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
              title={effectiveModel || '选择主模型'}
            >
              <BrainCircuit className="h-3.5 w-3.5 text-indigo-500 shrink-0" />
              <span className="max-w-[160px] truncate">{activeModelDisplay}</span>
              <ChevronDown className="h-3 w-3 text-slate-400 shrink-0" />
            </button>

            {modelMenuOpen && (
              <div className="absolute right-0 z-40 mt-1.5 w-80 overflow-hidden rounded-xl border bg-white shadow-xl dark:bg-[#10141e]">
                {/* Section 1: Local .env Models */}
                <div className="border-b px-3 py-2">
                  <div className="mb-1.5 text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                    主模型（本地 .env）
                  </div>
                  {envModelOptions.length === 0 ? (
                    <div className="px-2 py-1.5 text-xs text-slate-400">
                      未在本地 .env 检测到模型配置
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
                                ? 'bg-indigo-500/10 text-indigo-700 dark:text-indigo-300'
                                : 'hover:bg-slate-100 dark:hover:bg-slate-800/80'
                            }`}
                          >
                            <div className="min-w-0">
                              <div className="flex items-center gap-1.5 font-medium">
                                <span className="h-1.5 w-1.5 rounded-full bg-emerald-500 shrink-0" />
                                <span className="truncate">{opt.label}</span>
                                {opt.value === defaultBrain && (
                                  <span className="rounded bg-slate-100 px-1 py-0.5 text-[9px] text-slate-500 dark:bg-slate-800">
                                    默认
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
                    <span>本地可部署模型 (Apple MLX)</span>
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
                                ? 'cursor-pointer bg-indigo-500/10 text-indigo-700 dark:text-indigo-300'
                                : 'cursor-pointer hover:bg-slate-100 dark:hover:bg-slate-800/80'
                              : 'cursor-not-allowed bg-slate-50/70 text-slate-400 dark:bg-slate-900/40'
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
                              <span className={isOnline ? 'text-slate-800 dark:text-slate-100' : ''}>
                                {opt.label}
                              </span>
                              <span className="font-mono text-[10px] text-slate-400">{opt.memHint}</span>
                            </div>
                            <div className="pl-3.5 text-[10px] text-slate-400">
                              {isOnline ? '在线 · 可直接选择' : isStarting ? '正在拉起服务...' : '离线 · 需先拉起才可选'}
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
                                title={`停止 ${opt.label} 释放内存`}
                              >
                                <Square className="h-2.5 w-2.5 fill-current" />
                                停止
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
                                {isStarting ? '拉起中' : '拉起'}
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
                  管理更多 API 与路由配置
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

          {/* Token Usage */}
          <div
            title={`Prompt: ${tokens.prompt_tokens.toLocaleString()} | Completion: ${tokens.completion_tokens.toLocaleString()}`}
            className="hidden md:flex items-center rounded-lg border bg-slate-50 px-2 py-1 font-mono text-[11px] text-slate-500 dark:bg-slate-900/70 dark:text-slate-400"
          >
            {tokens.total_tokens.toLocaleString()} tok
          </div>

          {/* /compact & /learn Actions */}
          <button
            disabled={!activeSessionId || compacting}
            onClick={() => void handleCompact()}
            title="Compact older conversation turns (/compact)"
            className="flex items-center gap-1 rounded-lg border px-2 py-1 text-xs font-medium text-slate-600 hover:bg-slate-100 dark:text-slate-300 dark:hover:bg-slate-800 disabled:opacity-40"
          >
            <Minimize2 className="h-3.5 w-3.5" />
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
