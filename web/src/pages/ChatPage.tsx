import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  Check,
  Cpu,
  FolderOpen,
  Gauge,
  Loader2,
  Lock,
  Minimize2,
  MoreHorizontal,
  PanelRightClose,
  PanelRightOpen,
  Settings,
  Sparkles,
  Wifi,
  WifiOff,
} from 'lucide-react';
import { api } from '../lib/api';
import { useApp } from '../lib/store';
import type { EngineKind } from '../lib/types';
import { ChatStream } from '../components/ChatStream';
import { Composer } from '../components/Composer';
import { InspectorPanel } from '../components/InspectorPanel';

export const ChatPage: React.FC = () => {
  const {
    activeSession,
    activeSessionId,
    draftEngine,
    contextStats,
    wsConnected,
    cwd,
    inspectorOpen,
    setInspectorOpen,
    setInspectorTab,
    setWorkspacePickerOpen,
    updateActiveSession,
    compactActiveSession,
    pushToast,
    setPage,
  } = useApp();

  const [learning, setLearning] = useState(false);
  const [compacting, setCompacting] = useState(false);
  const [moreMenuOpen, setMoreMenuOpen] = useState(false);
  const moreMenuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!moreMenuOpen) return;
    const handleOutside = (e: MouseEvent) => {
      if (moreMenuRef.current && !moreMenuRef.current.contains(e.target as Node)) {
        setMoreMenuOpen(false);
      }
    };
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setMoreMenuOpen(false);
    };
    document.addEventListener('mousedown', handleOutside);
    document.addEventListener('keydown', handleKey);
    return () => {
      document.removeEventListener('mousedown', handleOutside);
      document.removeEventListener('keydown', handleKey);
    };
  }, [moreMenuOpen]);

  const currentEngine: EngineKind = activeSession?.engine || draftEngine;
  const tokens = activeSession?.token_usage || { prompt_tokens: 0, completion_tokens: 0, total_tokens: 0 };
  const ctxTokens = contextStats?.context_tokens ?? tokens.total_tokens;
  const ctxLimit = contextStats?.context_limit ?? 1_000_000;
  const ctxPct =
    contextStats?.usage_pct ??
    Math.min(100, Math.round((ctxTokens / Math.max(1, ctxLimit)) * 1000) / 10);
  const ctxStatus =
    contextStats?.status ?? (ctxPct >= 80 ? 'critical' : ctxPct >= 65 ? 'warning' : 'ok');

  const formatTokenCount = (n: number) => {
    if (n >= 1_000_000) {
      const m = n / 1_000_000;
      return `${Number.isInteger(m) ? m.toFixed(0) : m.toFixed(1)}M`;
    }
    if (n >= 1000) {
      return `${(n / 1000).toFixed(n >= 10000 ? 0 : 1)}k`;
    }
    return `${n}`;
  };

  const folderLabel = useMemo(() => {
    const raw = activeSession?.cwd || cwd || '';
    return raw.split('/').filter(Boolean).pop() || raw || 'Workspace';
  }, [activeSession?.cwd, cwd]);

  const handleLearn = async () => {
    if (!activeSessionId) {
      pushToast('info', 'Select or start a session first');
      return;
    }
    setLearning(true);
    setMoreMenuOpen(false);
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
    setMoreMenuOpen(false);
    try {
      await compactActiveSession();
    } finally {
      setCompacting(false);
    }
  };

  return (
    <div className="flex h-full flex-1 flex-col overflow-hidden">
      {/* Calm Single-Row 48px Top Header (Codex / Antigravity style) */}
      <header className="ml-header ml-titlebar-drag relative z-40 flex h-12 shrink-0 items-center justify-between gap-3 border-b px-4">
        <div className="ml-titlebar-nodrag flex items-center gap-2.5 min-w-0">
          <h1
            className="truncate text-[13.5px] font-semibold tracking-tight max-w-[180px] sm:max-w-[260px]"
            title={activeSession?.title || 'New Chat'}
          >
            {activeSession?.title || 'New Chat'}
          </h1>

          {activeSession ? (
            <button
              type="button"
              onClick={() => {
                setInspectorTab('files');
                setInspectorOpen(true);
              }}
              title={`Locked session workspace: ${activeSession.cwd}\nClick to inspect workspace files`}
              className="flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[11px] font-mono opacity-80 hover:opacity-100 ml-subtle transition-opacity max-w-[220px]"
            >
              <Lock className="h-2.5 w-2.5 shrink-0 opacity-60" />
              <FolderOpen className="h-3 w-3 shrink-0" style={{ color: 'var(--ml-accent-fg)' }} />
              <span className="truncate">{folderLabel}</span>
            </button>
          ) : (
            <button
              type="button"
              onClick={() => setWorkspacePickerOpen(true)}
              title={`Workspace directory: ${cwd}\nClick to choose folder`}
              className="flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[11px] font-mono opacity-80 hover:opacity-100 ml-subtle transition-opacity max-w-[220px]"
            >
              <FolderOpen className="h-3 w-3 shrink-0" style={{ color: 'var(--ml-accent-fg)' }} />
              <span className="truncate">{folderLabel}</span>
            </button>
          )}

          <span
            title={wsConnected ? 'Live WebSocket stream connected' : 'WebSocket idle'}
            className={`hidden sm:inline-flex items-center gap-1 rounded-full px-1.5 py-0.5 text-[10px] font-medium ${
              wsConnected ? 'text-emerald-500' : 'opacity-45'
            }`}
          >
            {wsConnected ? <Wifi className="h-3 w-3" /> : <WifiOff className="h-3 w-3" />}
          </span>
        </div>

        <div className="ml-titlebar-nodrag flex items-center gap-2 shrink-0">
          {/* Context Window Meter Pill */}
          <button
            type="button"
            onClick={() => {
              setInspectorTab('context');
              setInspectorOpen(true);
            }}
            title={
              `Active Context: ${ctxTokens.toLocaleString()} / ${ctxLimit.toLocaleString()} tok (${ctxPct}%)\n` +
              (contextStats
                ? `System & Rules: ${contextStats.breakdown.system_tokens.toLocaleString()} | Messages: ${contextStats.breakdown.messages_tokens.toLocaleString()} | Tools: ${contextStats.breakdown.tool_outputs_tokens.toLocaleString()}\nActive msgs: ${contextStats.active_message_count}/${contextStats.message_count} · Compacted: ${contextStats.compacted_times}x\n`
                : '') +
              `Cumulative API Usage — Prompt: ${tokens.prompt_tokens.toLocaleString()} | Completion: ${tokens.completion_tokens.toLocaleString()}`
            }
            className={`hidden sm:flex items-center gap-1.5 rounded-full border px-2.5 py-1 font-mono text-[11px] tabular-nums transition-colors ${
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
              <Gauge className="h-3 w-3 shrink-0 opacity-65" />
            )}
            <span>
              {formatTokenCount(ctxTokens)}/{formatTokenCount(ctxLimit)}
            </span>
            <span className="h-1.5 w-9 overflow-hidden rounded-full bg-black/15 dark:bg-white/15">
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
            <span className="text-[10px] opacity-70">{Math.round(ctxPct)}%</span>
          </button>

          {/* Compact shortcut only highlighted when context needs compaction */}
          {contextStats?.should_compact && (
            <button
              type="button"
              disabled={!activeSessionId || compacting}
              onClick={() => void handleCompact()}
              className={`flex items-center gap-1 rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors disabled:opacity-40 ${
                ctxStatus === 'critical'
                  ? 'border-rose-500/60 bg-rose-500/15 text-rose-400 hover:bg-rose-500/25'
                  : 'border-amber-500/60 bg-amber-500/15 text-amber-400 hover:bg-amber-500/25'
              }`}
            >
              {compacting ? (
                <Loader2 className="h-3 w-3 animate-spin" />
              ) : (
                <Minimize2 className="h-3 w-3" />
              )}
              <span>Compact</span>
            </button>
          )}

          {/* Overflow Menu (Engine, /compact, /learn, Settings) */}
          <div ref={moreMenuRef} className="relative">
            <button
              type="button"
              onClick={() => setMoreMenuOpen((v) => !v)}
              title="Session actions & runtime engine"
              className="rounded-lg border p-1.5 opacity-75 hover:opacity-100 ml-subtle transition-opacity"
            >
              <MoreHorizontal className="h-4 w-4" />
            </button>

            {moreMenuOpen && (
              <div
                className="ml-popover absolute right-0 top-10 z-[60] w-56 overflow-hidden rounded-xl border p-1.5"
                style={{ backgroundColor: 'var(--ml-bg-card)' }}
              >
                <div className="px-2 py-1 text-[10px] font-semibold uppercase tracking-wider opacity-55">
                  Runtime Engine
                </div>
                <div className="mb-1.5 grid grid-cols-2 gap-1 px-1">
                  {(['deepagents', 'native'] as EngineKind[]).map((eng) => {
                    const active = currentEngine === eng;
                    return (
                      <button
                        key={eng}
                        type="button"
                        onClick={() => {
                          void updateActiveSession({ engine: eng });
                          setMoreMenuOpen(false);
                        }}
                        className={`flex items-center justify-center gap-1 rounded-lg px-2 py-1.5 text-[11px] font-medium transition-colors ${
                          active ? 'ml-accent-soft' : 'ml-subtle opacity-75 hover:opacity-100'
                        }`}
                      >
                        <Cpu className="h-3 w-3" />
                        <span>{eng}</span>
                        {active && <Check className="h-3 w-3" />}
                      </button>
                    );
                  })}
                </div>

                <div className="my-1 border-t opacity-50" />

                <button
                  type="button"
                  disabled={!activeSessionId || compacting}
                  onClick={() => void handleCompact()}
                  className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs hover:bg-black/5 dark:hover:bg-white/5 disabled:opacity-40"
                >
                  {compacting ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Minimize2 className="h-3.5 w-3.5 opacity-75" />
                  )}
                  <span>Compact Context (/compact)</span>
                </button>

                <button
                  type="button"
                  disabled={!activeSessionId || learning}
                  onClick={() => void handleLearn()}
                  className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs hover:bg-black/5 dark:hover:bg-white/5 disabled:opacity-40"
                >
                  <Sparkles className="h-3.5 w-3.5 text-violet-400" />
                  <span>Reflect Lessons (/learn)</span>
                </button>

                <div className="my-1 border-t opacity-50" />

                <button
                  type="button"
                  onClick={() => {
                    setMoreMenuOpen(false);
                    setPage('settings');
                  }}
                  className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs opacity-80 hover:opacity-100 hover:bg-black/5 dark:hover:bg-white/5"
                >
                  <Settings className="h-3.5 w-3.5" />
                  <span>API Providers & Routing</span>
                </button>
              </div>
            )}
          </div>

          <button
            type="button"
            onClick={() => setInspectorOpen(!inspectorOpen)}
            title={inspectorOpen ? 'Hide Inspector' : 'Show Inspector'}
            className="rounded-lg border p-1.5 opacity-75 hover:opacity-100 ml-subtle transition-opacity"
          >
            {inspectorOpen ? (
              <PanelRightClose className="h-4 w-4" />
            ) : (
              <PanelRightOpen className="h-4 w-4" />
            )}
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
