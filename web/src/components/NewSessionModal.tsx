import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ArrowUp,
  Check,
  Clock,
  Copy,
  Cpu,
  Folder,
  FolderGit2,
  FolderOpen,
  FolderPlus,
  FolderSearch,
  Globe,
  Link2,
  Loader2,
  Lock,
  Play,
  Search,
  Shield,
  Sparkles,
  X,
} from 'lucide-react';
import { api } from '../lib/api';
import { useApp } from '../lib/store';
import type { EngineKind, PermissionMode, SkillDTO, WorkspaceBrowseResp } from '../lib/types';

export const NewSessionModal: React.FC = () => {
  const {
    newSessionModalOpen,
    setNewSessionModalOpen,
    newSessionInitialCwd,
    cwd,
    recentWorkspaces,
    draftEngine,
    draftMode,
    createNewSession,
    pushToast,
  } = useApp();

  const [selectedCwd, setSelectedCwd] = useState(cwd);
  const [title, setTitle] = useState('');
  const [engine, setEngine] = useState<EngineKind>(draftEngine);
  const [mode, setMode] = useState<PermissionMode>(draftMode);
  const [pickingNative, setPickingNative] = useState(false);
  const [creating, setCreating] = useState(false);

  // Embedded mini folder browser
  const [browseOpen, setBrowseOpen] = useState(false);
  const [browseData, setBrowseData] = useState<WorkspaceBrowseResp | null>(null);
  const [browseLoading, setBrowseLoading] = useState(false);
  const [browseError, setBrowseError] = useState<string | null>(null);

  // Skills for the selected directory
  const [dirSkills, setDirSkills] = useState<SkillDTO[]>([]);
  const [skillsLoading, setSkillsLoading] = useState(false);
  const [skillQuery, setSkillQuery] = useState('');
  const [selectedMountSkills, setSelectedMountSkills] = useState<string[]>([]);
  const [mountMode, setMountMode] = useState<'symlink' | 'copy'>('symlink');

  useEffect(() => {
    if (newSessionModalOpen) {
      setSelectedCwd(newSessionInitialCwd || cwd);
      setTitle('');
      setEngine(draftEngine);
      setMode(draftMode);
      setBrowseOpen(false);
      setBrowseError(null);
      setSkillQuery('');
      setSelectedMountSkills([]);
      setMountMode('symlink');
    }
  }, [newSessionModalOpen, newSessionInitialCwd, cwd, draftEngine, draftMode]);

  useEffect(() => {
    if (!newSessionModalOpen) return;
    const target = selectedCwd.trim();
    if (!target) {
      setDirSkills([]);
      return;
    }
    let cancelled = false;
    const timer = window.setTimeout(async () => {
      setSkillsLoading(true);
      try {
        const list = await api.listSkills({ cwd: target, includeContent: false });
        if (!cancelled) {
          setDirSkills(list);
          // Drop any previously checked skill that already exists inside the newly chosen directory
          const existingWs = new Set(list.filter((s) => s.in_workspace).map((s) => s.name));
          setSelectedMountSkills((prev) => prev.filter((name) => !existingWs.has(name)));
        }
      } catch {
        if (!cancelled) setDirSkills([]);
      } finally {
        if (!cancelled) setSkillsLoading(false);
      }
    }, 180);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [newSessionModalOpen, selectedCwd]);

  const { workspaceSkills, userGlobalSkills, librarySkills } = useMemo(() => {
    const q = skillQuery.trim().toLowerCase();
    const matches = (s: SkillDTO) =>
      !q ||
      s.name.toLowerCase().includes(q) ||
      s.description.toLowerCase().includes(q) ||
      s.category.toLowerCase().includes(q) ||
      s.source.toLowerCase().includes(q);
    return {
      workspaceSkills: dirSkills.filter((s) => s.in_workspace),
      userGlobalSkills: dirSkills.filter((s) => !s.in_workspace && s.active_in_session),
      librarySkills: dirSkills.filter((s) => !s.in_workspace && !s.active_in_session && matches(s)),
    };
  }, [dirSkills, skillQuery]);

  const loadBrowse = useCallback(async (targetPath?: string) => {
    setBrowseLoading(true);
    setBrowseError(null);
    try {
      const res = await api.browseWorkspaceDirs(targetPath, false);
      setBrowseData(res);
      setSelectedCwd(res.path);
    } catch (err) {
      setBrowseError(err instanceof Error ? err.message : 'Unable to list directory');
    } finally {
      setBrowseLoading(false);
    }
  }, []);

  if (!newSessionModalOpen) return null;

  const folderName = selectedCwd.trim().split('/').filter(Boolean).pop() || selectedCwd.trim() || 'Workspace';

  const toggleMountSkill = (name: string) => {
    setSelectedMountSkills((prev) =>
      prev.includes(name) ? prev.filter((item) => item !== name) : [...prev, name],
    );
  };

  const handleChooseNative = async () => {
    setPickingNative(true);
    try {
      const res = await api.pickWorkspaceFolder(selectedCwd);
      if (res.ok && res.path) {
        setSelectedCwd(res.path);
        setBrowseOpen(false);
      } else if (!res.cancelled) {
        setBrowseOpen(true);
        void loadBrowse(selectedCwd);
      }
    } catch {
      setBrowseOpen(true);
      void loadBrowse(selectedCwd);
    } finally {
      setPickingNative(false);
    }
  };

  const handleToggleBrowse = () => {
    const next = !browseOpen;
    setBrowseOpen(next);
    if (next) {
      void loadBrowse(selectedCwd || undefined);
    }
  };

  const handleCreate = async (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    const finalCwd = selectedCwd.trim();
    if (!finalCwd) {
      pushToast('error', 'Please select a project directory first');
      return;
    }
    setCreating(true);
    try {
      const created = await createNewSession({
        title: title.trim() || `${folderName} Session`,
        cwd: finalCwd,
        engine,
        mode,
        mount_skills: selectedMountSkills,
        mount_mode: mountMode,
      });
      if (created) {
        setNewSessionModalOpen(false);
        const mountedSuffix =
          selectedMountSkills.length > 0 ? ` (${selectedMountSkills.length} skill(s) mounted)` : '';
        pushToast('success', `Started session in ${folderName}${mountedSuffix}`);
      }
    } finally {
      setCreating(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/65 p-4 backdrop-blur-sm"
      onClick={() => setNewSessionModalOpen(false)}
    >
      <form
        onSubmit={(e) => void handleCreate(e)}
        onClick={(e) => e.stopPropagation()}
        className="ml-card flex max-h-[88vh] w-full max-w-2xl flex-col overflow-hidden rounded-2xl border shadow-2xl"
      >
        {/* Header */}
        <div className="flex items-center justify-between border-b px-5 py-3.5">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-xl ml-accent-soft">
              <Sparkles className="h-4 w-4" />
            </div>
            <div>
              <h2 className="text-sm font-semibold">New Session</h2>
              <p className="text-[11px] opacity-60">
                Choose the project directory and optionally mount skills into <code className="font-mono">.agents/skills/</code>
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={() => setNewSessionModalOpen(false)}
            className="rounded-lg p-1.5 opacity-60 hover:opacity-100 ml-subtle"
            title="Close"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-5 space-y-4">
          {/* Project Directory Section */}
          <div className="space-y-2">
            <div className="flex items-center justify-between gap-2">
              <label className="text-xs font-semibold flex items-center gap-1.5">
                <FolderOpen className="h-3.5 w-3.5" style={{ color: 'var(--ml-accent-fg)' }} />
                Project Directory
                <span className="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[10px] font-normal opacity-65 ml-subtle">
                  <Lock className="h-2.5 w-2.5" />
                  Locked after creation
                </span>
              </label>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => void handleChooseNative()}
                  disabled={pickingNative}
                  className="flex items-center gap-1.5 rounded-lg px-2.5 py-1 text-[11px] font-semibold text-white shadow-sm hover:opacity-95 disabled:opacity-50"
                  style={{ background: 'var(--ml-user-bubble)' }}
                >
                  {pickingNative ? (
                    <Loader2 className="h-3 w-3 animate-spin" />
                  ) : (
                    <FolderPlus className="h-3 w-3" />
                  )}
                  <span>Choose Folder...</span>
                </button>
                <button
                  type="button"
                  onClick={handleToggleBrowse}
                  className={`flex items-center gap-1 rounded-lg border px-2.5 py-1 text-[11px] font-medium transition-colors ${
                    browseOpen ? 'ml-accent-soft' : 'ml-subtle opacity-80 hover:opacity-100'
                  }`}
                >
                  <FolderSearch className="h-3 w-3" />
                  <span>{browseOpen ? 'Hide Browser' : 'Browse'}</span>
                </button>
              </div>
            </div>

            <input
              value={selectedCwd}
              onChange={(e) => setSelectedCwd(e.target.value)}
              placeholder="/path/to/your/project"
              className="w-full rounded-xl border px-3 py-2 font-mono text-xs outline-none ml-subtle focus:ring-1"
              required
            />

            {/* Optional Embedded Folder Browser */}
            {browseOpen && (
              <div className="rounded-xl border overflow-hidden ml-subtle">
                <div className="flex items-center justify-between gap-2 border-b px-2.5 py-1.5 text-[11px]">
                  <div className="flex items-center gap-1.5 min-w-0">
                    <button
                      type="button"
                      disabled={!browseData?.parent || browseLoading}
                      onClick={() => browseData?.parent && void loadBrowse(browseData.parent)}
                      className="rounded p-1 hover:bg-black/5 dark:hover:bg-white/5 disabled:opacity-30"
                      title="Parent folder"
                    >
                      <ArrowUp className="h-3.5 w-3.5" />
                    </button>
                    <span className="truncate font-mono opacity-75">{browseData?.path || selectedCwd}</span>
                  </div>
                  {browseData?.is_git_repo && (
                    <span className="shrink-0 rounded bg-emerald-500/15 px-1.5 py-0.5 font-mono text-[9px] font-semibold text-emerald-500">
                      git
                    </span>
                  )}
                </div>

                {browseData?.bookmarks && (
                  <div className="flex flex-wrap gap-1 border-b px-2.5 py-1.5">
                    {browseData.bookmarks.map((b) => (
                      <button
                        key={b.path}
                        type="button"
                        onClick={() => void loadBrowse(b.path)}
                        className="rounded-md border px-2 py-0.5 text-[10px] font-medium ml-card hover:opacity-90"
                      >
                        {b.label}
                      </button>
                    ))}
                  </div>
                )}

                <div className="max-h-40 overflow-y-auto p-1.5">
                  {browseError && <div className="p-2 text-xs text-rose-400">{browseError}</div>}
                  {browseLoading ? (
                    <div className="flex items-center justify-center gap-1.5 py-5 text-xs opacity-60">
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      <span>Loading folders...</span>
                    </div>
                  ) : browseData && browseData.directories.length === 0 ? (
                    <div className="py-4 text-center text-[11px] opacity-55">
                      No subfolders — click "Start Session" to use this directory.
                    </div>
                  ) : (
                    <div className="grid grid-cols-2 gap-1">
                      {(browseData?.directories || []).map((d) => (
                        <button
                          key={d.path}
                          type="button"
                          onClick={() => void loadBrowse(d.path)}
                          className="flex items-center justify-between gap-1.5 rounded-lg px-2 py-1.5 text-left text-xs hover:bg-black/5 dark:hover:bg-white/5"
                        >
                          <span className="flex items-center gap-1.5 min-w-0">
                            {d.is_git_repo ? (
                              <FolderGit2 className="h-3.5 w-3.5 shrink-0" style={{ color: 'var(--ml-accent-fg)' }} />
                            ) : (
                              <Folder className="h-3.5 w-3.5 shrink-0 opacity-65" />
                            )}
                            <span className="truncate">{d.name}</span>
                          </span>
                          {d.is_git_repo && (
                            <span className="text-[9px] font-mono text-emerald-500">git</span>
                          )}
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            )}

            {/* Recent Project Workspaces */}
            {recentWorkspaces.length > 0 && (
              <div className="pt-1">
                <div className="mb-1.5 flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wider opacity-55">
                  <Clock className="h-3 w-3" />
                  Recent Project Directories
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-1.5">
                  {recentWorkspaces.slice(0, 6).map((rp) => {
                    const name = rp.split('/').filter(Boolean).pop() || rp;
                    const active = selectedCwd.trim() === rp;
                    return (
                      <button
                        key={rp}
                        type="button"
                        onClick={() => setSelectedCwd(rp)}
                        title={rp}
                        className={`flex items-center justify-between gap-2 rounded-xl border px-2.5 py-1.5 text-left transition-colors ${
                          active ? 'ml-accent-soft' : 'ml-subtle hover:opacity-95'
                        }`}
                      >
                        <div className="min-w-0">
                          <div className="truncate text-xs font-medium">{name}</div>
                          <div className="truncate font-mono text-[10px] opacity-55">{rp}</div>
                        </div>
                        {active && <Check className="h-3.5 w-3.5 shrink-0" />}
                      </button>
                    );
                  })}
                </div>
              </div>
            )}
          </div>

          {/* Skills Selection & Mounting (Codex Standard) */}
          <div className="space-y-2 rounded-xl border p-3 ml-subtle">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-1.5">
                <Sparkles className="h-3.5 w-3.5 text-emerald-500" />
                <span className="text-xs font-semibold">Skills for this Project</span>
                {skillsLoading && <Loader2 className="h-3 w-3 animate-spin opacity-60" />}
              </div>
              <div className="flex items-center gap-1 rounded-lg border p-0.5 text-[10px] ml-card">
                <button
                  type="button"
                  onClick={() => setMountMode('symlink')}
                  className={`flex items-center gap-1 rounded px-1.5 py-0.5 font-medium ${
                    mountMode === 'symlink' ? 'ml-accent-soft' : 'opacity-65 hover:opacity-100'
                  }`}
                >
                  <Link2 className="h-2.5 w-2.5" />
                  Symlink
                </button>
                <button
                  type="button"
                  onClick={() => setMountMode('copy')}
                  className={`flex items-center gap-1 rounded px-1.5 py-0.5 font-medium ${
                    mountMode === 'copy' ? 'ml-accent-soft' : 'opacity-65 hover:opacity-100'
                  }`}
                >
                  <Copy className="h-2.5 w-2.5" />
                  Copy
                </button>
              </div>
            </div>

            <p className="text-[11px] opacity-65 leading-relaxed">
              Only skills in this project (<code className="font-mono">.agents/skills/</code>) and explicit user-global
              directories are injected into the agent. Select library skills below to mount them into{' '}
              <span className="font-mono">{folderName}</span>.
            </p>

            {/* Already active badges */}
            {(workspaceSkills.length > 0 || userGlobalSkills.length > 0) && (
              <div className="flex flex-wrap gap-1.5">
                {workspaceSkills.map((s) => (
                  <span
                    key={`ws_${s.name}`}
                    className="inline-flex items-center gap-1 rounded-md border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 font-mono text-[10px] text-emerald-500"
                    title={s.description}
                  >
                    <Check className="h-2.5 w-2.5" />
                    {s.name}
                    <span className="opacity-70">({s.mount_type || 'local'})</span>
                  </span>
                ))}
                {userGlobalSkills.map((s) => (
                  <span
                    key={`glb_${s.name}`}
                    className="inline-flex items-center gap-1 rounded-md border border-sky-500/30 bg-sky-500/10 px-2 py-0.5 font-mono text-[10px] text-sky-400"
                    title={`User global skill (${s.source_dir || s.source}): ${s.description}`}
                  >
                    <Globe className="h-2.5 w-2.5" />
                    {s.name}
                  </span>
                ))}
              </div>
            )}

            {/* Library Skill Picker */}
            <div className="space-y-1.5 pt-1">
              <div className="flex items-center gap-2">
                <div className="relative flex-1">
                  <Search className="pointer-events-none absolute left-2.5 top-2 h-3 w-3 opacity-45" />
                  <input
                    value={skillQuery}
                    onChange={(e) => setSkillQuery(e.target.value)}
                    placeholder="Filter skill library to mount into this project..."
                    className="w-full rounded-lg border py-1 pl-7 pr-2.5 text-[11px] outline-none ml-card"
                  />
                </div>
                {selectedMountSkills.length > 0 && (
                  <button
                    type="button"
                    onClick={() => setSelectedMountSkills([])}
                    className="text-[10px] font-medium opacity-70 hover:opacity-100 hover:underline shrink-0"
                  >
                    Clear ({selectedMountSkills.length})
                  </button>
                )}
              </div>

              <div className="max-h-36 overflow-y-auto rounded-lg border ml-card p-1.5 space-y-1">
                {librarySkills.length === 0 ? (
                  <div className="py-3 text-center text-[11px] opacity-55">
                    {skillQuery ? 'No matching library skills.' : 'No additional library skills available.'}
                  </div>
                ) : (
                  librarySkills.map((sk) => {
                    const checked = selectedMountSkills.includes(sk.name);
                    return (
                      <button
                        key={`lib_${sk.source}_${sk.name}`}
                        type="button"
                        onClick={() => toggleMountSkill(sk.name)}
                        className={`flex w-full items-center justify-between gap-2 rounded-lg px-2 py-1.5 text-left transition-colors ${
                          checked ? 'ml-accent-soft' : 'hover:bg-black/5 dark:hover:bg-white/5'
                        }`}
                      >
                        <div className="flex items-center gap-2 min-w-0">
                          <span
                            className={`flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded border ${
                              checked
                                ? 'border-emerald-500 bg-emerald-500 text-white'
                                : 'border-slate-500/40'
                            }`}
                          >
                            {checked && <Check className="h-2.5 w-2.5" />}
                          </span>
                          <div className="min-w-0">
                            <div className="flex items-center gap-1.5">
                              <span className="font-mono text-[11px] font-semibold truncate">{sk.name}</span>
                              <span className="rounded px-1 py-0.2 text-[9px] opacity-60 ml-subtle">
                                {sk.source}
                              </span>
                            </div>
                            <div className="truncate text-[10px] opacity-60">{sk.description}</div>
                          </div>
                        </div>
                      </button>
                    );
                  })
                )}
              </div>
            </div>
          </div>

          {/* Optional Session Title */}
          <div className="space-y-1.5">
            <label className="text-xs font-semibold">Session Title (Optional)</label>
            <input
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder={`${folderName} Session`}
              className="w-full rounded-xl border px-3 py-2 text-xs outline-none ml-subtle focus:ring-1"
            />
          </div>

          {/* Runtime Engine & Permission Mode */}
          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1.5">
              <label className="flex items-center gap-1.5 text-xs font-semibold">
                <Cpu className="h-3.5 w-3.5 opacity-70" />
                Runtime Engine
              </label>
              <select
                value={engine}
                onChange={(e) => setEngine(e.target.value as EngineKind)}
                className="w-full rounded-xl border px-3 py-2 text-xs outline-none ml-subtle"
              >
                <option value="deepagents">DeepAgents (Recommended)</option>
                <option value="native">Native Async</option>
              </select>
            </div>
            <div className="space-y-1.5">
              <label className="flex items-center gap-1.5 text-xs font-semibold">
                <Shield className="h-3.5 w-3.5 opacity-70" />
                Permission Mode
              </label>
              <select
                value={mode}
                onChange={(e) => setMode(e.target.value as PermissionMode)}
                className="w-full rounded-xl border px-3 py-2 text-xs outline-none ml-subtle"
              >
                <option value="accept-edits">Accept Edits (Default)</option>
                <option value="plan">Plan (Read-only)</option>
                <option value="auto">Auto (Full Access)</option>
              </select>
            </div>
          </div>
        </div>

        {/* Footer */}
        <div className="flex items-center justify-between gap-3 border-t px-5 py-3 ml-subtle">
          <div className="truncate font-mono text-[11px] opacity-65" title={selectedCwd}>
            {folderName}
            {selectedMountSkills.length > 0 ? ` · +${selectedMountSkills.length} skill(s)` : ''}
          </div>
          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={() => setNewSessionModalOpen(false)}
              className="rounded-xl border px-3.5 py-1.5 text-xs font-medium ml-card hover:opacity-90"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={creating || !selectedCwd.trim()}
              className="flex items-center gap-1.5 rounded-xl px-4 py-1.5 text-xs font-semibold text-white shadow-sm hover:opacity-95 disabled:opacity-45"
              style={{ background: 'var(--ml-user-bubble)' }}
            >
              {creating ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />}
              <span>Start Session</span>
            </button>
          </div>
        </div>
      </form>
    </div>
  );
};
