import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Archive,
  BookOpen,
  CalendarClock,
  Check,
  ChevronDown,
  Cpu,
  FolderOpen,
  FolderPlus,
  FolderSearch,
  ListTodo,
  MessageSquare,
  Moon,
  Palette,
  Pencil,
  Pin,
  Plus,
  Search,
  Settings,
  Sparkles,
  Trash2,
  X,
} from 'lucide-react';
import { api } from '../lib/api';
import { useApp } from '../lib/store';
import { THEMES, getThemeMeta } from '../lib/themes';
import type { NavPage, SessionDTO } from '../lib/types';
import { FolderPickerModal } from './FolderPickerModal';
import { MountSkillModal } from './MountSkillModal';
import { NewSessionModal } from './NewSessionModal';

const NAV_ITEMS: Array<{ id: NavPage; label: string; icon: React.FC<{ className?: string }> }> = [
  { id: 'chat', label: 'Chat', icon: MessageSquare },
  { id: 'capabilities', label: 'Capabilities Hub', icon: Cpu },
  { id: 'knowledge', label: 'Knowledge & Memory', icon: BookOpen },
  { id: 'evolution', label: 'Evolution', icon: Sparkles },
  { id: 'automations', label: 'Automations', icon: CalendarClock },
  { id: 'tasks', label: 'Tasks', icon: ListTodo },
  { id: 'settings', label: 'Settings', icon: Settings },
];

