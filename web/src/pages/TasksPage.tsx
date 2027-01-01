import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  CheckCircle2,
  Clock,
  ListTodo,
  Loader2,
  RefreshCw,
  RotateCw,
  Search,
  Square,
  Terminal,
  X,
  XCircle,
} from 'lucide-react';
import { api } from '../lib/api';
import { useApp } from '../lib/store';
import { connectTaskSocket } from '../lib/ws';
import type { ArtifactDTO, TaskDTO, TaskStatus, TaskWSServerMsg } from '../lib/types';
import { ArtifactPreview } from '../components/ArtifactPreview';

export const TasksPage: React.FC = () => {
  const { tasks, refreshTasks, pushToast } = useApp();
  const [statusFilter, setStatusFilter] = useState<'all' | TaskStatus>('all');
  const [query, setQuery] = useState('');
  const [selectedTask, setSelectedTask] = useState<TaskDTO | null>(null);
  const [streamLogs, setStreamLogs] = useState<Array<{ line: string; stream?: string }>>([]);
  const [liveArtifacts, setLiveArtifacts] = useState<ArtifactDTO[]>([]);
  const [wsConnected, setWsConnected] = useState(false);

  const socketRef = useRef<ReturnType<typeof connectTaskSocket> | null>(null);
  const logEndRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    void refreshTasks();
    return () => {
      socketRef.current?.close();
    };
  }, [refreshTasks]);

  useEffect(() => {
    logEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [streamLogs.length]);

  const openTaskDrawer = async (task: TaskDTO) => {
    socketRef.current?.close();
    setSelectedTask(task);
    setLiveArtifacts(task.artifacts || []);

    const isActive = task.status === 'running' || task.status === 'queued';
    if (isActive) {
      // WS /ws/tasks/{id} replays buffered log lines on connect; start empty to avoid duplicates.
      setStreamLogs([]);
      const sock = connectTaskSocket(
        task.id,
        (msg: TaskWSServerMsg) => {
          if (msg.type === 'task.log') {
            setStreamLogs((prev) => [...prev, { line: msg.line, stream: msg.stream }]);
          } else if (msg.type === 'task.status') {
            setSelectedTask((prev) =>
              prev
                ? {
                    ...prev,
                    status: msg.status,
                    exit_code: msg.exit_code ?? prev.exit_code,
                    summary: msg.summary ?? prev.summary,
                  }
                : prev,
            );
            void refreshTasks();
          } else if (msg.type === 'artifact.created') {
            setLiveArtifacts((prev) => [...prev.filter((a) => a.id !== msg.artifact.id), msg.artifact]);
          }
        },
        (connected) => setWsConnected(connected),
      );
      socketRef.current = sock;
      return;
    }

    setStreamLogs(
      task.logs
        ? task.logs.split('\n').map((line) => ({ line, stream: 'stdout' }))
        : [],
    );

    try {
      const fresh = await api.getTask(task.id);
      setSelectedTask(fresh);
      setLiveArtifacts(fresh.artifacts || []);
      if (fresh.logs) {
        setStreamLogs(fresh.logs.split('\n').map((line) => ({ line, stream: 'stdout' })));
      }
    } catch {
      // keep snapshot
    }
  };

  const closeDrawer = () => {
    socketRef.current?.close();
    socketRef.current = null;
    setSelectedTask(null);
    setWsConnected(false);
  };

  const handleCancel = async (task: TaskDTO) => {
    try {
      await api.cancelTask(task.id);
      await refreshTasks();
      pushToast('info', `Cancelled task ${task.id}`);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Cancel failed');
    }
  };

  const extractCleanPromptOrArgs = (task: TaskDTO): string | string[] => {
    const rawArgs = task.command.length > 1 ? task.command.slice(1) : [];
    const cli = task.cli_name.toLowerCase();

    if (cli === 'media-cli') {
      const cleaned = rawArgs.filter((a) => a !== '--json');
      return cleaned.length > 0 ? cleaned : task.summary || '';
    }

    const skipNextFlags = new Set(['--output-format', '--format']);
    const standaloneSkip = new Set(['-p', '-q', '--oneshot', '--json', '--goal']);
    const leadSubcommands = new Set(['exec', 'run', 'chat']);

    const extracted: string[] = [];
    for (let i = 0; i < rawArgs.length; i++) {
      const tok = rawArgs[i];
      if (i === 0 && leadSubcommands.has(tok)) continue;
      if (skipNextFlags.has(tok)) {
        i++;
        continue;
      }
      if (standaloneSkip.has(tok)) continue;
      extracted.push(tok);
    }

    if (extracted.length > 0) {
      return cli === 'obsidian' ? extracted : extracted.join(' ');
    }
    return task.summary || '';
  };

  const handleRetry = async (task: TaskDTO) => {
    try {
      const promptOrArgs = extractCleanPromptOrArgs(task);
      const res = await api.dispatchCLI({
        cli_name: task.cli_name,
        prompt_or_args: promptOrArgs,
        cwd: task.cwd,
        session_id: task.session_id || undefined,
        background: true,
      });
      await refreshTasks();
      pushToast('success', `Retried ${task.cli_name} as task ${res.task_id}`);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Retry failed');
    }
  };

  const filteredTasks = useMemo(() => {
    const q = query.trim().toLowerCase();
    return tasks
      .filter((t) => (statusFilter === 'all' ? true : t.status === statusFilter))
      .filter((t) => {
        if (!q) return true;
        return (
          t.cli_name.toLowerCase().includes(q) ||
          t.command.join(' ').toLowerCase().includes(q) ||
          (t.summary || '').toLowerCase().includes(q)
        );
      });
  }, [tasks, statusFilter, query]);

  const statusBadge = (status: TaskStatus) => {
    switch (status) {
      case 'running':
        return (
          <span className="inline-flex items-center gap-1 rounded-full bg-indigo-500/15 px-2.5 py-0.5 text-[11px] font-medium text-indigo-600 dark:text-indigo-300">
            <Loader2 className="h-3 w-3 animate-spin" /> running
          </span>
        );
      case 'queued':
        return (
          <span className="inline-flex items-center gap-1 rounded-full bg-amber-500/15 px-2.5 py-0.5 text-[11px] font-medium text-amber-600 dark:text-amber-300">
            <Clock className="h-3 w-3" /> queued
          </span>
        );
      case 'succeeded':
        return (
          <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/15 px-2.5 py-0.5 text-[11px] font-medium text-emerald-600 dark:text-emerald-300">
            <CheckCircle2 className="h-3 w-3" /> succeeded
          </span>
        );
      default:
        return (
          <span className="inline-flex items-center gap-1 rounded-full bg-rose-500/15 px-2.5 py-0.5 text-[11px] font-medium text-rose-600 dark:text-rose-300">
            <XCircle className="h-3 w-3" /> {status}
          </span>
        );
    }
  };

  return (
    <div className="flex flex-1 flex-col overflow-hidden">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b bg-white px-5 py-3.5 dark:bg-[#0c0f16]">
        <div className="flex items-center gap-2">
          <ListTodo className="h-5 w-5 text-indigo-500" />
          <div>
            <h1 className="text-base font-semibold">Background Tasks & CLI Queue</h1>
            <p className="text-xs text-slate-500 dark:text-slate-400">
              Live streaming terminal logs, artifact collection, cancellation & retry
            </p>
          </div>
        </div>
        <button
          onClick={() => void refreshTasks()}
          className="flex items-center gap-1.5 rounded-xl border px-3 py-1.5 text-xs hover:bg-slate-100 dark:hover:bg-slate-800"
        >
          <RefreshCw className="h-3.5 w-3.5" />
          Refresh
        </button>
      </header>

      <div className="flex-1 overflow-y-auto p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap gap-1.5">
            {(['all', 'running', 'queued', 'succeeded', 'failed', 'cancelled'] as const).map((st) => (
              <button
                key={st}
                onClick={() => setStatusFilter(st)}
                className={`rounded-xl px-3 py-1 text-xs font-medium capitalize ${
                  statusFilter === st
                    ? 'bg-indigo-600 text-white'
                    : 'border bg-white text-slate-600 dark:bg-[#10141e] dark:text-slate-300'
                }`}
              >
                {st}
              </button>
            ))}
          </div>

          <div className="relative">
            <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-400" />
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Filter tasks..."
              className="rounded-xl border bg-white pl-8 pr-3 py-1.5 text-xs outline-none focus:border-indigo-500 dark:bg-[#10141e]"
            />
          </div>
        </div>

        <div className="overflow-hidden rounded-2xl border bg-white dark:bg-[#10141e]">
          <table className="w-full text-left text-xs">
            <thead className="border-b bg-slate-50 text-[11px] uppercase tracking-wider text-slate-400 dark:bg-slate-900/70">
              <tr>
                <th className="px-4 py-2.5">CLI / Command</th>
                <th className="px-3 py-2.5">Status</th>
                <th className="px-3 py-2.5">CWD</th>
                <th className="px-3 py-2.5">Summary</th>
                <th className="px-3 py-2.5">Created</th>
                <th className="px-4 py-2.5 text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {filteredTasks.length === 0 ? (
                <tr>
                  <td colSpan={6} className="px-4 py-12 text-center text-slate-400">
                    No tasks match the current filter.
                  </td>
                </tr>
              ) : (
                filteredTasks.map((t) => (
                  <tr key={t.id} className="hover:bg-slate-50/60 dark:hover:bg-slate-900/30">
                    <td className="px-4 py-3 max-w-xs">
                      <div className="flex items-center gap-2">
                        <span className="font-mono font-bold text-slate-800 dark:text-slate-100">{t.cli_name}</span>
                        <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] dark:bg-slate-800">
                          {t.source}
                        </span>
                      </div>
                      <div className="mt-1 truncate font-mono text-[11px] text-slate-500" title={t.command.join(' ')}>
                        {t.command.join(' ')}
                      </div>
                    </td>
                    <td className="px-3 py-3">
                      {statusBadge(t.status)}
                      {t.exit_code !== null && (
                        <div className="mt-1 font-mono text-[10px] text-slate-400">exit: {t.exit_code}</div>
                      )}
                    </td>
                    <td className="px-3 py-3 font-mono text-[11px] text-slate-400 max-w-[160px] truncate" title={t.cwd}>
                      {t.cwd}
                    </td>
                    <td className="px-3 py-3 max-w-xs">
                      <div className="line-clamp-2 text-[11px] text-slate-600 dark:text-slate-300">
                        {t.summary || '—'}
                      </div>
                      {t.artifacts.length > 0 && (
                        <div className="mt-1 text-[10px] text-indigo-500 font-medium">
                          {t.artifacts.length} artifact(s)
                        </div>
                      )}
                    </td>
                    <td className="px-3 py-3 font-mono text-[11px] text-slate-400 whitespace-nowrap">
                      {new Date(t.created_at).toLocaleTimeString()}
                    </td>
                    <td className="px-4 py-3 text-right">
                      <div className="inline-flex items-center gap-1.5">
                        <button
                          onClick={() => void openTaskDrawer(t)}
                          className="inline-flex items-center gap-1 rounded-lg border px-2.5 py-1 text-[11px] font-medium hover:bg-slate-100 dark:hover:bg-slate-800"
                        >
                          <Terminal className="h-3 w-3" />
                          Logs
                        </button>
                        {(t.status === 'running' || t.status === 'queued') ? (
                          <button
                            onClick={() => void handleCancel(t)}
                            className="inline-flex items-center gap-1 rounded-lg bg-rose-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-rose-500"
                          >
                            <Square className="h-3 w-3 fill-current" />
                            Cancel
                          </button>
                        ) : (
                          <button
                            onClick={() => void handleRetry(t)}
                            className="inline-flex items-center gap-1 rounded-lg border px-2.5 py-1 text-[11px] hover:bg-slate-100 dark:hover:bg-slate-800"
                          >
                            <RotateCw className="h-3 w-3" />
                            Retry
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Streaming Log Drawer */}
      {selectedTask && (
        <div className="fixed inset-0 z-50 flex justify-end bg-black/50 backdrop-blur-sm">
          <div className="flex h-full w-full max-w-3xl flex-col border-l bg-white shadow-2xl dark:bg-[#0c0f16]">
            <div className="flex items-center justify-between border-b px-5 py-3.5">
              <div>
                <div className="flex items-center gap-2">
                  <Terminal className="h-4 w-4 text-indigo-500" />
                  <span className="font-mono text-sm font-bold">{selectedTask.cli_name}</span>
                  {statusBadge(selectedTask.status)}
                  {wsConnected && (
                    <span className="rounded-full bg-emerald-500/15 px-2 py-0.5 text-[10px] text-emerald-500">
                      WS Streaming
                    </span>
                  )}
                </div>
                <div className="mt-0.5 font-mono text-[11px] text-slate-400">
                  {selectedTask.command.join(' ')}
                </div>
              </div>
              <div className="flex items-center gap-2">
                {(selectedTask.status === 'running' || selectedTask.status === 'queued') && (
                  <button
                    onClick={() => void handleCancel(selectedTask)}
                    className="rounded-lg bg-rose-600 px-3 py-1 text-xs font-medium text-white hover:bg-rose-500"
                  >
                    Cancel Task
                  </button>
                )}
                <button onClick={closeDrawer} className="rounded p-1.5 text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800">
                  <X className="h-4 w-4" />
                </button>
              </div>
            </div>

            <div className="flex-1 overflow-y-auto bg-slate-950 p-4 font-mono text-xs leading-5 text-slate-200">
              {streamLogs.length === 0 ? (
                <div className="text-slate-500">Waiting for task output...</div>
              ) : (
                streamLogs.map((l, idx) => (
                  <div
                    key={idx}
                    className={`whitespace-pre-wrap ${l.stream === 'stderr' ? 'text-rose-300' : 'text-slate-200'}`}
                  >
                    {l.line}
                  </div>
                ))
              )}
              <div ref={logEndRef} />
            </div>

            {liveArtifacts.length > 0 && (
              <div className="border-t p-4 max-h-72 overflow-y-auto space-y-2">
                <div className="text-xs font-semibold">Produced Artifacts ({liveArtifacts.length})</div>
                <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                  {liveArtifacts.map((art) => (
                    <ArtifactPreview key={art.id} artifact={art} compact />
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
};
