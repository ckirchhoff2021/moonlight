import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertCircle,
  Bot,
  CalendarClock,
  CheckCircle2,
  Clock,
  Cpu,
  FlaskConical,
  FolderOpen,
  History,
  Loader2,
  MessageSquare,
  Pencil,
  Play,
  Plus,
  Power,
  RefreshCw,
  Shield,
  Sparkles,
  Terminal,
  Trash2,
  X,
} from 'lucide-react';
import { api } from '../lib/api';
import { useApp } from '../lib/store';
import type {
  AutomationActionKind,
  AutomationDTO,
  AutomationPresetDTO,
  AutomationRunDTO,
  AutomationScheduleKind,
  AutomationSchedulerStatus,
  AutomationWriteReq,
  EngineKind,
  PermissionMode,
} from '../lib/types';

type VisualScheduleTab = 'daily' | 'weekly' | 'interval' | 'once' | 'cron';

const WEEKDAY_CHOICES: Array<{ value: number; label: string }> = [
  { value: 1, label: 'Mon' },
  { value: 2, label: 'Tue' },
  { value: 3, label: 'Wed' },
  { value: 4, label: 'Thu' },
  { value: 5, label: 'Fri' },
  { value: 6, label: 'Sat' },
  { value: 0, label: 'Sun' },
];

function formatRelativeTime(iso: string | null | undefined): string {
  if (!iso) return '—';
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return iso;
  const diffSec = Math.round((dt.getTime() - Date.now()) / 1000);
  const abs = Math.abs(diffSec);
  const suffix = diffSec >= 0 ? 'from now' : 'ago';
  if (abs < 60) return diffSec >= 0 ? `in ${abs}s` : `${abs}s ago`;
  if (abs < 3600) {
    const mins = Math.round(abs / 60);
    return diffSec >= 0 ? `in ${mins}m` : `${mins}m ago`;
  }
  if (abs < 86400) {
    const hrs = Math.floor(abs / 3600);
    const mins = Math.round((abs % 3600) / 60);
    return diffSec >= 0 ? `in ${hrs}h ${mins}m` : `${hrs}h ${mins}m ago`;
  }
  const days = Math.round(abs / 86400);
  return `${days}d ${suffix}`;
}

function formatLocalDateTime(iso: string | null | undefined): string {
  if (!iso) return '—';
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return iso;
  return dt.toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  });
}

function toDatetimeLocalValue(iso?: string | null): string {
  const dt = iso ? new Date(iso) : new Date(Date.now() + 30 * 60 * 1000);
  if (Number.isNaN(dt.getTime())) return '';
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())}T${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
}

function formatDurationMs(ms: number): string {
  if (!ms || ms < 0) return '0ms';
  if (ms < 1000) return `${ms}ms`;
  if (ms < 60000) return `${(ms / 1000).toFixed(1)}s`;
  const m = Math.floor(ms / 60000);
  const s = Math.round((ms % 60000) / 1000);
  return `${m}m ${s}s`;
}

