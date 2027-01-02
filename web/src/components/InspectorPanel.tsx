import React, { useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  BookOpen,
  Brain,
  FileDiff,
  Gauge,
  Globe,
  Link2,
  ListTodo,
  Minimize2,
  Package,
  Plus,
  RefreshCw,
  Sparkles,
  Square,
  X,
} from 'lucide-react';
import { api } from '../lib/api';
import { useApp } from '../lib/store';
import type { KBCitation, MemoryDTO } from '../lib/types';
import { ArtifactPreview } from './ArtifactPreview';
import { WorkspaceFilesPanel } from './WorkspaceFilesPanel';

export const InspectorPanel: React.FC = () => {
  const {
    inspectorOpen,
    setInspectorOpen,
    inspectorTab,
    setInspectorTab,
    artifacts,
    sessionFiles,
    contextStats,
    tasks,
    skills,
    refreshTasks,
    compactActiveSession,
    activeSession,
    messages,
    streamTurn,
    cwd,
    setPage,
    setMountSkillModalOpen,
    injectToChat,
    pushToast,
  } = useApp();

  const [contextMemories, setContextMemories] = useState<MemoryDTO[]>([]);
  const [loadingMemories, setLoadingMemories] = useState(false);
  const workspaceSkills = useMemo(() => skills.filter((s) => s.in_workspace), [skills]);
  const userGlobalSkills = useMemo(
    () => skills.filter((s) => !s.in_workspace && s.active_in_session),
    [skills],
  );

  const loadMemories = async () => {
    setLoadingMemories(true);
    try {
      const list = await api.listMemories({ cwd: activeSession?.cwd || cwd });
      setContextMemories(list.slice(0, 12));
    } catch {
      // ignore offline
    } finally {
      setLoadingMemories(false);
    }
  };

  useEffect(() => {
    if (inspectorOpen && inspectorTab === 'context') {
      void loadMemories();
    }
  }, [inspectorOpen, inspectorTab, activeSession?.cwd, cwd]);

  const citations = useMemo(() => {
    const out: KBCitation[] = [];
    for (const m of messages) {
      for (const tc of m.tool_calls || []) {
        if (tc.citations) out.push(...tc.citations);
      }
    }
    if (streamTurn?.citations) out.push(...streamTurn.citations);
    return out;
  }, [messages, streamTurn?.citations]);

  if (!inspectorOpen) return null;

  const tabs: Array<{
    id: typeof inspectorTab;
    label: string;
    hint: string;
    count?: number;
    icon: React.FC<{ className?: string }>;
  }> = [
    { id: 'files', label: 'Files', hint: 'Browse workspace files, preview code, and view Git diffs', count: sessionFiles?.files.length || 0, icon: FileDiff },
    { id: 'artifacts', label: 'Artifacts', hint: 'Generated images, audio, video, and reports', count: artifacts.length, icon: Package },
    {
      id: 'tasks',
      label: 'Tasks',
      hint: 'External CLI dispatches and background jobs',
      count: tasks.filter((t) => t.status === 'running' || t.status === 'queued').length,
      icon: ListTodo,
    },
    { id: 'context', label: 'Context', hint: 'Runtime engine, Obsidian citations, and memories', icon: Brain },
  ];

  const handleCancelTask = async (id: string) => {
    try {
      await api.cancelTask(id);
      await refreshTasks();
      pushToast('info', 'Task cancellation requested');
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Cancel failed');
    }
  };

  return (
    <aside className="ml-panel flex h-full w-72 xl:w-80 shrink-0 flex-col border-l">
      <div className="flex h-11 items-center justify-between border-b px-3.5">
        <span className="text-[11px] font-semibold uppercase tracking-wider opacity-70">
          Inspector
        </span>
        <button
          onClick={() => setInspectorOpen(false)}
          title="Collapse Inspector"
          className="rounded-lg p-1 opacity-60 hover:opacity-100 ml-subtle transition-opacity"
        >
          <X className="h-3.5 w-3.5" />
        </button>
      </div>

      {/* Segmented Tabs */}
      <div className="border-b px-2.5 py-2">
        <div className="ml-subtle grid grid-cols-4 rounded-xl p-1 gap-0.5">
          {tabs.map((t) => {
            const Icon = t.icon;
            const active = inspectorTab === t.id;
            return (
              <button
                key={t.id}
                onClick={() => setInspectorTab(t.id)}
                title={t.hint}
                className={`flex flex-col items-center justify-center gap-0.5 rounded-lg py-1.5 text-[10px] font-medium transition-all ${
                  active
                    ? 'ml-card shadow-sm font-semibold'
                    : 'opacity-65 hover:opacity-100'
                }`}
                style={active ? { color: 'var(--ml-accent-fg)' } : undefined}
              >
                <Icon className="h-3.5 w-3.5" />
                <span>
                  {t.label}
                  {t.count !== undefined && t.count > 0 ? ` ${t.count}` : ''}
                </span>
              </button>
            );
          })}
        </div>
      </div>

      {/* Body */}
      <div className="flex-1 overflow-y-auto p-3 space-y-3">
        {inspectorTab === 'artifacts' && (
          <>
            {artifacts.length === 0 ? (
              <div className="ml-subtle rounded-2xl border border-dashed px-4 py-8 text-center space-y-1.5">
                <Package className="mx-auto h-5 w-5 opacity-45" />
                <div className="text-xs font-medium opacity-75">No Artifacts Yet</div>
                <div className="text-[11px] opacity-55 leading-relaxed">
                  Generated images, audio, video, and reports from this session will appear here.
                </div>
              </div>
            ) : (
              artifacts.map((art) => <ArtifactPreview key={art.id} artifact={art} compact />)
            )}
          </>
        )}

        {inspectorTab === 'files' && <WorkspaceFilesPanel />}

        {inspectorTab === 'tasks' && (
          <div className="space-y-2.5">
            <div className="flex items-center justify-between">
              <span className="text-[11px] font-medium text-slate-500">Background & CLI Tasks</span>
              <button
                onClick={() => setPage('tasks')}
                className="text-[11px] font-medium text-indigo-500 hover:underline"
              >
                Open Queue →
              </button>
            </div>
            {tasks.length === 0 ? (
              <div className="py-10 text-center text-xs text-slate-400">No tasks recorded yet.</div>
            ) : (
              tasks.slice(0, 15).map((t) => (
                <div key={t.id} className="rounded-xl border bg-slate-50 p-2.5 text-xs dark:bg-slate-900/60">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono font-semibold text-slate-800 dark:text-slate-200">{t.cli_name}</span>
                    <div className="flex items-center gap-1.5">
                      <span
                        className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${
                          t.status === 'running' || t.status === 'queued'
                            ? 'bg-indigo-500/15 text-indigo-500'
                            : t.status === 'succeeded'
                              ? 'bg-emerald-500/15 text-emerald-500'
                              : 'bg-rose-500/15 text-rose-500'
                        }`}
                      >
                        {t.status}
                      </span>
                      {(t.status === 'running' || t.status === 'queued') && (
                        <button
                          onClick={() => void handleCancelTask(t.id)}
                          title="Cancel task"
                          className="rounded p-1 text-rose-500 hover:bg-rose-500/10"
                        >
                          <Square className="h-3 w-3 fill-current" />
                        </button>
                      )}
                    </div>
                  </div>
                  <div className="mt-1 truncate font-mono text-[10px] text-slate-500">
                    {t.command.join(' ')}
                  </div>
                  {t.summary && <div className="mt-1 line-clamp-2 text-[11px] text-slate-600 dark:text-slate-300">{t.summary}</div>}
                </div>
              ))
            )}
          </div>
        )}

        {inspectorTab === 'context' && (
          <div className="space-y-4">
            {/* Context Window Meter */}
            {contextStats && (
              <div
                className={`rounded-xl border p-3 text-xs space-y-2 ${
                  contextStats.status === 'critical'
                    ? 'border-rose-500/40 bg-rose-500/8'
                    : contextStats.status === 'warning'
                      ? 'border-amber-500/40 bg-amber-500/8'
                      : 'ml-subtle'
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider opacity-70">
                    {contextStats.status === 'ok' ? (
                      <Gauge className="h-3.5 w-3.5 text-emerald-500" />
                    ) : (
                      <AlertTriangle
                        className={`h-3.5 w-3.5 ${
                          contextStats.status === 'critical' ? 'text-rose-500' : 'text-amber-500'
                        }`}
                      />
                    )}
                    Context Window
                  </span>
                  <span
                    className={`rounded-full px-2 py-0.5 font-mono text-[10px] font-semibold ${
                      contextStats.status === 'critical'
                        ? 'bg-rose-500/20 text-rose-400'
                        : contextStats.status === 'warning'
                          ? 'bg-amber-500/20 text-amber-400'
                          : 'bg-emerald-500/15 text-emerald-500'
                    }`}
                  >
                    {contextStats.usage_pct}%
                  </span>
                </div>

                <div className="h-2 w-full overflow-hidden rounded-full bg-black/15 dark:bg-white/10">
                  <div
                    className={`h-full rounded-full transition-all ${
                      contextStats.status === 'critical'
                        ? 'bg-rose-500'
                        : contextStats.status === 'warning'
                          ? 'bg-amber-500'
                          : 'bg-emerald-500'
                    }`}
                    style={{ width: `${Math.min(100, Math.max(2, contextStats.usage_pct))}%` }}
                  />
                </div>

                <div className="flex items-center justify-between font-mono text-[11px]">
                  <span className="font-semibold">{contextStats.context_tokens.toLocaleString()} tok</span>
                  <span className="opacity-60">/ {contextStats.context_limit.toLocaleString()}</span>
                </div>

                <div className="grid grid-cols-3 gap-1.5 pt-0.5 text-[10px]">
                  <div className="rounded-lg border px-2 py-1 ml-card">
                    <div className="opacity-55">System</div>
                    <div className="font-mono font-semibold">
                      {contextStats.breakdown.system_tokens.toLocaleString()}
                    </div>
                  </div>
                  <div className="rounded-lg border px-2 py-1 ml-card">
                    <div className="opacity-55">Messages</div>
                    <div className="font-mono font-semibold">
                      {contextStats.breakdown.messages_tokens.toLocaleString()}
                    </div>
                  </div>
                  <div className="rounded-lg border px-2 py-1 ml-card">
                    <div className="opacity-55">Tools</div>
                    <div className="font-mono font-semibold">
                      {contextStats.breakdown.tool_outputs_tokens.toLocaleString()}
                    </div>
                  </div>
                </div>

                <div className="flex items-center justify-between text-[10px] opacity-65 pt-0.5">
                  <span>
                    Active msgs: {contextStats.active_message_count}/{contextStats.message_count}
                  </span>
                  <span>Compacted: {contextStats.compacted_times}×</span>
                </div>

                {((contextStats.loaded_instructions && contextStats.loaded_instructions.length > 0) ||
                  (contextStats.loaded_pinned_memories ?? 0) > 0) && (
                  <div className="border-t pt-2 mt-1 space-y-1">
                    <div className="text-[10px] font-semibold uppercase tracking-wider opacity-55">
                      Auto-Loaded Instructions & Pinned Memory
                    </div>
                    {(contextStats.loaded_instructions || []).map((ins) => (
                      <div
                        key={ins.path}
                        title={ins.path}
                        className="flex items-center justify-between gap-2 rounded-md px-2 py-1 text-[10.5px] ml-card border"
                      >
                        <span className="truncate font-mono">{ins.name}</span>
                        <span className="shrink-0 rounded px-1.5 py-0.5 text-[9.5px] ml-accent-soft">
                          {ins.scope}
                        </span>
                      </div>
                    ))}
                    {(contextStats.loaded_pinned_memories ?? 0) > 0 && (
                      <div className="text-[10.5px] opacity-75">
                        Pinned memories injected: <strong className="font-mono">{contextStats.loaded_pinned_memories}</strong>
                      </div>
                    )}
                  </div>
                )}

                {contextStats.should_compact && (
                  <button
                    type="button"
                    onClick={() => void compactActiveSession()}
                    className={`mt-1 flex w-full items-center justify-center gap-1.5 rounded-lg px-2.5 py-1.5 text-[11px] font-semibold text-white transition-opacity hover:opacity-95 ${
                      contextStats.status === 'critical' ? 'bg-rose-600' : 'bg-amber-600'
                    }`}
                  >
                    <Minimize2 className="h-3.5 w-3.5" />
                    Compact Older Turns (/compact)
                  </button>
                )}
              </div>
            )}

            <div className="rounded-xl border bg-slate-50 p-3 text-xs dark:bg-slate-900/60 space-y-1.5">
              <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">Session Runtime</div>
              <div className="flex justify-between">
                <span className="text-slate-500">Engine</span>
                <span className="font-mono font-medium">{activeSession?.engine || 'deepagents'}</span>
              </div>
              <div className="flex justify-between">
                <span className="text-slate-500">Mode</span>
                <span className="font-mono font-medium">{activeSession?.mode || 'accept-edits'}</span>
              </div>
              <div className="flex justify-between gap-2">
                <span className="text-slate-500 shrink-0">CWD</span>
                <span className="truncate font-mono text-[11px]" title={activeSession?.cwd || cwd}>
                  {activeSession?.cwd || cwd}
                </span>
              </div>
            </div>

            {/* Active Session Skills (Codex .agents/skills standard) */}
            <div>
              <div className="mb-1.5 flex items-center justify-between gap-2">
                <span className="flex items-center gap-1.5 text-[11px] font-semibold text-slate-500">
                  <Sparkles className="h-3.5 w-3.5 text-emerald-500" />
                  Active Skills ({workspaceSkills.length + userGlobalSkills.length})
                </span>
                <button
                  type="button"
                  onClick={() => setMountSkillModalOpen(true)}
                  className="inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-[10px] font-semibold ml-accent-soft hover:opacity-90"
                >
                  <Plus className="h-3 w-3" />
                  Mount Skill
                </button>
              </div>
              {workspaceSkills.length === 0 && userGlobalSkills.length === 0 ? (
                <div className="rounded-xl border border-dashed p-3 text-[11px] opacity-70 ml-subtle space-y-2">
                  <div>
                    No active skills in this project yet. Library skills are not loaded until mounted into{' '}
                    <code className="font-mono">.agents/skills/</code>.
                  </div>
                  <button
                    type="button"
                    onClick={() => setMountSkillModalOpen(true)}
                    className="inline-flex items-center gap-1 rounded-lg px-2.5 py-1 text-[11px] font-semibold text-white"
                    style={{ background: 'var(--ml-user-bubble)' }}
                  >
                    <Link2 className="h-3 w-3" />
                    Browse Skill Library
                  </button>
                </div>
              ) : (
                <div className="space-y-1.5">
                  {workspaceSkills.map((sk) => (
                    <div
                      key={`ws_${sk.name}`}
                      className="flex items-center justify-between gap-2 rounded-lg border border-emerald-500/20 px-2.5 py-1.5 text-xs ml-subtle"
                    >
                      <button
                        type="button"
                        onClick={() => injectToChat(`@skill:${sk.name} `)}
                        className="truncate text-left font-mono text-[11px] font-medium hover:underline"
                        title={sk.description}
                      >
                        {sk.name}
                      </button>
                      <span className="shrink-0 rounded bg-emerald-500/15 px-1.5 py-0.5 font-mono text-[9px] font-semibold text-emerald-500">
                        {sk.mount_type || 'local'}
                      </span>
                    </div>
                  ))}
                  {userGlobalSkills.map((sk) => (
                    <div
                      key={`glb_${sk.name}`}
                      className="flex items-center justify-between gap-2 rounded-lg border border-sky-500/20 px-2.5 py-1.5 text-xs ml-subtle"
                    >
                      <button
                        type="button"
                        onClick={() => injectToChat(`@skill:${sk.name} `)}
                        className="flex items-center gap-1.5 truncate text-left font-mono text-[11px] font-medium hover:underline"
                        title={`User global skill (${sk.source_dir || sk.source}): ${sk.description}`}
                      >
                        <Globe className="h-3 w-3 shrink-0 text-sky-400" />
                        <span className="truncate">{sk.name}</span>
                      </button>
                      <span className="shrink-0 rounded bg-sky-500/15 px-1.5 py-0.5 font-mono text-[9px] font-semibold text-sky-400">
                        global
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div>
              <div className="mb-1.5 flex items-center gap-1.5 text-[11px] font-semibold text-slate-500">
                <BookOpen className="h-3.5 w-3.5 text-indigo-500" />
                KB Citations ({citations.length})
              </div>
              {citations.length === 0 ? (
                <div className="rounded-xl border p-3 text-[11px] text-slate-400">
                  No Obsidian citations referenced in this session yet.
                </div>
              ) : (
                <div className="space-y-1.5">
                  {citations.map((c, idx) => (
                    <div key={idx} className="rounded-lg border p-2 text-xs">
                      <div className="font-medium text-indigo-600 dark:text-indigo-300">
                        {c.title || c.path.split('/').pop()}
                      </div>
                      <div className="truncate font-mono text-[10px] text-slate-400">
                        {c.path}
                        {c.heading ? ` § ${c.heading}` : ''}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div>
              <div className="mb-1.5 flex items-center justify-between">
                <span className="flex items-center gap-1.5 text-[11px] font-semibold text-slate-500">
                  <Brain className="h-3.5 w-3.5 text-violet-500" />
                  Relevant Memories ({contextMemories.length})
                </span>
                <div className="flex items-center gap-1">
                  <button
                    onClick={() => void loadMemories()}
                    className="rounded p-1 text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800"
                  >
                    <RefreshCw className={`h-3 w-3 ${loadingMemories ? 'animate-spin' : ''}`} />
                  </button>
                  <button
                    onClick={() => setPage('knowledge')}
                    className="text-[11px] text-indigo-500 hover:underline"
                  >
                    Manage →
                  </button>
                </div>
              </div>
              {contextMemories.length === 0 ? (
                <div className="rounded-xl border p-3 text-[11px] text-slate-400">No scoped memories yet.</div>
              ) : (
                <div className="space-y-1.5">
                  {contextMemories.map((m) => (
                    <div key={m.id} className="rounded-lg border p-2 text-xs">
                      <div className="flex items-center justify-between gap-1">
                        <span className="font-medium truncate">{m.title}</span>
                        <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[9px] dark:bg-slate-800">
                          {m.layer}
                        </span>
                      </div>
                      <div className="mt-1 line-clamp-2 text-[11px] text-slate-500 dark:text-slate-400">
                        {m.content}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        )}
      </div>
    </aside>
  );
};
