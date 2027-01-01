import React, { useEffect, useMemo, useState } from 'react';
import {
  Activity,
  Check,
  Cpu,
  GitBranch,
  History,
  Play,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  Sparkles,
  ThumbsDown,
  ThumbsUp,
  X,
} from 'lucide-react';
import { api } from '../lib/api';
import { useApp } from '../lib/store';
import type { ProposalDTO, RSIStatusDTO, TraceDTO } from '../lib/types';
import { DiffViewer } from '../components/DiffViewer';

export const EvolutionPage: React.FC = () => {
  const { sessions, activeSessionId, skills, pushToast } = useApp();

  const [tab, setTab] = useState<'proposals' | 'traces' | 'rsi'>('proposals');
  const [tierFilter, setTierFilter] = useState<'all' | 'L1' | 'L2' | 'L3'>('all');
  const [proposals, setProposals] = useState<ProposalDTO[]>([]);
  const [traces, setTraces] = useState<TraceDTO[]>([]);
  const [rsiStatus, setRsiStatus] = useState<RSIStatusDTO | null>(null);
  const [loading, setLoading] = useState(false);

  // Triggers
  const [reflectSessionId, setReflectSessionId] = useState(activeSessionId || '');
  const [optSkillName, setOptSkillName] = useState('');
  const [rsiProject, setRsiProject] = useState('default');
  const [rsiMode, setRsiMode] = useState<'rsi' | 'harness_rl'>('rsi');
  const [busyTrigger, setBusyTrigger] = useState<string | null>(null);

  const loadAll = async () => {
    setLoading(true);
    try {
      const [pRes, tRes, rRes] = await Promise.allSettled([
        api.listProposals(),
        api.listTraces(),
        api.getRSIStatus(),
      ]);
      if (pRes.status === 'fulfilled') setProposals(pRes.value);
      if (tRes.status === 'fulfilled') setTraces(tRes.value);
      if (rRes.status === 'fulfilled') setRsiStatus(rRes.value);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadAll();
  }, []);

  useEffect(() => {
    if (!reflectSessionId && activeSessionId) setReflectSessionId(activeSessionId);
  }, [activeSessionId, reflectSessionId]);

  const filteredProposals = useMemo(() => {
    return proposals.filter((p) => (tierFilter === 'all' ? true : p.tier === tierFilter));
  }, [proposals, tierFilter]);

  const handleProposalAction = async (id: string, action: 'approve' | 'reject' | 'rollback') => {
    setBusyTrigger(`prop:${id}:${action}`);
    try {
      await api.actOnProposal(id, action);
      await loadAll();
      pushToast('success', `Proposal ${action}ed`);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : `Failed to ${action} proposal`);
    } finally {
      setBusyTrigger(null);
    }
  };

  const handleReflect = async () => {
    const sid = reflectSessionId || sessions[0]?.id;
    if (!sid) {
      pushToast('info', 'Select a session first');
      return;
    }
    setBusyTrigger('reflect');
    try {
      const res = await api.triggerReflect(sid);
      await loadAll();
      pushToast('success', `Generated ${res.proposals?.length ?? 0} L1 proposal(s)`);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'L1 reflection failed');
    } finally {
      setBusyTrigger(null);
    }
  };

  const handleSkillOpt = async (skill?: string) => {
    const name = skill || optSkillName || skills[0]?.name;
    if (!name) {
      pushToast('info', 'Select a skill to optimize');
      return;
    }
    setBusyTrigger('skill_opt');
    try {
      await api.triggerSkillOpt(name);
      await loadAll();
      pushToast('success', `Skill optimization proposal created for ${name}`);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Skill optimization failed');
    } finally {
      setBusyTrigger(null);
    }
  };

  const handleTriggerRSI = async () => {
    setBusyTrigger('rsi');
    try {
      const res = await api.triggerRSI(rsiProject.trim() || 'default', rsiMode);
      await loadAll();
      pushToast('success', `Started ${rsiMode} run${res.task_id ? ` (Task ${res.task_id})` : ''}`);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'RSI run failed');
    } finally {
      setBusyTrigger(null);
    }
  };

  const pendingCount = proposals.filter((p) => p.status === 'pending').length;

  return (
    <div className="flex-1 overflow-y-auto p-5 md:p-7 space-y-6">
      {/* Header & Triggers */}
      <div className="rounded-2xl border bg-white p-5 shadow-sm dark:bg-[#10141e] space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex items-center gap-2">
              <Sparkles className="h-5 w-5 text-violet-500" />
              <h1 className="text-lg font-semibold">Guarded Self-Evolution Engine</h1>
            </div>
            <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
              L1 Reflection → L2 Trajectory Skill-Optimizer → L3 rsi-cli & MLX Harness-RL (AST-audited, Holdout-gated, Rollback-ready)
            </p>
          </div>
          <button
            onClick={() => void loadAll()}
            className="flex items-center gap-1.5 rounded-xl border px-3 py-1.5 text-xs hover:bg-slate-100 dark:hover:bg-slate-800"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
            Refresh
          </button>
        </div>

        {/* 3 Trigger Cards */}
        <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
          {/* L1 */}
          <div className="rounded-xl border bg-slate-50 p-3.5 dark:bg-slate-900/60 space-y-2">
            <div className="text-xs font-semibold text-indigo-600 dark:text-indigo-300">L1 Experience Reflection</div>
            <div className="flex gap-2">
              <select
                value={reflectSessionId}
                onChange={(e) => setReflectSessionId(e.target.value)}
                className="flex-1 min-w-0 rounded-lg border bg-white px-2 py-1 text-xs dark:bg-slate-900"
              >
                {sessions.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.title || s.id}
                  </option>
                ))}
              </select>
              <button
                disabled={busyTrigger === 'reflect'}
                onClick={() => void handleReflect()}
                className="rounded-lg bg-indigo-600 px-3 py-1 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
              >
                Reflect
              </button>
            </div>
          </div>

          {/* L2 */}
          <div className="rounded-xl border bg-slate-50 p-3.5 dark:bg-slate-900/60 space-y-2">
            <div className="text-xs font-semibold text-violet-600 dark:text-violet-300">L2 Skill Trajectory Optimizer</div>
            <div className="flex gap-2">
              <select
                value={optSkillName}
                onChange={(e) => setOptSkillName(e.target.value)}
                className="flex-1 min-w-0 rounded-lg border bg-white px-2 py-1 text-xs dark:bg-slate-900"
              >
                <option value="">Select skill...</option>
                {skills.map((sk) => (
                  <option key={sk.name} value={sk.name}>
                    {sk.name}
                  </option>
                ))}
              </select>
              <button
                disabled={busyTrigger === 'skill_opt'}
                onClick={() => void handleSkillOpt()}
                className="rounded-lg bg-violet-600 px-3 py-1 text-xs font-medium text-white hover:bg-violet-500 disabled:opacity-50"
              >
                Optimize
              </button>
            </div>
          </div>

          {/* L3 */}
          <div className="rounded-xl border bg-slate-50 p-3.5 dark:bg-slate-900/60 space-y-2">
            <div className="text-xs font-semibold text-emerald-600 dark:text-emerald-300">L3 RSI-CLI & Harness-RL</div>
            <div className="flex gap-2">
              <input
                value={rsiProject}
                onChange={(e) => setRsiProject(e.target.value)}
                placeholder="project"
                className="w-28 rounded-lg border bg-white px-2 py-1 font-mono text-xs dark:bg-slate-900"
              />
              <select
                value={rsiMode}
                onChange={(e) => setRsiMode(e.target.value as 'rsi' | 'harness_rl')}
                className="flex-1 rounded-lg border bg-white px-2 py-1 text-xs dark:bg-slate-900"
              >
                <option value="rsi">rsi-cli</option>
                <option value="harness_rl">harness_rl</option>
              </select>
              <button
                disabled={busyTrigger === 'rsi'}
                onClick={() => void handleTriggerRSI()}
                className="flex items-center gap-1 rounded-lg bg-emerald-600 px-3 py-1 text-xs font-medium text-white hover:bg-emerald-500 disabled:opacity-50"
              >
                <Play className="h-3 w-3 fill-current" />
                Run
              </button>
            </div>
          </div>
        </div>
      </div>

      {/* Navigation Tabs */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex gap-2">
          <button
            onClick={() => setTab('proposals')}
            className={`rounded-xl px-3.5 py-1.5 text-xs font-medium ${
              tab === 'proposals'
                ? 'bg-indigo-600 text-white'
                : 'border bg-white text-slate-600 dark:bg-[#10141e] dark:text-slate-300'
            }`}
          >
            Proposals ({proposals.length} • {pendingCount} pending)
          </button>
          <button
            onClick={() => setTab('traces')}
            className={`rounded-xl px-3.5 py-1.5 text-xs font-medium ${
              tab === 'traces'
                ? 'bg-indigo-600 text-white'
                : 'border bg-white text-slate-600 dark:bg-[#10141e] dark:text-slate-300'
            }`}
          >
            L2 Traces ({traces.length})
          </button>
          <button
            onClick={() => setTab('rsi')}
            className={`rounded-xl px-3.5 py-1.5 text-xs font-medium ${
              tab === 'rsi'
                ? 'bg-indigo-600 text-white'
                : 'border bg-white text-slate-600 dark:bg-[#10141e] dark:text-slate-300'
            }`}
          >
            L3 RSI Lineage & Harness-RL
          </button>
        </div>

        {tab === 'proposals' && (
          <div className="flex gap-1 rounded-xl border bg-white p-0.5 text-xs dark:bg-[#10141e]">
            {(['all', 'L1', 'L2', 'L3'] as const).map((t) => (
              <button
                key={t}
                onClick={() => setTierFilter(t)}
                className={`rounded-lg px-2.5 py-1 font-medium ${
                  tierFilter === t ? 'bg-indigo-500/15 text-indigo-600 dark:text-indigo-300' : 'text-slate-500'
                }`}
              >
                {t}
              </button>
            ))}
          </div>
        )}
      </div>

      {/* Tab Content */}
      {tab === 'proposals' && (
        <div className="space-y-4">
          {filteredProposals.length === 0 ? (
            <div className="rounded-2xl border bg-white p-10 text-center text-xs text-slate-400 dark:bg-[#10141e]">
              No evolution proposals yet. Trigger L1 Reflect, L2 Skill Opt, or L3 RSI above.
            </div>
          ) : (
            filteredProposals.map((p) => (
              <div key={p.id} className="rounded-2xl border bg-white p-4 space-y-3 dark:bg-[#10141e]">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <div className="flex flex-wrap items-center gap-2">
                      <span
                        className={`rounded-md px-2 py-0.5 font-mono text-[11px] font-bold ${
                          p.tier === 'L1'
                            ? 'bg-indigo-500/15 text-indigo-600 dark:text-indigo-300'
                            : p.tier === 'L2'
                              ? 'bg-violet-500/15 text-violet-600 dark:text-violet-300'
                              : 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-300'
                        }`}
                      >
                        {p.tier}
                      </span>
                      <span className="rounded bg-slate-100 px-2 py-0.5 font-mono text-[11px] dark:bg-slate-800">
                        {p.target_type}
                      </span>
                      <span
                        className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase ${
                          p.status === 'approved'
                            ? 'bg-emerald-500/15 text-emerald-600'
                            : p.status === 'rejected'
                              ? 'bg-rose-500/15 text-rose-600'
                              : p.status === 'rolled_back'
                                ? 'bg-slate-200 text-slate-600 dark:bg-slate-800 dark:text-slate-300'
                                : 'bg-amber-500/15 text-amber-600'
                        }`}
                      >
                        {p.status}
                      </span>
                    </div>
                    <p className="mt-2 text-sm font-medium">{p.summary}</p>
                    <div className="mt-0.5 font-mono text-[11px] text-slate-400">{p.target_path}</div>
                  </div>

                  <div className="flex items-center gap-1.5">
                    {p.status === 'pending' && (
                      <>
                        <button
                          disabled={busyTrigger === `prop:${p.id}:approve`}
                          onClick={() => void handleProposalAction(p.id, 'approve')}
                          className="flex items-center gap-1 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-500"
                        >
                          <Check className="h-3.5 w-3.5" /> Approve
                        </button>
                        <button
                          disabled={busyTrigger === `prop:${p.id}:reject`}
                          onClick={() => void handleProposalAction(p.id, 'reject')}
                          className="flex items-center gap-1 rounded-lg border border-rose-500/40 px-3 py-1.5 text-xs font-medium text-rose-600 hover:bg-rose-500/10"
                        >
                          <X className="h-3.5 w-3.5" /> Reject
                        </button>
                      </>
                    )}
                    {p.status === 'approved' && (
                      <button
                        disabled={busyTrigger === `prop:${p.id}:rollback`}
                        onClick={() => void handleProposalAction(p.id, 'rollback')}
                        className="flex items-center gap-1 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-1.5 text-xs font-medium text-amber-600 hover:bg-amber-500/20"
                      >
                        <RotateCcw className="h-3.5 w-3.5" /> Rollback
                      </button>
                    )}
                  </div>
                </div>

                {/* Before / After Metrics Comparison */}
                {(Object.keys(p.metrics_before || {}).length > 0 || Object.keys(p.metrics_after || {}).length > 0) && (
                  <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 rounded-xl border bg-slate-50 p-3 text-xs dark:bg-slate-900/60">
                    <div>
                      <div className="text-[10px] font-semibold uppercase text-slate-400">Before</div>
                      <pre className="mt-1 font-mono text-[11px]">{JSON.stringify(p.metrics_before, null, 2)}</pre>
                    </div>
                    <div>
                      <div className="text-[10px] font-semibold uppercase text-emerald-500">After (Holdout/Val)</div>
                      <pre className="mt-1 font-mono text-[11px]">{JSON.stringify(p.metrics_after, null, 2)}</pre>
                    </div>
                  </div>
                )}

                {p.diff_text && <DiffViewer diff={p.diff_text} title={p.target_path || 'Candidate Patch'} />}

                {p.snapshot_path && (
                  <div className="flex items-center gap-1.5 font-mono text-[10px] text-slate-400">
                    <History className="h-3 w-3" />
                    Snapshot: {p.snapshot_path}
                  </div>
                )}
              </div>
            ))
          )}
        </div>
      )}

      {tab === 'traces' && (
        <div className="overflow-hidden rounded-2xl border bg-white dark:bg-[#10141e]">
          <table className="w-full text-left text-xs">
            <thead className="border-b bg-slate-50 text-[11px] uppercase tracking-wider text-slate-400 dark:bg-slate-900/70">
              <tr>
                <th className="px-4 py-2.5">Skill / Engine</th>
                <th className="px-3 py-2.5">Model</th>
                <th className="px-3 py-2.5">Tools Sequence</th>
                <th className="px-3 py-2.5">Steps / Time</th>
                <th className="px-3 py-2.5">Feedback</th>
                <th className="px-4 py-2.5 text-right">Action</th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {traces.length === 0 ? (
                <tr>
                  <td colSpan={6} className="px-4 py-10 text-center text-slate-400">
                    No execution traces captured yet.
                  </td>
                </tr>
              ) : (
                traces.map((tr) => (
                  <tr key={tr.id} className="hover:bg-slate-50/60 dark:hover:bg-slate-900/30">
                    <td className="px-4 py-3">
                      <div className="font-mono font-semibold">{tr.skill_name || 'general'}</div>
                      <div className="text-[10px] text-slate-400">{tr.engine}</div>
                    </td>
                    <td className="px-3 py-3 font-mono text-[11px]">{tr.model_used}</td>
                    <td className="px-3 py-3 max-w-xs">
                      <div className="truncate font-mono text-[11px] text-slate-600 dark:text-slate-300">
                        {tr.tool_sequence
                          .map((item) =>
                            typeof item === 'string'
                              ? item
                              : item.tool_name || item.name || 'tool',
                          )
                          .join(' → ') || 'none'}
                      </div>
                      {tr.errors.length > 0 && (
                        <div className="truncate text-[10px] text-rose-500">{tr.errors[0]}</div>
                      )}
                    </td>
                    <td className="px-3 py-3 font-mono text-[11px]">
                      {tr.step_count} steps • {tr.duration_ms}ms
                    </td>
                    <td className="px-3 py-3">
                      {tr.feedback === 1 ? (
                        <ThumbsUp className="h-4 w-4 text-emerald-500" />
                      ) : tr.feedback === -1 ? (
                        <ThumbsDown className="h-4 w-4 text-rose-500" />
                      ) : (
                        <span className="text-slate-400">—</span>
                      )}
                    </td>
                    <td className="px-4 py-3 text-right">
                      {tr.skill_name && (
                        <button
                          onClick={() => void handleSkillOpt(tr.skill_name!)}
                          className="rounded-lg border px-2.5 py-1 text-[11px] hover:bg-slate-100 dark:hover:bg-slate-800"
                        >
                          Optimize
                        </button>
                      )}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      )}

      {tab === 'rsi' && (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          <div className="rounded-2xl border bg-white p-5 space-y-3 dark:bg-[#10141e]">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2 text-sm font-semibold">
                <GitBranch className="h-4 w-4 text-emerald-500" />
                RSI-CLI Archive & Pareto Lineage
              </div>
              <span
                className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${
                  rsiStatus?.available ? 'bg-emerald-500/15 text-emerald-600' : 'bg-slate-200 text-slate-500 dark:bg-slate-800'
                }`}
              >
                {rsiStatus?.available ? 'Connected' : 'Standby'}
              </span>
            </div>
            <div className="flex items-center gap-2 rounded-xl bg-emerald-500/10 px-3 py-2 text-xs text-emerald-700 dark:text-emerald-300">
              <ShieldCheck className="h-4 w-4 shrink-0" />
              AST SafetyGuard + Train/Val/Holdout gate + HITL approval enforced
            </div>
            {(rsiStatus?.projects || []).length === 0 ? (
              <div className="py-6 text-center text-xs text-slate-400">
                No isolated RSI projects initialized under MOONLIGHT_HOME/evolution/rsi/ yet.
              </div>
            ) : (
              <div className="space-y-2">
                {rsiStatus?.projects?.map((proj) => (
                  <div key={proj.name} className="rounded-xl border p-3 text-xs space-y-1">
                    <div className="flex items-center justify-between font-semibold">
                      <span className="font-mono">{proj.name}</span>
                      <span className="text-emerald-500">best: {proj.best_score ?? '—'}</span>
                    </div>
                    <div className="text-[11px] text-slate-500">
                      Generations: {proj.generations ?? 0} • Pareto front: {proj.pareto_count ?? 0}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div className="rounded-2xl border bg-white p-5 space-y-3 dark:bg-[#10141e]">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2 text-sm font-semibold">
                <Cpu className="h-4 w-4 text-indigo-500" />
                Harness-RL (MLX GRPO Local Training)
              </div>
              <span className="rounded-full bg-indigo-500/15 px-2 py-0.5 text-[10px] font-medium text-indigo-600 dark:text-indigo-300">
                {rsiStatus?.harness_rl?.status || (rsiStatus?.harness_rl?.available ? 'Ready' : 'Idle')}
              </span>
            </div>
            <div className="text-xs text-slate-500 dark:text-slate-400 space-y-1">
              <div>Isolated venv: <span className="font-mono">.venv-optiq</span></div>
              {rsiStatus?.harness_rl?.checkpoint && (
                <div>Base / Adapter: <span className="font-mono">{rsiStatus.harness_rl.checkpoint}</span></div>
              )}
            </div>
            <div className="rounded-xl border bg-slate-50 p-3 dark:bg-slate-900/60">
              <div className="mb-1 flex items-center gap-1.5 text-[11px] font-semibold text-slate-500">
                <Activity className="h-3.5 w-3.5" /> Recent Training Metrics
              </div>
              {rsiStatus?.harness_rl?.metrics && rsiStatus.harness_rl.metrics.length > 0 ? (
                <pre className="max-h-48 overflow-auto font-mono text-[11px]">
                  {JSON.stringify(rsiStatus.harness_rl.metrics.slice(-5), null, 2)}
                </pre>
              ) : (
                <div className="text-[11px] text-slate-400">No GRPO runs recorded yet.</div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