export const Sidebar: React.FC = () => {
  const {
    themeId,
    setThemeId,
    page,
    setPage,
    cwd,
    recentWorkspaces,
    setWorkspacePickerOpen,
    openNewSessionModal,
    mountSkillModalOpen,
    setMountSkillModalOpen,
    selectWorkspace,
    openNativeFolderPicker,
    sessions,
    activeSessionId,
    activeSession,
    selectSession,
    deleteSessionById,
    refreshSessions,
    systemMemory,
    services,
    tasks,
    daemonOnline,
    pushToast,
  } = useApp();

  const [search, setSearch] = useState('');
  const [showArchived, setShowArchived] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editTitle, setEditTitle] = useState('');
  const [cwdMenuOpen, setCwdMenuOpen] = useState(false);
  const [themeMenuOpen, setThemeMenuOpen] = useState(false);
  const [customCwd, setCustomCwd] = useState(cwd);
  const themeMenuRef = useRef<HTMLDivElement | null>(null);
  const cwdMenuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!themeMenuOpen) return;
    const onOutside = (e: MouseEvent) => {
      if (themeMenuRef.current && !themeMenuRef.current.contains(e.target as Node)) {
        setThemeMenuOpen(false);
      }
    };
    document.addEventListener('mousedown', onOutside);
    return () => document.removeEventListener('mousedown', onOutside);
  }, [themeMenuOpen]);

  useEffect(() => {
    if (!cwdMenuOpen) return;
    const onOutside = (e: MouseEvent) => {
      if (cwdMenuRef.current && !cwdMenuRef.current.contains(e.target as Node)) {
        setCwdMenuOpen(false);
      }
    };
    document.addEventListener('mousedown', onOutside);
    return () => document.removeEventListener('mousedown', onOutside);
  }, [cwdMenuOpen]);

  const workspaceChoices = useMemo(() => {
    const all = [cwd, ...recentWorkspaces, ...sessions.map((s) => s.cwd)].filter(Boolean);
    return Array.from(new Set(all)).slice(0, 10);
  }, [cwd, recentWorkspaces, sessions]);

  const currentFolderName = cwd.split('/').filter(Boolean).pop() || cwd;

  const activeThemeMeta = getThemeMeta(themeId);

  const runningTasksCount = tasks.filter((t) => t.status === 'running' || t.status === 'queued').length;
  const activeServices = services.filter((s) => s.status === 'ready' || s.status === 'starting' || s.loaded);

  const filteredSessions = useMemo(() => {
    const q = search.trim().toLowerCase();
    return sessions
      .filter((s) => (showArchived ? true : !s.archived))
      .filter((s) => {
        if (!q) return true;
        return s.title.toLowerCase().includes(q) || s.cwd.toLowerCase().includes(q);
      })
      .sort((a, b) => {
        if (a.pinned !== b.pinned) return a.pinned ? -1 : 1;
        return b.updated_at.localeCompare(a.updated_at);
      });
  }, [sessions, search, showArchived]);

  const handlePin = async (e: React.MouseEvent, s: SessionDTO) => {
    e.stopPropagation();
    try {
      await api.updateSession(s.id, { pinned: !s.pinned });
      await refreshSessions();
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Failed to pin session');
    }
  };

  const handleArchive = async (e: React.MouseEvent, s: SessionDTO) => {
    e.stopPropagation();
    try {
      await api.updateSession(s.id, { archived: !s.archived });
      await refreshSessions();
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Failed to archive session');
    }
  };

  const handleDelete = async (e: React.MouseEvent, s: SessionDTO) => {
    e.stopPropagation();
    await deleteSessionById(s.id);
    pushToast('info', `Deleted "${s.title}"`);
  };

  const startRename = (e: React.MouseEvent, s: SessionDTO) => {
    e.stopPropagation();
    setEditingId(s.id);
    setEditTitle(s.title);
  };

  const submitRename = async (id: string) => {
    if (!editTitle.trim()) {
      setEditingId(null);
      return;
    }
    try {
      await api.updateSession(id, { title: editTitle.trim() });
      setEditingId(null);
      await refreshSessions();
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Rename failed');
    }
  };

  const memUsedGb = systemMemory?.used_gb ?? 0;
  const memTotalGb = systemMemory?.total_gb ?? 32;
  const memPct = Math.min(100, Math.round((memUsedGb / Math.max(1, memTotalGb)) * 100));
  const isDesktopApp = Boolean(
    typeof window !== 'undefined' &&
      (window as unknown as { __moonlightDesktop?: { isDesktopApp?: boolean } }).__moonlightDesktop
        ?.isDesktopApp,
  );

  return (
    <aside className="ml-sidebar relative z-30 flex h-full w-64 shrink-0 flex-col border-r select-none">
      {/* macOS native desktop app traffic-light safe spacer */}
      {isDesktopApp && <div className="ml-titlebar-drag h-7 shrink-0" />}
      {/* Brand Header + 6-Theme Palette Picker */}
      <div className="flex h-12 items-center justify-between px-3.5 border-b">
        <div className="flex items-center gap-2.5">
          <div
            className="flex h-7 w-7 items-center justify-center rounded-lg text-white shadow-sm"
            style={{ background: 'var(--ml-user-bubble)' }}
          >
            <Moon className="h-3.5 w-3.5" />
          </div>
          <div>
            <div className="flex items-center gap-1.5 text-sm font-semibold tracking-tight">
              Moonlight
              <span
                title={daemonOnline ? 'Daemon online (127.0.0.1:4800)' : 'Daemon offline'}
                className={`h-1.5 w-1.5 rounded-full ${daemonOnline ? 'bg-emerald-500' : 'bg-rose-500'}`}
              />
            </div>
            <div className="text-[10px] opacity-55">Apple Silicon AI</div>
          </div>
        </div>

        <div ref={themeMenuRef} className="relative">
          <button
            type="button"
            onClick={() => setThemeMenuOpen((v) => !v)}
            title={`Switch color theme (current: ${activeThemeMeta.name})`}
            className="flex items-center gap-1 rounded-lg px-2 py-1 text-[11px] opacity-80 hover:opacity-100 ml-subtle transition-all"
          >
            <span
              className="h-2.5 w-2.5 rounded-full ring-1 ring-white/20"
              style={{ backgroundColor: activeThemeMeta.swatches[2] }}
            />
            <Palette className="h-3.5 w-3.5" />
          </button>

          {themeMenuOpen && (
            <div
              className="ml-popover absolute left-0 top-9 z-[60] w-60 rounded-2xl border p-2"
              style={{ backgroundColor: 'var(--ml-bg-card)' }}
            >
              <div className="px-2 py-1 text-[10px] font-semibold uppercase tracking-wider opacity-55">
                Color Themes ({THEMES.length})
              </div>
              <div className="mt-1 space-y-1">
                {THEMES.map((t) => {
                  const selected = t.id === themeId;
                  return (
                    <button
                      key={t.id}
                      type="button"
                      onClick={() => {
                        setThemeId(t.id);
                        setThemeMenuOpen(false);
                      }}
                      className={`flex w-full items-center justify-between gap-2 rounded-xl px-2.5 py-2 text-left transition-all ${
                        selected ? 'ml-accent-soft' : 'hover:bg-black/5 dark:hover:bg-white/5'
                      }`}
                    >
                      <div className="flex items-center gap-2.5 min-w-0">
                        <div className="flex -space-x-1 shrink-0">
                          {t.swatches.map((hex, i) => (
                            <span
                              key={i}
                              className="h-3.5 w-3.5 rounded-full ring-1 ring-black/20 dark:ring-white/20"
                              style={{ backgroundColor: hex }}
                            />
                          ))}
                        </div>
                        <div className="min-w-0">
                          <div className="truncate text-xs font-medium">{t.name}</div>
                          <div className="truncate text-[10px] opacity-60">{t.subtitle}</div>
                        </div>
                      </div>
                      {selected && <Check className="h-3.5 w-3.5 shrink-0" />}
                    </button>
                  );
                })}
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Project Workspace Switcher */}
      <div ref={cwdMenuRef} className="px-3 py-2.5 border-b relative">
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => {
              setCustomCwd(cwd);
              setCwdMenuOpen((v) => !v);
            }}
            title={`Active project workspace: ${cwd}`}
            className="flex flex-1 min-w-0 items-center justify-between gap-1.5 rounded-xl border px-2.5 py-1.5 text-left text-xs ml-subtle hover:opacity-95 transition-colors"
          >
            <div className="flex items-center gap-2 min-w-0">
              <FolderOpen className="h-3.5 w-3.5 shrink-0" style={{ color: 'var(--ml-accent-fg)' }} />
              <div className="min-w-0">
                <div className="truncate text-[11px] font-semibold leading-tight">{currentFolderName}</div>
                <div className="truncate font-mono text-[9px] opacity-55 leading-tight">{cwd}</div>
              </div>
            </div>
            <ChevronDown className={`h-3.5 w-3.5 shrink-0 opacity-50 transition-transform ${cwdMenuOpen ? 'rotate-180' : ''}`} />
          </button>

          <button
            type="button"
            onClick={() => void openNativeFolderPicker()}
            title="Open Project Folder... (Cmd+O)"
            className="flex h-[34px] w-[34px] shrink-0 items-center justify-center rounded-xl border ml-subtle opacity-80 hover:opacity-100 transition-opacity"
          >
            <FolderPlus className="h-3.5 w-3.5" style={{ color: 'var(--ml-accent-fg)' }} />
          </button>
        </div>

        {cwdMenuOpen && (
          <div className="ml-card absolute left-3 right-3 top-14 z-40 rounded-2xl border p-2.5 shadow-2xl">
            <div className="mb-1 flex items-center justify-between">
              <span className="text-[10px] font-semibold uppercase tracking-wider opacity-55">
                {activeSession ? 'Start Session in Folder' : 'Project Workspace'}
              </span>
              <span className="font-mono text-[10px] opacity-45">Cmd+O</span>
            </div>
            {activeSession && (
              <div className="mb-2 text-[10px] opacity-60 leading-snug">
                Current session directory is locked. Picking another folder opens a new session.
              </div>
            )}

            <div className="grid grid-cols-2 gap-1.5 mb-2.5">
              <button
                type="button"
                onClick={() => {
                  setCwdMenuOpen(false);
                  void openNativeFolderPicker();
                }}
                className="flex items-center justify-center gap-1.5 rounded-xl px-2 py-1.5 text-[11px] font-semibold text-white shadow-sm hover:opacity-95"
                style={{ background: 'var(--ml-user-bubble)' }}
              >
                <FolderPlus className="h-3.5 w-3.5" />
                <span>Open Folder...</span>
              </button>
              <button
                type="button"
                onClick={() => {
                  setCwdMenuOpen(false);
                  setWorkspacePickerOpen(true);
                }}
                className="flex items-center justify-center gap-1.5 rounded-xl border px-2 py-1.5 text-[11px] font-medium ml-subtle hover:opacity-95"
              >
                <FolderSearch className="h-3.5 w-3.5" />
                <span>Browse...</span>
              </button>
            </div>

            <div className="mb-1 text-[10px] font-semibold uppercase tracking-wider opacity-50">
              Recent Workspaces
            </div>
            <div className="max-h-44 space-y-0.5 overflow-y-auto mb-2">
              {workspaceChoices.map((p) => {
                const name = p.split('/').filter(Boolean).pop() || p;
                const active = cwd === p;
                return (
                  <button
                    key={p}
                    type="button"
                    onClick={() => {
                      void selectWorkspace(p);
                      setCwdMenuOpen(false);
                    }}
                    title={p}
                    className={`flex w-full items-center justify-between gap-2 rounded-lg px-2 py-1.5 text-left transition-colors ${
                      active ? 'ml-accent-soft' : 'hover:bg-black/5 dark:hover:bg-white/5'
                    }`}
                  >
                    <div className="min-w-0">
                      <div className="truncate text-[11px] font-medium">{name}</div>
                      <div className="truncate font-mono text-[9px] opacity-55">{p}</div>
                    </div>
                    {active && <Check className="h-3 w-3 shrink-0" />}
                  </button>
                );
              })}
            </div>

            <form
              onSubmit={(e) => {
                e.preventDefault();
                if (customCwd.trim()) {
                  void selectWorkspace(customCwd.trim());
                }
                setCwdMenuOpen(false);
              }}
              className="flex gap-1 border-t pt-2"
            >
              <input
                value={customCwd}
                onChange={(e) => setCustomCwd(e.target.value)}
                placeholder="/path/to/workspace"
                className="flex-1 min-w-0 rounded-lg border px-2 py-1 font-mono text-[11px] outline-none ml-subtle"
              />
              <button
                type="submit"
                className="rounded-lg px-2.5 py-1 text-[11px] font-medium text-white hover:opacity-95"
                style={{ background: 'var(--ml-user-bubble)' }}
              >
                Set
              </button>
            </form>
          </div>
        )}
      </div>
      <FolderPickerModal />
      <NewSessionModal />
      <MountSkillModal
        open={mountSkillModalOpen}
        onClose={() => setMountSkillModalOpen(false)}
      />

      {/* Global Navigation */}
      <nav className="px-2 py-2 space-y-0.5 border-b">
        {NAV_ITEMS.map((item) => {
          const Icon = item.icon;
          const active = page === item.id;
          return (
            <button
              key={item.id}
              onClick={() => setPage(item.id)}
              className={`flex w-full items-center justify-between rounded-lg px-2.5 py-1.5 text-xs font-medium transition-colors ${
                active
                  ? 'bg-indigo-500/15 text-indigo-600 dark:text-indigo-300'
                  : 'text-slate-600 hover:bg-slate-100 dark:text-slate-400 dark:hover:bg-slate-800/60 dark:hover:text-slate-200'
              }`}
            >
              <span className="flex items-center gap-2.5">
                <Icon className="h-4 w-4" />
                {item.label}
              </span>
              {item.id === 'tasks' && runningTasksCount > 0 && (
                <span className="rounded-full bg-indigo-600 px-1.5 py-0.5 text-[10px] font-semibold text-white">
                  {runningTasksCount}
                </span>
              )}
            </button>
          );
        })}
      </nav>

      {/* Sessions Header & Search */}
      <div className="px-3 pt-3 pb-2 space-y-2">
        <div className="flex items-center justify-between">
          <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">Sessions</span>
          <div className="flex items-center gap-1">
            <button
              onClick={() => setShowArchived((v) => !v)}
              title={showArchived ? 'Hide archived' : 'Show archived'}
              className={`rounded px-1.5 py-0.5 text-[10px] transition-colors ${
                showArchived
                  ? 'bg-slate-200 text-slate-800 dark:bg-slate-700 dark:text-slate-200'
                  : 'text-slate-400 hover:text-slate-600 dark:hover:text-slate-300'
              }`}
            >
              Archived
            </button>
            <button
              onClick={() => openNewSessionModal()}
              title="Start a new session and choose its project directory (Cmd+N)"
              className="flex items-center gap-1 rounded-md px-2 py-1 text-[11px] font-semibold text-white shadow-sm hover:opacity-95 transition-opacity"
              style={{ background: 'var(--ml-user-bubble)' }}
            >
              <Plus className="h-3 w-3" />
              New
            </button>
          </div>
        </div>
        <div className="relative">
          <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-400" />
          <input
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Filter sessions..."
            className="w-full rounded-lg border bg-slate-50 pl-8 pr-2.5 py-1.5 text-xs outline-none focus:border-indigo-500 dark:bg-slate-900/60"
          />
        </div>
      </div>

      {/* Session List */}
      <div className="flex-1 overflow-y-auto px-2 pb-2 space-y-0.5">
        {filteredSessions.length === 0 ? (
          <div className="px-3 py-6 text-center text-xs text-slate-400">No sessions yet</div>
        ) : (
          filteredSessions.map((s) => {
            const active = s.id === activeSessionId && page === 'chat';
            return (
              <div
                key={s.id}
                onClick={() => {
                  setPage('chat');
                  void selectSession(s.id);
                }}
                className={`group flex items-center justify-between gap-1.5 rounded-lg px-2.5 py-2 cursor-pointer transition-colors ${
                  active
                    ? 'bg-indigo-500/12 text-indigo-700 dark:bg-indigo-500/15 dark:text-indigo-200'
                    : 'hover:bg-slate-100 dark:hover:bg-slate-800/50 text-slate-700 dark:text-slate-300'
                }`}
              >
                <div className="min-w-0 flex-1">
                  {editingId === s.id ? (
                    <div className="flex items-center gap-1" onClick={(e) => e.stopPropagation()}>
                      <input
                        autoFocus
                        value={editTitle}
                        onChange={(e) => setEditTitle(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter') void submitRename(s.id);
                          if (e.key === 'Escape') setEditingId(null);
                        }}
                        className="w-full rounded border bg-white px-1.5 py-0.5 text-xs outline-none dark:bg-slate-900"
                      />
                      <button onClick={() => void submitRename(s.id)} className="text-emerald-500">
                        <Check className="h-3.5 w-3.5" />
                      </button>
                      <button onClick={() => setEditingId(null)} className="text-slate-400">
                        <X className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  ) : (
                    <>
                      <div className="flex items-center gap-1.5">
                        {s.pinned && <Pin className="h-3 w-3 shrink-0 text-amber-500" />}
                        <span className="truncate text-xs font-medium">{s.title || 'Untitled'}</span>
                      </div>
                      <div className="mt-0.5 flex items-center gap-1.5 text-[10px] text-slate-400">
                        <span className="truncate font-mono">{s.cwd.split('/').pop() || s.cwd}</span>
                        <span>•</span>
                        <span>{s.mode}</span>
                        {s.archived && <span className="text-amber-500">(archived)</span>}
                      </div>
                    </>
                  )}
                </div>
                {editingId !== s.id && (
                  <div className="hidden group-hover:flex items-center gap-0.5 shrink-0">
                    <button
                      onClick={(e) => void handlePin(e, s)}
                      title={s.pinned ? 'Unpin' : 'Pin'}
                      className="rounded p-1 text-slate-400 hover:bg-slate-200 hover:text-slate-700 dark:hover:bg-slate-700 dark:hover:text-slate-200"
                    >
                      <Pin className="h-3 w-3" />
                    </button>
                    <button
                      onClick={(e) => startRename(e, s)}
                      title="Rename"
                      className="rounded p-1 text-slate-400 hover:bg-slate-200 hover:text-slate-700 dark:hover:bg-slate-700 dark:hover:text-slate-200"
                    >
                      <Pencil className="h-3 w-3" />
                    </button>
                    <button
                      onClick={(e) => void handleArchive(e, s)}
                      title={s.archived ? 'Restore' : 'Archive'}
                      className="rounded p-1 text-slate-400 hover:bg-slate-200 hover:text-slate-700 dark:hover:bg-slate-700 dark:hover:text-slate-200"
                    >
                      <Archive className="h-3 w-3" />
                    </button>
                    <button
                      onClick={(e) => void handleDelete(e, s)}
                      title="Delete"
                      className="rounded p-1 text-slate-400 hover:bg-rose-500/20 hover:text-rose-500"
                    >
                      <Trash2 className="h-3 w-3" />
                    </button>
                  </div>
                )}
              </div>
            );
          })
        )}
      </div>

      {/* Bottom-left Live Memory & Active Services Pill */}
      <div className="border-t p-2.5">
        <button
          onClick={() => setPage('capabilities')}
          className="w-full rounded-xl border bg-slate-50 p-2.5 text-left hover:bg-slate-100 dark:bg-slate-900/70 dark:hover:bg-slate-800/80 transition-colors"
        >
          <div className="flex items-center justify-between text-[11px]">
            <span className="font-medium text-slate-700 dark:text-slate-200">Unified Memory</span>
            <span className="font-mono text-slate-500 dark:text-slate-400">
              {memUsedGb.toFixed(1)}/{memTotalGb.toFixed(0)} GB
            </span>
          </div>
          <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800">
            <div
              className={`h-full rounded-full transition-all ${
                memPct > 85 ? 'bg-rose-500' : memPct > 65 ? 'bg-amber-500' : 'bg-indigo-500'
              }`}
              style={{ width: `${memPct}%` }}
            />
          </div>
          <div className="mt-2 flex items-center justify-between text-[10px] text-slate-500 dark:text-slate-400">
            <span className="flex items-center gap-1.5">
              <span
                className={`h-1.5 w-1.5 rounded-full ${
                  activeServices.length > 0 ? 'bg-emerald-500 animate-pulse' : 'bg-slate-400'
                }`}
              />
              {activeServices.length > 0
                ? `${activeServices.length} local model${activeServices.length > 1 ? 's' : ''} active`
                : 'Local models idle'}
            </span>
            <span className="text-indigo-500 font-medium">Hub →</span>
          </div>
        </button>
      </div>
    </aside>
  );
};
