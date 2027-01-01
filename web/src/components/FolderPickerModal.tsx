import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ArrowUp,
  Check,
  Clock,
  Eye,
  EyeOff,
  Folder,
  FolderGit2,
  FolderOpen,
  FolderPlus,
  HardDrive,
  Loader2,
  Search,
  X,
} from 'lucide-react';
import { api } from '../lib/api';
import { useApp } from '../lib/store';
import type { WorkspaceBrowseResp } from '../lib/types';

export const FolderPickerModal: React.FC = () => {
  const {
    workspacePickerOpen,
    setWorkspacePickerOpen,
    activeSession,
    cwd,
    recentWorkspaces,
    selectWorkspace,
    openNewSessionModal,
    openNativeFolderPicker,
    pushToast,
  } = useApp();

  const [data, setData] = useState<WorkspaceBrowseResp | null>(null);
  const [pathInput, setPathInput] = useState(cwd);
  const [filter, setFilter] = useState('');
  const [showHidden, setShowHidden] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pickingNative, setPickingNative] = useState(false);

  const loadDir = useCallback(
    async (targetPath?: string, hidden = showHidden) => {
      setLoading(true);
      setError(null);
      try {
        const res = await api.browseWorkspaceDirs(targetPath, hidden);
        setData(res);
        setPathInput(res.path);
        setFilter('');
      } catch (err) {
        setError(err instanceof Error ? err.message : 'Failed to browse directory');
      } finally {
        setLoading(false);
      }
    },
    [showHidden],
  );

  useEffect(() => {
    if (workspacePickerOpen) {
      void loadDir(cwd, showHidden);
    }
  }, [workspacePickerOpen, cwd, showHidden, loadDir]);

  const filteredDirs = useMemo(() => {
    if (!data) return [];
    const q = filter.trim().toLowerCase();
    if (!q) return data.directories;
    return data.directories.filter((d) => d.name.toLowerCase().includes(q));
  }, [data, filter]);

  if (!workspacePickerOpen) return null;

  const activePath = data?.path || pathInput.trim();
  const activeName = activePath.split('/').filter(Boolean).pop() || activePath;

  const handleConfirm = async (createNewSession: boolean) => {
    if (!activePath) return;
    setWorkspacePickerOpen(false);
    if (activeSession) {
      if (createNewSession) {
        openNewSessionModal(activePath);
      } else {
        await selectWorkspace(activePath);
      }
      return;
    }
    await selectWorkspace(activePath, { createNewSession });
  };

  const handleNativePick = async () => {
    setPickingNative(true);
    try {
      setWorkspacePickerOpen(false);
      await openNativeFolderPicker();
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Native folder picker failed');
    } finally {
      setPickingNative(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/65 p-4 backdrop-blur-sm"
      onClick={() => setWorkspacePickerOpen(false)}
    >
      <div
        className="ml-card flex h-[78vh] max-h-[680px] w-full max-w-3xl flex-col overflow-hidden rounded-2xl border shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="flex items-center justify-between border-b px-4 py-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-xl ml-accent-soft">
              <FolderOpen className="h-4 w-4" />
            </div>
            <div>
              <h2 className="text-sm font-semibold">Open Project Workspace</h2>
              <p className="text-[11px] opacity-60">
                Choose a local folder as your active project workspace for chat, tools, and file preview
              </p>
            </div>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => void handleNativePick()}
              disabled={pickingNative}
              className="flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs font-medium hover:opacity-90 ml-subtle transition-colors"
              title="Open native macOS Finder folder selector"
            >
              {pickingNative ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <FolderPlus className="h-3.5 w-3.5" style={{ color: 'var(--ml-accent-fg)' }} />
              )}
              <span>System Picker...</span>
            </button>
            <button
              type="button"
              onClick={() => setWorkspacePickerOpen(false)}
              className="rounded-lg p-1.5 opacity-60 hover:opacity-100 ml-subtle"
              title="Close"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        {/* Path Navigation Bar */}
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void loadDir(pathInput.trim(), showHidden);
          }}
          className="flex items-center gap-2 border-b px-4 py-2.5"
        >
          <button
            type="button"
            disabled={!data?.parent || loading}
            onClick={() => data?.parent && void loadDir(data.parent, showHidden)}
            title="Go to parent directory"
            className="rounded-lg border p-1.5 opacity-75 hover:opacity-100 disabled:opacity-30 ml-subtle"
          >
            <ArrowUp className="h-3.5 w-3.5" />
          </button>
          <input
            value={pathInput}
            onChange={(e) => setPathInput(e.target.value)}
            placeholder="/path/to/project"
            className="flex-1 rounded-lg border px-3 py-1.5 font-mono text-xs outline-none ml-subtle focus:ring-1"
          />
          <button
            type="submit"
            disabled={loading}
            className="rounded-lg border px-3 py-1.5 text-xs font-medium hover:opacity-90 ml-subtle"
          >
            Go
          </button>
          <button
            type="button"
            onClick={() => setShowHidden((v) => !v)}
            title={showHidden ? 'Hide dotfiles' : 'Show hidden folders'}
            className={`rounded-lg border p-1.5 transition-colors ${
              showHidden ? 'ml-accent-soft' : 'ml-subtle opacity-65 hover:opacity-100'
            }`}
          >
            {showHidden ? <Eye className="h-3.5 w-3.5" /> : <EyeOff className="h-3.5 w-3.5" />}
          </button>
        </form>

        {/* Body: Sidebar Bookmarks + Directory Grid */}
        <div className="flex flex-1 min-h-0 overflow-hidden">
          {/* Left Quick-Jump Column */}
          <div className="w-52 shrink-0 overflow-y-auto border-r p-3 space-y-4">
            {data?.bookmarks && data.bookmarks.length > 0 && (
              <div>
                <div className="mb-1.5 flex items-center gap-1.5 px-1.5 text-[10px] font-semibold uppercase tracking-wider opacity-55">
                  <HardDrive className="h-3 w-3" />
                  Locations
                </div>
                <div className="space-y-0.5">
                  {data.bookmarks.map((b) => {
                    const active = data.path === b.path;
                    return (
                      <button
                        key={b.path}
                        type="button"
                        onClick={() => void loadDir(b.path, showHidden)}
                        className={`flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left text-xs transition-colors ${
                          active ? 'ml-accent-soft font-medium' : 'opacity-75 hover:opacity-100 hover:bg-black/5 dark:hover:bg-white/5'
                        }`}
                      >
                        <Folder className="h-3.5 w-3.5 shrink-0 opacity-75" />
                        <span className="truncate">{b.label}</span>
                      </button>
                    );
                  })}
                </div>
              </div>
            )}

            {recentWorkspaces.length > 0 && (
              <div>
                <div className="mb-1.5 flex items-center gap-1.5 px-1.5 text-[10px] font-semibold uppercase tracking-wider opacity-55">
                  <Clock className="h-3 w-3" />
                  Recent
                </div>
                <div className="space-y-0.5">
                  {recentWorkspaces.slice(0, 8).map((rp) => {
                    const label = rp.split('/').filter(Boolean).pop() || rp;
                    const active = data?.path === rp;
                    return (
                      <button
                        key={rp}
                        type="button"
                        onClick={() => void loadDir(rp, showHidden)}
                        title={rp}
                        className={`flex w-full flex-col rounded-lg px-2 py-1.5 text-left transition-colors ${
                          active ? 'ml-accent-soft' : 'opacity-75 hover:opacity-100 hover:bg-black/5 dark:hover:bg-white/5'
                        }`}
                      >
                        <span className="truncate text-xs font-medium">{label}</span>
                        <span className="truncate font-mono text-[10px] opacity-55">{rp}</span>
                      </button>
                    );
                  })}
                </div>
              </div>
            )}
          </div>

          {/* Right Directory List */}
          <div className="flex flex-1 flex-col min-w-0 overflow-hidden">
            <div className="flex items-center gap-2 border-b px-3 py-2">
              <div className="relative flex-1">
                <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 opacity-45" />
                <input
                  value={filter}
                  onChange={(e) => setFilter(e.target.value)}
                  placeholder="Filter folders in current directory..."
                  className="w-full rounded-lg border py-1.5 pl-8 pr-3 text-xs outline-none ml-subtle"
                />
              </div>
              {data?.is_git_repo && (
                <span className="flex items-center gap-1 rounded-full bg-emerald-500/15 px-2.5 py-0.5 text-[10px] font-semibold text-emerald-500">
                  <FolderGit2 className="h-3 w-3" />
                  Git Repo
                </span>
              )}
            </div>

            <div className="flex-1 overflow-y-auto p-2">
              {error && (
                <div className="m-2 rounded-xl border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-400">
                  {error}
                </div>
              )}

              {loading ? (
                <div className="flex h-full items-center justify-center gap-2 text-xs opacity-60">
                  <Loader2 className="h-4 w-4 animate-spin" />
                  <span>Loading folders...</span>
                </div>
              ) : filteredDirs.length === 0 ? (
                <div className="flex h-full flex-col items-center justify-center gap-1.5 text-center px-6">
                  <FolderOpen className="h-6 w-6 opacity-35" />
                  <div className="text-xs font-medium opacity-75">
                    {filter ? 'No matching subfolders' : 'No subfolders here'}
                  </div>
                  <div className="text-[11px] opacity-55">
                    You can select <span className="font-mono">{activeName}</span> directly using the buttons below.
                  </div>
                </div>
              ) : (
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-1">
                  {filteredDirs.map((dir) => (
                    <button
                      key={dir.path}
                      type="button"
                      onClick={() => void loadDir(dir.path, showHidden)}
                      title={dir.path}
                      className="flex items-center justify-between gap-2 rounded-xl px-2.5 py-2 text-left text-xs hover:bg-black/5 dark:hover:bg-white/5 transition-colors"
                    >
                      <div className="flex items-center gap-2 min-w-0">
                        {dir.is_git_repo ? (
                          <FolderGit2 className="h-4 w-4 shrink-0" style={{ color: 'var(--ml-accent-fg)' }} />
                        ) : (
                          <Folder className="h-4 w-4 shrink-0 opacity-65" />
                        )}
                        <span className="truncate font-medium">{dir.name}</span>
                      </div>
                      {dir.is_git_repo && (
                        <span className="shrink-0 rounded bg-emerald-500/15 px-1.5 py-0.5 font-mono text-[9px] font-semibold text-emerald-500">
                          git
                        </span>
                      )}
                    </button>
                  ))}
                </div>
              )}
            </div>
          </div>
        </div>

        {/* Footer Actions */}
        <div className="flex flex-wrap items-center justify-between gap-3 border-t px-4 py-3 ml-subtle">
          <div className="min-w-0 flex-1">
            <div className="text-[10px] font-semibold uppercase tracking-wider opacity-55">
              Selected Workspace
            </div>
            <div className="truncate font-mono text-xs font-medium" title={activePath}>
              {activePath}
            </div>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            {activeSession ? (
              <button
                type="button"
                onClick={() => void handleConfirm(true)}
                disabled={!activePath}
                className="flex items-center gap-1.5 rounded-xl px-3.5 py-1.5 text-xs font-semibold text-white shadow-sm hover:opacity-95 disabled:opacity-40"
                style={{ background: 'var(--ml-user-bubble)' }}
              >
                <Check className="h-3.5 w-3.5" />
                <span>New Session in Folder...</span>
              </button>
            ) : (
              <>
                <button
                  type="button"
                  onClick={() => void handleConfirm(true)}
                  disabled={!activePath}
                  className="rounded-xl border px-3 py-1.5 text-xs font-medium hover:opacity-90 ml-card disabled:opacity-40"
                >
                  Open in New Session
                </button>
                <button
                  type="button"
                  onClick={() => void handleConfirm(false)}
                  disabled={!activePath}
                  className="flex items-center gap-1.5 rounded-xl px-3.5 py-1.5 text-xs font-semibold text-white shadow-sm hover:opacity-95 disabled:opacity-40"
                  style={{ background: 'var(--ml-user-bubble)' }}
                >
                  <Check className="h-3.5 w-3.5" />
                  <span>Use as Workspace</span>
                </button>
              </>
            )}
          </div>
        </div>
      </div>
    </div>
  );
};