export const AutomationsPage: React.FC = () => {
  const {
    cwd,
    recentWorkspaces,
    clis,
    pushToast,
    setPage,
    selectSession,
    refreshSessions,
  } = useApp();

  const [scheduler, setScheduler] = useState<AutomationSchedulerStatus | null>(null);
  const [automations, setAutomations] = useState<AutomationDTO[]>([]);
  const [recentRuns, setRecentRuns] = useState<AutomationRunDTO[]>([]);
  const [presets, setPresets] = useState<AutomationPresetDTO[]>([]);
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState<string | null>(null);

  // Selected automation for Run History Drawer
  const [historyAuto, setHistoryAuto] = useState<AutomationDTO | null>(null);
  const [historyRuns, setHistoryRuns] = useState<AutomationRunDTO[]>([]);
  const [loadingHistory, setLoadingHistory] = useState(false);

  // Create / Edit Modal state
  const [modalOpen, setModalOpen] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [enabled, setEnabled] = useState(true);
  const [scheduleTab, setScheduleTab] = useState<VisualScheduleTab>('daily');
  const [timeHHMM, setTimeHHMM] = useState('09:00');
  const [selectedDays, setSelectedDays] = useState<number[]>([1, 2, 3, 4, 5]);
  const [intervalMinutes, setIntervalMinutes] = useState(60);
  const [onceLocal, setOnceLocal] = useState(toDatetimeLocalValue());
  const [customCron, setCustomCron] = useState('0 9 * * *');
  const [actionKind, setActionKind] = useState<AutomationActionKind>('agent_prompt');
  const [prompt, setPrompt] = useState('');
  const [cliName, setCliName] = useState('codex');
  const [targetCwd, setTargetCwd] = useState(cwd);
  const [engine, setEngine] = useState<EngineKind>('deepagents');
  const [mode, setMode] = useState<PermissionMode>('plan');
  const [reuseSession, setReuseSession] = useState(false);
  const [maxRunsStr, setMaxRunsStr] = useState('');

  // Live schedule preview
  const [previewNextRuns, setPreviewNextRuns] = useState<string[]>([]);
  const [previewLabel, setPreviewLabel] = useState('');
  const [previewError, setPreviewError] = useState<string | null>(null);

  const loadData = useCallback(async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      const [listResp, presetResp] = await Promise.all([
        api.listAutomations(),
        api.listAutomationPresets(),
      ]);
      setScheduler(listResp.scheduler);
      setAutomations(listResp.automations || []);
      setRecentRuns(listResp.recent_runs || []);
      setPresets(presetResp.presets || []);
    } catch (err) {
      if (!silent) {
        pushToast('error', err instanceof Error ? err.message : 'Failed to load automations');
      }
    } finally {
      if (!silent) setLoading(false);
    }
  }, [pushToast]);

  useEffect(() => {
    void loadData();
    const timer = window.setInterval(() => {
      void loadData(true);
    }, 8000);
    return () => window.clearInterval(timer);
  }, [loadData]);

  // Derive schedule payload from visual tabs
  const derivedSchedule = useMemo<{
    schedule_kind: AutomationScheduleKind;
    cron_expr: string;
    interval_minutes: number | null;
    run_at: string | null;
  }>(() => {
    const [hhRaw, mmRaw] = (timeHHMM || '09:00').split(':');
    const hh = Math.max(0, Math.min(23, Number.parseInt(hhRaw || '9', 10) || 0));
    const mm = Math.max(0, Math.min(59, Number.parseInt(mmRaw || '0', 10) || 0));

    if (scheduleTab === 'daily') {
      return {
        schedule_kind: 'cron',
        cron_expr: `${mm} ${hh} * * *`,
        interval_minutes: null,
        run_at: null,
      };
    }
    if (scheduleTab === 'weekly') {
      const days = selectedDays.length > 0 ? [...selectedDays].sort((a, b) => a - b).join(',') : '1-5';
      return {
        schedule_kind: 'cron',
        cron_expr: `${mm} ${hh} * * ${days}`,
        interval_minutes: null,
        run_at: null,
      };
    }
    if (scheduleTab === 'interval') {
      return {
        schedule_kind: 'interval',
        cron_expr: '',
        interval_minutes: Math.max(1, Number(intervalMinutes) || 15),
        run_at: null,
      };
    }
    if (scheduleTab === 'once') {
      const parsed = onceLocal ? new Date(onceLocal) : null;
      return {
        schedule_kind: 'once',
        cron_expr: '',
        interval_minutes: null,
        run_at: parsed && !Number.isNaN(parsed.getTime()) ? parsed.toISOString() : onceLocal,
      };
    }
    return {
      schedule_kind: 'cron',
      cron_expr: customCron.trim(),
      interval_minutes: null,
      run_at: null,
    };
  }, [scheduleTab, timeHHMM, selectedDays, intervalMinutes, onceLocal, customCron]);

  useEffect(() => {
    if (!modalOpen) return;
    let cancelled = false;
    const timer = window.setTimeout(async () => {
      try {
        const res = await api.previewAutomationSchedule({
          ...derivedSchedule,
          count: 3,
        });
        if (!cancelled) {
          setPreviewNextRuns(res.next_runs || []);
          setPreviewLabel(res.schedule_label || '');
          setPreviewError(null);
        }
      } catch (err) {
        if (!cancelled) {
          setPreviewNextRuns([]);
          setPreviewLabel('');
          setPreviewError(err instanceof Error ? err.message : 'Invalid schedule');
        }
      }
    }, 200);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [modalOpen, derivedSchedule]);

  const openCreateModal = (preset?: AutomationPresetDTO) => {
    setEditingId(null);
    setName(preset?.name || '');
    setDescription(preset?.description || '');
    setEnabled(true);
    setActionKind(preset?.action_kind || 'agent_prompt');
    setPrompt(preset?.prompt || '');
    setCliName(preset?.cli_name || clis[0]?.name || 'codex');
    setTargetCwd(preset?.cwd || cwd);
    setEngine(preset?.engine || 'deepagents');
    setMode(preset?.mode || 'plan');
    setReuseSession(Boolean(preset?.reuse_session));
    setMaxRunsStr('');

    if (preset?.schedule_kind === 'interval') {
      setScheduleTab('interval');
      setIntervalMinutes(preset.interval_minutes || 60);
    } else if (preset?.schedule_kind === 'once') {
      setScheduleTab('once');
      setOnceLocal(toDatetimeLocalValue(preset.run_at));
    } else if (preset?.cron_expr) {
      const parts = preset.cron_expr.trim().split(/\s+/);
      if (parts.length === 5 && /^\d+$/.test(parts[0]) && /^\d+$/.test(parts[1]) && parts[2] === '*' && parts[3] === '*') {
        setTimeHHMM(`${parts[1].padStart(2, '0')}:${parts[0].padStart(2, '0')}`);
        if (parts[4] === '*') {
          setScheduleTab('daily');
        } else if (parts[4] === '1-5') {
          setScheduleTab('weekly');
          setSelectedDays([1, 2, 3, 4, 5]);
        } else if (/^\d+$/.test(parts[4])) {
          setScheduleTab('weekly');
          setSelectedDays([Number(parts[4]) % 7]);
        } else {
          setScheduleTab('cron');
          setCustomCron(preset.cron_expr);
        }
      } else {
        setScheduleTab('cron');
        setCustomCron(preset.cron_expr);
      }
    } else {
      setScheduleTab('daily');
      setTimeHHMM('09:00');
      setCustomCron('0 9 * * *');
    }

    setModalOpen(true);
  };

  const openEditModal = (auto: AutomationDTO) => {
    setEditingId(auto.id);
    setName(auto.name);
    setDescription(auto.description || '');
    setEnabled(auto.enabled);
    setActionKind(auto.action_kind);
    setPrompt(auto.prompt || '');
    setCliName(auto.cli_name || 'codex');
    setTargetCwd(auto.cwd || cwd);
    setEngine(auto.engine || 'deepagents');
    setMode(auto.mode || 'plan');
    setReuseSession(auto.reuse_session);
    setMaxRunsStr(auto.max_runs ? String(auto.max_runs) : '');

    if (auto.schedule_kind === 'interval') {
      setScheduleTab('interval');
      setIntervalMinutes(auto.interval_minutes || 60);
    } else if (auto.schedule_kind === 'once') {
      setScheduleTab('once');
      setOnceLocal(toDatetimeLocalValue(auto.run_at));
    } else {
      setScheduleTab('cron');
      setCustomCron(auto.cron_expr || '0 9 * * *');
    }
    setModalOpen(true);
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim()) {
      pushToast('error', 'Automation name is required');
      return;
    }
    if (previewError) {
      pushToast('error', previewError);
      return;
    }
    const maxRuns = maxRunsStr.trim() ? Number.parseInt(maxRunsStr.trim(), 10) : null;
    const payload: AutomationWriteReq = {
      name: name.trim(),
      description: description.trim(),
      enabled,
      ...derivedSchedule,
      action_kind: actionKind,
      prompt: actionKind === 'capability_check' ? (prompt.trim() || 'quick') : prompt.trim(),
      cli_name: actionKind === 'cli_dispatch' ? cliName : '',
      cwd: targetCwd.trim() || cwd,
      engine,
      mode,
      reuse_session: reuseSession,
      max_runs: maxRuns && maxRuns > 0 ? maxRuns : null,
    };

    setSaving(true);
    try {
      if (editingId) {
        await api.updateAutomation(editingId, payload);
        pushToast('success', `Updated automation "${payload.name}"`);
      } else {
        await api.createAutomation(payload);
        pushToast('success', `Created automation "${payload.name}"`);
      }
      setModalOpen(false);
      await loadData(true);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Failed to save automation');
    } finally {
      setSaving(false);
    }
  };

  const handleToggleEnabled = async (auto: AutomationDTO) => {
    setBusyId(auto.id);
    try {
      await api.updateAutomation(auto.id, { enabled: !auto.enabled });
      await loadData(true);
      pushToast('info', `${auto.name} ${!auto.enabled ? 'enabled' : 'paused'}`);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Toggle failed');
    } finally {
      setBusyId(null);
    }
  };

  const handleRunNow = async (auto: AutomationDTO) => {
    setBusyId(auto.id);
    try {
      await api.runAutomationNow(auto.id, false);
      pushToast('success', `Triggered "${auto.name}" — running in background`);
      await loadData(true);
      window.setTimeout(() => {
        void loadData(true);
        void refreshSessions();
      }, 2500);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Failed to trigger automation');
    } finally {
      setBusyId(null);
    }
  };

  const handleDelete = async (auto: AutomationDTO) => {
    setBusyId(auto.id);
    try {
      await api.deleteAutomation(auto.id);
      if (historyAuto?.id === auto.id) setHistoryAuto(null);
      await loadData(true);
      pushToast('info', `Deleted automation "${auto.name}"`);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Delete failed');
    } finally {
      setBusyId(null);
    }
  };

  const openHistory = async (auto: AutomationDTO) => {
    setHistoryAuto(auto);
    setLoadingHistory(true);
    try {
      const runs = await api.listAutomationRuns(auto.id, 50);
      setHistoryRuns(runs);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Failed to load runs');
    } finally {
      setLoadingHistory(false);
    }
  };

  const handleJumpToSession = async (sessionId: string) => {
    await refreshSessions();
    await selectSession(sessionId);
    setPage('chat');
  };

  const enabledCount = automations.filter((a) => a.enabled).length;
  const runningNowCount = automations.filter((a) => a.is_running_now || a.last_status === 'running').length;
  const succeededRecent = recentRuns.filter((r) => r.status === 'succeeded').length;

  const actionMeta = (kind: AutomationActionKind) => {
    if (kind === 'cli_dispatch') {
      return { label: 'CLI Dispatch', icon: Terminal, cls: 'bg-emerald-500/15 text-emerald-500' };
    }
    if (kind === 'capability_check') {
      return { label: 'Capability Check', icon: FlaskConical, cls: 'bg-sky-500/15 text-sky-400' };
    }
    return { label: 'Agent Prompt', icon: Bot, cls: 'bg-violet-500/15 text-violet-400' };
  };

  const toggleWeekday = (d: number) => {
    setSelectedDays((prev) =>
      prev.includes(d) ? (prev.length > 1 ? prev.filter((x) => x !== d) : prev) : [...prev, d],
    );
  };

  return (
    <div className="flex flex-1 flex-col overflow-hidden">
      {/* Header */}
      <header className="ml-header flex flex-wrap items-center justify-between gap-3 border-b px-5 py-3">
        <div className="flex items-center gap-2.5">
          <div className="flex h-8 w-8 items-center justify-center rounded-xl ml-accent-soft">
            <CalendarClock className="h-4 w-4" />
          </div>
          <div>
            <h1 className="text-base font-semibold tracking-tight">Automations</h1>
            <p className="text-xs opacity-60">
              Schedule recurring cron, interval, or one-shot Agent prompts, CLI jobs, and local health checks
            </p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => void loadData()}
            className="flex items-center gap-1.5 rounded-xl border px-3 py-1.5 text-xs font-medium ml-subtle hover:opacity-95"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
            Refresh
          </button>
          <button
            type="button"
            onClick={() => openCreateModal()}
            className="flex items-center gap-1.5 rounded-xl px-3.5 py-1.5 text-xs font-semibold text-white shadow-sm hover:opacity-95"
            style={{ background: 'var(--ml-user-bubble)' }}
          >
            <Plus className="h-3.5 w-3.5" />
            New Automation
          </button>
        </div>
      </header>

      <div className="flex-1 overflow-y-auto p-5 md:p-6 space-y-6">
        {/* KPI Status Row */}
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
          <div className="ml-card rounded-2xl border p-3.5">
            <div className="text-[10px] font-semibold uppercase tracking-wider opacity-55">Scheduler Engine</div>
            <div className="mt-1.5 flex items-center gap-2">
              <span
                className={`h-2.5 w-2.5 rounded-full ${
                  scheduler?.running ? 'bg-emerald-500 animate-pulse' : 'bg-amber-500'
                }`}
              />
              <span className="text-sm font-semibold">{scheduler?.running ? 'Active' : 'Idle'}</span>
              <span className="font-mono text-[10px] opacity-55">
                {scheduler ? `poll ${scheduler.poll_interval_sec}s` : ''}
              </span>
            </div>
          </div>
          <div className="ml-card rounded-2xl border p-3.5">
            <div className="text-[10px] font-semibold uppercase tracking-wider opacity-55">Enabled Schedules</div>
            <div className="mt-1 text-lg font-bold font-mono">
              {enabledCount} <span className="text-xs font-normal opacity-55">/ {automations.length}</span>
            </div>
          </div>
          <div className="ml-card rounded-2xl border p-3.5">
            <div className="text-[10px] font-semibold uppercase tracking-wider opacity-55">Running Now</div>
            <div className="mt-1 flex items-center gap-2 text-lg font-bold font-mono">
              <span>{runningNowCount}</span>
              {runningNowCount > 0 && <Loader2 className="h-4 w-4 animate-spin text-indigo-500" />}
            </div>
          </div>
          <div className="ml-card rounded-2xl border p-3.5">
            <div className="text-[10px] font-semibold uppercase tracking-wider opacity-55">Recent Runs</div>
            <div className="mt-1 text-lg font-bold font-mono">
              {recentRuns.length}{' '}
              <span className="text-xs font-normal text-emerald-500">({succeededRecent} ok)</span>
            </div>
          </div>
        </div>

        {/* Quick Templates */}
        {presets.length > 0 && (
          <section className="space-y-2.5">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-1.5 text-xs font-semibold opacity-75">
                <Sparkles className="h-3.5 w-3.5 text-indigo-500" />
                Quick Start Templates
              </div>
              <span className="text-[11px] opacity-50">Click any template to customize & schedule</span>
            </div>
            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 xl:grid-cols-5">
              {presets.map((p) => {
                const meta = actionMeta(p.action_kind);
                const Icon = meta.icon;
                return (
                  <button
                    key={p.id}
                    type="button"
                    onClick={() => openCreateModal(p)}
                    className="ml-card flex flex-col justify-between rounded-xl border p-3 text-left transition-all hover:border-indigo-500/50 hover:shadow-sm"
                  >
                    <div>
                      <div className="flex items-center justify-between gap-2">
                        <span className={`inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[10px] font-semibold ${meta.cls}`}>
                          <Icon className="h-3 w-3" />
                          {meta.label}
                        </span>
                        <span className="font-mono text-[10px] opacity-55">{p.schedule_label}</span>
                      </div>
                      <div className="mt-2 text-xs font-semibold">{p.name}</div>
                      <div className="mt-1 line-clamp-2 text-[11px] opacity-60 leading-relaxed">
                        {p.description}
                      </div>
                    </div>
                    <div className="mt-2.5 text-[10.5px] font-medium" style={{ color: 'var(--ml-accent-fg)' }}>
                      + Use template
                    </div>
                  </button>
                );
              })}
            </div>
          </section>
        )}

        {/* Active & Paused Automations */}
        <section className="space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold">Scheduled Automations ({automations.length})</h2>
          </div>

          {automations.length === 0 ? (
            <div className="ml-card rounded-2xl border border-dashed px-6 py-12 text-center space-y-2.5">
              <CalendarClock className="mx-auto h-8 w-8 opacity-40" />
              <div className="text-sm font-semibold">No Automations Yet</div>
              <p className="mx-auto max-w-md text-xs opacity-60 leading-relaxed">
                Create a recurring cron, fixed-interval, or one-time automation to run Agent workflows, Obsidian
                digests, external CLI audits, or local health checks automatically while the Moonlight Daemon runs.
              </p>
              <button
                type="button"
                onClick={() => openCreateModal()}
                className="mt-2 inline-flex items-center gap-1.5 rounded-xl px-4 py-2 text-xs font-semibold text-white shadow-sm hover:opacity-95"
                style={{ background: 'var(--ml-user-bubble)' }}
              >
                <Plus className="h-3.5 w-3.5" />
                Create First Automation
              </button>
            </div>
          ) : (
            <div className="grid grid-cols-1 gap-3.5 xl:grid-cols-2">
              {automations.map((auto) => {
                const meta = actionMeta(auto.action_kind);
                const ActionIcon = meta.icon;
                const isRunning = Boolean(auto.is_running_now || auto.last_status === 'running');
                const folderName = auto.cwd.split('/').filter(Boolean).pop() || auto.cwd;

                return (
                  <div
                    key={auto.id}
                    className={`ml-card flex flex-col justify-between rounded-2xl border p-4 transition-opacity ${
                      auto.enabled ? '' : 'opacity-75'
                    }`}
                  >
                    <div>
                      <div className="flex items-start justify-between gap-3">
                        <div className="min-w-0">
                          <div className="flex flex-wrap items-center gap-2">
                            <h3 className="text-sm font-semibold truncate">{auto.name}</h3>
                            <span className={`inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[10px] font-semibold ${meta.cls}`}>
                              <ActionIcon className="h-3 w-3" />
                              {auto.action_kind === 'cli_dispatch' && auto.cli_name
                                ? `@${auto.cli_name}`
                                : meta.label}
                            </span>
                            {isRunning && (
                              <span className="inline-flex items-center gap-1 rounded-full bg-indigo-500/15 px-2 py-0.5 text-[10px] font-semibold text-indigo-400">
                                <Loader2 className="h-2.5 w-2.5 animate-spin" />
                                Running
                              </span>
                            )}
                          </div>
                          {auto.description && (
                            <p className="mt-1 text-xs opacity-65 line-clamp-2">{auto.description}</p>
                          )}
                        </div>

                        <button
                          type="button"
                          disabled={busyId === auto.id}
                          onClick={() => void handleToggleEnabled(auto)}
                          title={auto.enabled ? 'Pause automation' : 'Enable automation'}
                          className={`flex shrink-0 items-center gap-1 rounded-full border px-2.5 py-1 text-[10.5px] font-semibold transition-colors ${
                            auto.enabled
                              ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-500'
                              : 'ml-subtle opacity-65 hover:opacity-100'
                          }`}
                        >
                          <Power className="h-3 w-3" />
                          {auto.enabled ? 'On' : 'Paused'}
                        </button>
                      </div>

                      {/* Schedule & Scope Metadata */}
                      <div className="mt-3 flex flex-wrap items-center gap-2 text-[11px]">
                        <span className="inline-flex items-center gap-1 rounded-lg border px-2 py-0.5 font-medium ml-subtle">
                          <Clock className="h-3 w-3" style={{ color: 'var(--ml-accent-fg)' }} />
                          <span>{auto.schedule_label || auto.cron_expr || auto.schedule_kind}</span>
                          {auto.schedule_kind === 'cron' && auto.cron_expr && (
                            <code className="ml-1 font-mono text-[10px] opacity-55">{auto.cron_expr}</code>
                          )}
                        </span>
                        <span
                          title={auto.cwd}
                          className="inline-flex items-center gap-1 rounded-lg border px-2 py-0.5 font-mono text-[10.5px] ml-subtle max-w-[200px]"
                        >
                          <FolderOpen className="h-3 w-3 shrink-0 opacity-65" />
                          <span className="truncate">{folderName}</span>
                        </span>
                        {auto.action_kind === 'agent_prompt' && (
                          <span className="inline-flex items-center gap-1 rounded-lg border px-2 py-0.5 font-mono text-[10px] ml-subtle">
                            <Shield className="h-2.5 w-2.5 text-amber-500" />
                            {auto.mode}
                          </span>
                        )}
                      </div>

                      {/* Prompt Preview */}
                      {auto.prompt && (
                        <div className="mt-2.5 rounded-xl border px-3 py-2 font-mono text-[11px] opacity-80 ml-subtle line-clamp-2">
                          {auto.prompt}
                        </div>
                      )}

                      {/* Next / Last Run Info */}
                      <div className="mt-3 grid grid-cols-2 gap-2 text-[11px]">
                        <div className="rounded-lg border px-2.5 py-1.5 ml-subtle">
                          <div className="text-[10px] uppercase tracking-wider opacity-50">Next Run</div>
                          <div className="mt-0.5 font-medium">
                            {auto.enabled && auto.next_run_at ? (
                              <>
                                <span>{formatLocalDateTime(auto.next_run_at)}</span>
                                <span className="ml-1.5 text-[10px] opacity-60">
                                  ({formatRelativeTime(auto.next_run_at)})
                                </span>
                              </>
                            ) : (
                              <span className="opacity-50">Paused</span>
                            )}
                          </div>
                        </div>
                        <div className="rounded-lg border px-2.5 py-1.5 ml-subtle">
                          <div className="text-[10px] uppercase tracking-wider opacity-50">
                            Last Run ({auto.run_count} total)
                          </div>
                          <div className="mt-0.5 flex items-center gap-1.5 font-medium">
                            {auto.last_status === 'succeeded' && (
                              <CheckCircle2 className="h-3.5 w-3.5 text-emerald-500 shrink-0" />
                            )}
                            {auto.last_status === 'failed' && (
                              <AlertCircle className="h-3.5 w-3.5 text-rose-500 shrink-0" />
                            )}
                            {auto.last_status === 'running' && (
                              <Loader2 className="h-3.5 w-3.5 animate-spin text-indigo-500 shrink-0" />
                            )}
                            <span className="truncate">
                              {auto.last_run_at ? formatRelativeTime(auto.last_run_at) : 'Never run'}
                            </span>
                          </div>
                        </div>
                      </div>

                      {auto.last_summary && (
                        <div className="mt-2 truncate text-[11px] opacity-70" title={auto.last_summary}>
                          Last output: {auto.last_summary}
                        </div>
                      )}
                    </div>

                    {/* Actions Footer */}
                    <div className="mt-3.5 flex flex-wrap items-center gap-1.5 border-t pt-3">
                      <button
                        type="button"
                        disabled={isRunning || busyId === auto.id}
                        onClick={() => void handleRunNow(auto)}
                        className="flex items-center gap-1 rounded-lg px-2.5 py-1 text-[11px] font-semibold text-white shadow-sm hover:opacity-95 disabled:opacity-45"
                        style={{ background: 'var(--ml-user-bubble)' }}
                      >
                        {isRunning ? (
                          <Loader2 className="h-3 w-3 animate-spin" />
                        ) : (
                          <Play className="h-3 w-3 fill-current" />
                        )}
                        Run Now
                      </button>
                      <button
                        type="button"
                        onClick={() => void openHistory(auto)}
                        className="flex items-center gap-1 rounded-lg border px-2.5 py-1 text-[11px] font-medium ml-subtle hover:opacity-95"
                      >
                        <History className="h-3 w-3" />
                        Runs
                      </button>
                      {auto.session_id && (
                        <button
                          type="button"
                          onClick={() => void handleJumpToSession(auto.session_id!)}
                          className="flex items-center gap-1 rounded-lg border px-2.5 py-1 text-[11px] font-medium ml-accent-soft hover:opacity-95"
                        >
                          <MessageSquare className="h-3 w-3" />
                          Open Session
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={() => openEditModal(auto)}
                        className="ml-auto rounded-lg border p-1.5 opacity-70 hover:opacity-100 ml-subtle"
                        title="Edit automation"
                      >
                        <Pencil className="h-3 w-3" />
                      </button>
                      <button
                        type="button"
                        disabled={busyId === auto.id}
                        onClick={() => void handleDelete(auto)}
                        className="rounded-lg border border-rose-500/25 p-1.5 text-rose-400 hover:bg-rose-500/15 disabled:opacity-40"
                        title="Delete automation"
                      >
                        <Trash2 className="h-3 w-3" />
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </section>

        {/* Recent Global Execution Log */}
        {recentRuns.length > 0 && (
          <section className="space-y-2.5">
            <h2 className="text-sm font-semibold">Recent Activity</h2>
            <div className="ml-card overflow-hidden rounded-2xl border">
              <table className="w-full text-left text-xs">
                <thead className="border-b ml-subtle text-[10.5px] uppercase tracking-wider opacity-60">
                  <tr>
                    <th className="px-4 py-2.5">Automation</th>
                    <th className="px-3 py-2.5">Trigger</th>
                    <th className="px-3 py-2.5">Status</th>
                    <th className="px-3 py-2.5">Duration</th>
                    <th className="px-3 py-2.5">Summary</th>
                    <th className="px-4 py-2.5 text-right">Link</th>
                  </tr>
                </thead>
                <tbody className="divide-y">
                  {recentRuns.slice(0, 12).map((run) => {
                    const parent = automations.find((a) => a.id === run.automation_id);
                    return (
                      <tr key={run.id} className="hover:bg-black/[0.02] dark:hover:bg-white/[0.02]">
                        <td className="px-4 py-2 font-medium">
                          <div>{parent?.name || run.automation_id.slice(0, 8)}</div>
                          <div className="font-mono text-[10px] opacity-50">
                            {formatLocalDateTime(run.started_at)}
                          </div>
                        </td>
                        <td className="px-3 py-2 font-mono text-[11px] opacity-70">{run.trigger}</td>
                        <td className="px-3 py-2">
                          <span
                            className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                              run.status === 'succeeded'
                                ? 'bg-emerald-500/15 text-emerald-500'
                                : run.status === 'running'
                                  ? 'bg-indigo-500/15 text-indigo-400'
                                  : 'bg-rose-500/15 text-rose-400'
                            }`}
                          >
                            {run.status}
                          </span>
                        </td>
                        <td className="px-3 py-2 font-mono text-[11px] opacity-75">
                          {formatDurationMs(run.duration_ms)}
                        </td>
                        <td className="px-3 py-2 max-w-xs truncate opacity-75" title={run.error || run.summary}>
                          {run.error || run.summary || '—'}
                        </td>
                        <td className="px-4 py-2 text-right">
                          {run.session_id ? (
                            <button
                              type="button"
                              onClick={() => void handleJumpToSession(run.session_id!)}
                              className="text-[11px] font-medium hover:underline"
                              style={{ color: 'var(--ml-accent-fg)' }}
                            >
                              Chat →
                            </button>
                          ) : run.task_id ? (
                            <button
                              type="button"
                              onClick={() => setPage('tasks')}
                              className="text-[11px] font-medium hover:underline"
                              style={{ color: 'var(--ml-accent-fg)' }}
                            >
                              Task →
                            </button>
                          ) : (
                            <span className="opacity-40">—</span>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </section>
        )}
      </div>

      {/* Run History Modal */}
      {historyAuto && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/65 p-4 backdrop-blur-sm"
          onClick={() => setHistoryAuto(null)}
        >
          <div
            onClick={(e) => e.stopPropagation()}
            className="ml-card flex max-h-[82vh] w-full max-w-2xl flex-col overflow-hidden rounded-2xl border shadow-2xl"
          >
            <div className="flex items-center justify-between border-b px-5 py-3.5">
              <div>
                <h2 className="text-sm font-semibold">Run History · {historyAuto.name}</h2>
                <p className="text-[11px] opacity-60">{historyAuto.schedule_label || historyAuto.cron_expr}</p>
              </div>
              <button
                type="button"
                onClick={() => setHistoryAuto(null)}
                className="rounded-lg p-1.5 opacity-60 hover:opacity-100 ml-subtle"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="flex-1 overflow-y-auto p-5 space-y-2.5">
              {loadingHistory ? (
                <div className="py-10 text-center text-xs opacity-60">Loading runs...</div>
              ) : historyRuns.length === 0 ? (
                <div className="py-10 text-center text-xs opacity-60">No runs recorded yet.</div>
              ) : (
                historyRuns.map((r) => (
                  <div key={r.id} className="rounded-xl border p-3 ml-subtle space-y-1.5 text-xs">
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span
                          className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                            r.status === 'succeeded'
                              ? 'bg-emerald-500/15 text-emerald-500'
                              : r.status === 'running'
                                ? 'bg-indigo-500/15 text-indigo-400'
                                : 'bg-rose-500/15 text-rose-400'
                          }`}
                        >
                          {r.status}
                        </span>
                        <span className="font-mono text-[10.5px] opacity-65">
                          {r.trigger} · {formatDurationMs(r.duration_ms)}
                        </span>
                      </div>
                      <span className="font-mono text-[10.5px] opacity-55">
                        {formatLocalDateTime(r.started_at)}
                      </span>
                    </div>
                    {(r.summary || r.error) && (
                      <div className="whitespace-pre-wrap text-[11.5px] opacity-85 leading-relaxed">
                        {r.error || r.summary}
                      </div>
                    )}
                    <div className="flex items-center gap-2 pt-0.5">
                      {r.session_id && (
                        <button
                          type="button"
                          onClick={() => {
                            setHistoryAuto(null);
                            void handleJumpToSession(r.session_id!);
                          }}
                          className="text-[11px] font-medium hover:underline"
                          style={{ color: 'var(--ml-accent-fg)' }}
                        >
                          Open Chat Session →
                        </button>
                      )}
                      {r.task_id && (
                        <button
                          type="button"
                          onClick={() => {
                            setHistoryAuto(null);
                            setPage('tasks');
                          }}
                          className="text-[11px] font-medium hover:underline"
                          style={{ color: 'var(--ml-accent-fg)' }}
                        >
                          Inspect CLI Task →
                        </button>
                      )}
                    </div>
                  </div>
                ))
              )}
            </div>
          </div>
        </div>
      )}

      {/* Create / Edit Automation Modal */}
      {modalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/65 p-4 backdrop-blur-sm"
          onClick={() => setModalOpen(false)}
        >
          <form
            onSubmit={(e) => void handleSave(e)}
            onClick={(e) => e.stopPropagation()}
            className="ml-card flex max-h-[90vh] w-full max-w-2xl flex-col overflow-hidden rounded-2xl border shadow-2xl"
          >
            <div className="flex items-center justify-between border-b px-5 py-3.5">
              <div className="flex items-center gap-2.5">
                <div className="flex h-8 w-8 items-center justify-center rounded-xl ml-accent-soft">
                  <CalendarClock className="h-4 w-4" />
                </div>
                <div>
                  <h2 className="text-sm font-semibold">
                    {editingId ? 'Edit Automation' : 'New Automation'}
                  </h2>
                  <p className="text-[11px] opacity-60">
                    Runs automatically inside the Moonlight background Daemon using your local timezone
                  </p>
                </div>
              </div>
              <button
                type="button"
                onClick={() => setModalOpen(false)}
                className="rounded-lg p-1.5 opacity-60 hover:opacity-100 ml-subtle"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="flex-1 overflow-y-auto p-5 space-y-4">
              {/* Name & Description */}
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div className="space-y-1">
                  <label className="text-xs font-semibold">Name</label>
                  <input
                    required
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder="e.g. Morning Obsidian Digest"
                    className="w-full rounded-xl border px-3 py-2 text-xs outline-none ml-subtle"
                  />
                </div>
                <div className="space-y-1">
                  <label className="text-xs font-semibold">Description (Optional)</label>
                  <input
                    value={description}
                    onChange={(e) => setDescription(e.target.value)}
                    placeholder="What this schedule does"
                    className="w-full rounded-xl border px-3 py-2 text-xs outline-none ml-subtle"
                  />
                </div>
              </div>

              {/* Visual Schedule Builder */}
              <div className="rounded-xl border p-3.5 ml-subtle space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-xs font-semibold flex items-center gap-1.5">
                    <Clock className="h-3.5 w-3.5" style={{ color: 'var(--ml-accent-fg)' }} />
                    Schedule
                  </span>
                  <div className="flex flex-wrap gap-1 rounded-lg border p-0.5 text-[11px] ml-card">
                    {(
                      [
                        ['daily', 'Daily'],
                        ['weekly', 'Weekly'],
                        ['interval', 'Interval'],
                        ['once', 'One-time'],
                        ['cron', 'Custom Cron'],
                      ] as Array<[VisualScheduleTab, string]>
                    ).map(([id, label]) => (
                      <button
                        key={id}
                        type="button"
                        onClick={() => setScheduleTab(id)}
                        className={`rounded-md px-2 py-1 font-medium transition-colors ${
                          scheduleTab === id ? 'ml-accent-soft' : 'opacity-65 hover:opacity-100'
                        }`}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                </div>

                {scheduleTab === 'daily' && (
                  <div className="flex items-center gap-3 text-xs">
                    <span className="opacity-70">Run every day at</span>
                    <input
                      type="time"
                      value={timeHHMM}
                      onChange={(e) => setTimeHHMM(e.target.value)}
                      className="rounded-lg border px-2.5 py-1.5 font-mono text-xs ml-card"
                    />
                  </div>
                )}

                {scheduleTab === 'weekly' && (
                  <div className="space-y-2.5">
                    <div className="flex flex-wrap gap-1.5">
                      {WEEKDAY_CHOICES.map((d) => {
                        const active = selectedDays.includes(d.value);
                        return (
                          <button
                            key={d.value}
                            type="button"
                            onClick={() => toggleWeekday(d.value)}
                            className={`rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors ${
                              active ? 'ml-accent-soft' : 'ml-card opacity-65 hover:opacity-100'
                            }`}
                          >
                            {d.label}
                          </button>
                        );
                      })}
                    </div>
                    <div className="flex items-center gap-3 text-xs">
                      <span className="opacity-70">At time</span>
                      <input
                        type="time"
                        value={timeHHMM}
                        onChange={(e) => setTimeHHMM(e.target.value)}
                        className="rounded-lg border px-2.5 py-1.5 font-mono text-xs ml-card"
                      />
                    </div>
                  </div>
                )}

                {scheduleTab === 'interval' && (
                  <div className="flex flex-wrap items-center gap-2 text-xs">
                    <span className="opacity-70">Repeat every</span>
                    <input
                      type="number"
                      min={1}
                      max={43200}
                      value={intervalMinutes}
                      onChange={(e) => setIntervalMinutes(Number(e.target.value) || 1)}
                      className="w-24 rounded-lg border px-2.5 py-1.5 font-mono text-xs ml-card"
                    />
                    <span className="opacity-70">minutes</span>
                    <div className="flex items-center gap-1 ml-2">
                      {[15, 30, 60, 120, 360].map((m) => (
                        <button
                          key={m}
                          type="button"
                          onClick={() => setIntervalMinutes(m)}
                          className="rounded-md border px-2 py-0.5 text-[10px] font-mono ml-card hover:opacity-90"
                        >
                          {m >= 60 ? `${m / 60}h` : `${m}m`}
                        </button>
                      ))}
                    </div>
                  </div>
                )}

                {scheduleTab === 'once' && (
                  <div className="flex flex-wrap items-center gap-3 text-xs">
                    <span className="opacity-70">Run once at</span>
                    <input
                      type="datetime-local"
                      value={onceLocal}
                      onChange={(e) => setOnceLocal(e.target.value)}
                      className="rounded-lg border px-2.5 py-1.5 font-mono text-xs ml-card"
                    />
                  </div>
                )}

                {scheduleTab === 'cron' && (
                  <div className="space-y-1">
                    <input
                      value={customCron}
                      onChange={(e) => setCustomCron(e.target.value)}
                      placeholder="0 9 * * 1-5"
                      className="w-full rounded-lg border px-3 py-1.5 font-mono text-xs ml-card"
                    />
                    <div className="text-[10px] opacity-55">
                      Standard 5-field cron: <code>minute hour day-of-month month day-of-week</code> (e.g.{' '}
                      <code>*/30 * * * *</code>, <code>0 9 * * 1-5</code>)
                    </div>
                  </div>
                )}

                {/* Live Next-Run Preview */}
                {previewError ? (
                  <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-2.5 py-1.5 text-[11px] text-rose-400">
                    {previewError}
                  </div>
                ) : (
                  <div className="rounded-lg border px-2.5 py-2 ml-card text-[11px] space-y-1">
                    <div className="flex items-center justify-between">
                      <span className="font-medium">{previewLabel}</span>
                      {derivedSchedule.cron_expr && (
                        <code className="font-mono text-[10px] opacity-55">{derivedSchedule.cron_expr}</code>
                      )}
                    </div>
                    {previewNextRuns.length > 0 && (
                      <div className="flex flex-wrap items-center gap-1.5 text-[10px] opacity-65">
                        <span>Next triggers:</span>
                        {previewNextRuns.map((iso, i) => (
                          <span key={i} className="rounded px-1.5 py-0.5 font-mono ml-subtle">
                            {formatLocalDateTime(iso)}
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>

              {/* Action Type */}
              <div className="space-y-2">
                <label className="text-xs font-semibold">Action</label>
                <div className="grid grid-cols-3 gap-2">
                  {(
                    [
                      ['agent_prompt', 'Agent Prompt', Bot],
                      ['cli_dispatch', 'CLI Dispatch', Terminal],
                      ['capability_check', 'Health Check', FlaskConical],
                    ] as Array<[AutomationActionKind, string, React.FC<{ className?: string }>]>
                  ).map(([kind, label, Icon]) => (
                    <button
                      key={kind}
                      type="button"
                      onClick={() => setActionKind(kind)}
                      className={`flex items-center justify-center gap-1.5 rounded-xl border px-3 py-2 text-xs font-medium transition-colors ${
                        actionKind === kind ? 'ml-accent-soft' : 'ml-subtle opacity-75 hover:opacity-100'
                      }`}
                    >
                      <Icon className="h-3.5 w-3.5" />
                      {label}
                    </button>
                  ))}
                </div>
              </div>

              {/* Action Specific Fields */}
              {actionKind === 'cli_dispatch' && (
                <div className="space-y-1.5">
                  <label className="text-xs font-semibold">Target External CLI</label>
                  <select
                    value={cliName}
                    onChange={(e) => setCliName(e.target.value)}
                    className="w-full rounded-xl border px-3 py-2 text-xs ml-subtle"
                  >
                    {(clis.length > 0 ? clis.map((c) => c.name) : ['codex', 'agy', 'hermes', 'media-cli', 'obsidian']).map(
                      (c) => (
                        <option key={c} value={c}>
                          {c}
                        </option>
                      ),
                    )}
                  </select>
                </div>
              )}

              {actionKind === 'capability_check' ? (
                <div className="space-y-1.5">
                  <label className="text-xs font-semibold">Check Mode</label>
                  <select
                    value={prompt === 'full' ? 'full' : 'quick'}
                    onChange={(e) => setPrompt(e.target.value)}
                    className="w-full rounded-xl border px-3 py-2 text-xs ml-subtle"
                  >
                    <option value="quick">Quick Check (&lt;5s, no GPU)</option>
                    <option value="full">Full Live Test (32GB guarded serial model test)</option>
                  </select>
                </div>
              ) : (
                <div className="space-y-1.5">
                  <label className="text-xs font-semibold">
                    {actionKind === 'cli_dispatch' ? 'CLI Prompt / Task' : 'Agent Prompt'}
                  </label>
                  <textarea
                    required
                    rows={3}
                    value={prompt}
                    onChange={(e) => setPrompt(e.target.value)}
                    placeholder={
                      actionKind === 'cli_dispatch'
                        ? 'e.g. Review uncommitted changes and summarize risks.'
                        : 'e.g. /plan Review recent Obsidian daily notes and draft today priorities.'
                    }
                    className="w-full rounded-xl border px-3 py-2 text-xs leading-relaxed outline-none ml-subtle"
                  />
                </div>
              )}

              {/* Workspace Directory */}
              <div className="space-y-1.5">
                <label className="text-xs font-semibold">Project Workspace Directory</label>
                <input
                  value={targetCwd}
                  onChange={(e) => setTargetCwd(e.target.value)}
                  placeholder="/path/to/workspace"
                  className="w-full rounded-xl border px-3 py-2 font-mono text-xs outline-none ml-subtle"
                />
                {recentWorkspaces.length > 0 && (
                  <div className="flex flex-wrap gap-1 pt-0.5">
                    {recentWorkspaces.slice(0, 4).map((rp) => (
                      <button
                        key={rp}
                        type="button"
                        onClick={() => setTargetCwd(rp)}
                        className="rounded-md border px-2 py-0.5 font-mono text-[10px] opacity-75 hover:opacity-100 ml-subtle"
                      >
                        {rp.split('/').filter(Boolean).pop() || rp}
                      </button>
                    ))}
                  </div>
                )}
              </div>

              {/* Agent Runtime Options */}
              {actionKind === 'agent_prompt' && (
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                  <div className="space-y-1">
                    <label className="flex items-center gap-1 text-xs font-semibold">
                      <Cpu className="h-3.5 w-3.5 opacity-65" />
                      Engine
                    </label>
                    <select
                      value={engine}
                      onChange={(e) => setEngine(e.target.value as EngineKind)}
                      className="w-full rounded-xl border px-2.5 py-2 text-xs ml-subtle"
                    >
                      <option value="deepagents">deepagents</option>
                      <option value="native">native</option>
                    </select>
                  </div>
                  <div className="space-y-1">
                    <label className="flex items-center gap-1 text-xs font-semibold">
                      <Shield className="h-3.5 w-3.5 opacity-65" />
                      Permission Mode
                    </label>
                    <select
                      value={mode}
                      onChange={(e) => setMode(e.target.value as PermissionMode)}
                      className="w-full rounded-xl border px-2.5 py-2 text-xs ml-subtle"
                    >
                      <option value="plan">plan (read-only)</option>
                      <option value="accept-edits">accept-edits</option>
                      <option value="auto">auto (unattended)</option>
                    </select>
                  </div>
                  <div className="space-y-1">
                    <label className="text-xs font-semibold">Max Runs (Optional)</label>
                    <input
                      type="number"
                      min={1}
                      value={maxRunsStr}
                      onChange={(e) => setMaxRunsStr(e.target.value)}
                      placeholder="Unlimited"
                      className="w-full rounded-xl border px-2.5 py-2 font-mono text-xs ml-subtle"
                    />
                  </div>
                </div>
              )}

              {/* Toggles */}
              <div className="flex flex-wrap items-center gap-5 pt-1 text-xs">
                <label className="flex items-center gap-2 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={enabled}
                    onChange={(e) => setEnabled(e.target.checked)}
                    className="rounded"
                  />
                  <span>Enabled immediately</span>
                </label>
                {actionKind === 'agent_prompt' && (
                  <label className="flex items-center gap-2 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={reuseSession}
                      onChange={(e) => setReuseSession(e.target.checked)}
                      className="rounded"
                    />
                    <span>Reuse same session across runs</span>
                  </label>
                )}
              </div>
            </div>

            <div className="flex items-center justify-end gap-2 border-t px-5 py-3 ml-subtle">
              <button
                type="button"
                onClick={() => setModalOpen(false)}
                className="rounded-xl border px-3.5 py-1.5 text-xs font-medium ml-card hover:opacity-90"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={saving || Boolean(previewError)}
                className="flex items-center gap-1.5 rounded-xl px-4 py-1.5 text-xs font-semibold text-white shadow-sm hover:opacity-95 disabled:opacity-45"
                style={{ background: 'var(--ml-user-bubble)' }}
              >
                {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <CalendarClock className="h-3.5 w-3.5" />}
                <span>{editingId ? 'Save Changes' : 'Create Automation'}</span>
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
};
