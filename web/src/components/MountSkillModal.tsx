import React, { useMemo, useState } from 'react';
import {
  Check,
  Copy,
  FolderOpen,
  Globe,
  Link2,
  Loader2,
  Search,
  Sparkles,
  Trash2,
  X,
} from 'lucide-react';
import { api } from '../lib/api';
import { useApp } from '../lib/store';
import type { SkillDTO } from '../lib/types';

interface MountSkillModalProps {
  open: boolean;
  onClose: () => void;
}

export const MountSkillModal: React.FC<MountSkillModalProps> = ({ open, onClose }) => {
  const { activeSession, cwd, skills, refreshSkills, refreshSessionFiles, pushToast } = useApp();
  const targetCwd = activeSession?.cwd || cwd;
  const folderName = targetCwd.split('/').filter(Boolean).pop() || targetCwd;

  const [query, setQuery] = useState('');
  const [mountMode, setMountMode] = useState<'symlink' | 'copy'>('symlink');
  const [busyName, setBusyName] = useState<string | null>(null);

  const { workspaceSkills, userGlobalSkills, librarySkills } = useMemo(() => {
    const q = query.trim().toLowerCase();
    const match = (s: SkillDTO) =>
      !q ||
      s.name.toLowerCase().includes(q) ||
      s.description.toLowerCase().includes(q) ||
      s.category.toLowerCase().includes(q) ||
      s.source.toLowerCase().includes(q);
    const ws = skills.filter((s) => s.in_workspace && match(s));
    const glb = skills.filter((s) => !s.in_workspace && s.active_in_session && match(s));
    const lib = skills.filter((s) => !s.in_workspace && !s.active_in_session && match(s));
    return { workspaceSkills: ws, userGlobalSkills: glb, librarySkills: lib };
  }, [skills, query]);

  if (!open) return null;

  const handleMount = async (skillName: string) => {
    setBusyName(skillName);
    try {
      const res = await api.mountSkill(skillName, targetCwd, mountMode);
      await refreshSkills(targetCwd);
      void refreshSessionFiles();
      pushToast(
        'success',
        `Mounted "${skillName}" into ${folderName}/.agents/skills (${res.mode})`,
      );
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : `Failed to mount ${skillName}`);
    } finally {
      setBusyName(null);
    }
  };

  const handleUnmount = async (skillName: string) => {
    setBusyName(skillName);
    try {
      await api.unmountSkill(skillName, targetCwd);
      await refreshSkills(targetCwd);
      void refreshSessionFiles();
      pushToast('info', `Unmounted "${skillName}" from ${folderName}/.agents/skills`);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : `Failed to unmount ${skillName}`);
    } finally {
      setBusyName(null);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/65 p-4 backdrop-blur-sm"
      onClick={onClose}
    >
      <div
        onClick={(e) => e.stopPropagation()}
        className="ml-card flex h-[82vh] max-h-[700px] w-full max-w-2xl flex-col overflow-hidden rounded-2xl border shadow-2xl"
      >
        {/* Header */}
        <div className="flex items-center justify-between border-b px-5 py-3.5">
          <div className="flex items-center gap-2.5 min-w-0">
            <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ml-accent-soft">
              <Sparkles className="h-4 w-4" />
            </div>
            <div className="min-w-0">
              <h2 className="text-sm font-semibold">Project Skills & Skill Library</h2>
              <div className="flex items-center gap-1.5 text-[11px] opacity-60 truncate">
                <FolderOpen className="h-3 w-3 shrink-0" />
                <span className="truncate font-mono" title={targetCwd}>
                  {targetCwd}/.agents/skills/
                </span>
              </div>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg p-1.5 opacity-60 hover:opacity-100 ml-subtle"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Search + Mount Mode Switch */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-b px-5 py-2.5 ml-subtle">
          <div className="relative flex-1 min-w-[200px]">
            <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 opacity-45" />
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search skills in workspace or library..."
              className="w-full rounded-lg border py-1.5 pl-8 pr-3 text-xs outline-none ml-card"
            />
          </div>

          <div className="flex items-center gap-1 rounded-lg border p-0.5 text-[11px] ml-card">
            <button
              type="button"
              onClick={() => setMountMode('symlink')}
              title="Link to library without duplicating files (Codex recommended)"
              className={`flex items-center gap-1 rounded-md px-2 py-1 font-medium transition-colors ${
                mountMode === 'symlink' ? 'ml-accent-soft' : 'opacity-65 hover:opacity-100'
              }`}
            >
              <Link2 className="h-3 w-3" />
              Symlink
            </button>
            <button
              type="button"
              onClick={() => setMountMode('copy')}
              title="Copy standalone snapshot into .agents/skills"
              className={`flex items-center gap-1 rounded-md px-2 py-1 font-medium transition-colors ${
                mountMode === 'copy' ? 'ml-accent-soft' : 'opacity-65 hover:opacity-100'
              }`}
            >
              <Copy className="h-3 w-3" />
              Copy
            </button>
          </div>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-5 space-y-5">
          {/* 1. Active Workspace Skills */}
          <div>
            <div className="mb-2 flex items-center justify-between">
              <span className="text-[11px] font-semibold uppercase tracking-wider text-emerald-500">
                Active in Project Workspace ({workspaceSkills.length})
              </span>
              <span className="font-mono text-[10px] opacity-50">Codex Standard · Injected First</span>
            </div>
            {workspaceSkills.length === 0 ? (
              <div className="rounded-xl border border-dashed px-4 py-4 text-center text-xs opacity-60 ml-subtle">
                No project-scoped skills in <span className="font-mono">{folderName}</span> yet. Mount any skill from
                the library below to activate it for this project.
              </div>
            ) : (
              <div className="space-y-1.5">
                {workspaceSkills.map((sk) => (
                  <div
                    key={`ws_${sk.name}`}
                    className="flex items-center justify-between gap-3 rounded-xl border border-emerald-500/25 px-3 py-2 ml-subtle"
                  >
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <Check className="h-3.5 w-3.5 text-emerald-500 shrink-0" />
                        <span className="font-mono text-xs font-semibold truncate">{sk.name}</span>
                        <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 font-mono text-[9px] font-semibold text-emerald-500">
                          {sk.mount_type || 'local'}
                        </span>
                      </div>
                      <div className="mt-0.5 truncate text-[11px] opacity-65">{sk.description}</div>
                    </div>
                    {sk.mounted_in_workspace && (
                      <button
                        type="button"
                        disabled={busyName === sk.name}
                        onClick={() => void handleUnmount(sk.name)}
                        className="flex items-center gap-1 rounded-lg border border-rose-500/30 bg-rose-500/10 px-2.5 py-1 text-[11px] font-medium text-rose-400 hover:bg-rose-500/20 disabled:opacity-40 shrink-0"
                      >
                        {busyName === sk.name ? (
                          <Loader2 className="h-3 w-3 animate-spin" />
                        ) : (
                          <Trash2 className="h-3 w-3" />
                        )}
                        Unmount
                      </button>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* 2. User Global Skills (explicitly installed in ~/.agents/skills, ~/.codex/skills, ~/.moonlight/skills) */}
          {userGlobalSkills.length > 0 && (
            <div>
              <div className="mb-2 flex items-center justify-between">
                <span className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-sky-400">
                  <Globe className="h-3 w-3" />
                  User Global Skills ({userGlobalSkills.length})
                </span>
                <span className="font-mono text-[10px] opacity-50">Active across projects</span>
              </div>
              <div className="space-y-1.5">
                {userGlobalSkills.map((sk) => (
                  <div
                    key={`glb_${sk.source}_${sk.name}`}
                    className="flex items-center justify-between gap-3 rounded-xl border border-sky-500/20 px-3 py-2 ml-subtle"
                  >
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <Globe className="h-3 w-3 text-sky-400 shrink-0" />
                        <span className="font-mono text-xs font-semibold truncate">{sk.name}</span>
                        <span className="rounded bg-sky-500/15 px-1.5 py-0.5 font-mono text-[9px] text-sky-400">
                          {sk.source_dir || sk.source}
                        </span>
                      </div>
                      <div className="mt-0.5 truncate text-[11px] opacity-65">{sk.description}</div>
                    </div>
                    <button
                      type="button"
                      disabled={busyName === sk.name}
                      onClick={() => void handleMount(sk.name)}
                      title="Pin a local override in this project's .agents/skills"
                      className="flex items-center gap-1 rounded-lg border px-2.5 py-1 text-[11px] font-medium ml-card hover:opacity-90 disabled:opacity-45 shrink-0"
                    >
                      {busyName === sk.name ? (
                        <Loader2 className="h-3 w-3 animate-spin" />
                      ) : (
                        <Link2 className="h-3 w-3" />
                      )}
                      Pin to Project
                    </button>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* 3. Available Library Skills (NOT active until mounted) */}
          <div>
            <div className="mb-2 flex items-center justify-between">
              <span className="text-[11px] font-semibold uppercase tracking-wider opacity-60">
                Skill Library — Not Active Until Mounted ({librarySkills.length})
              </span>
              <span className="font-mono text-[10px] opacity-45">research-cli · deep-mind</span>
            </div>
            {librarySkills.length === 0 ? (
              <div className="rounded-xl border border-dashed px-4 py-6 text-center text-xs opacity-60 ml-subtle">
                No matching unmounted skills in the library.
              </div>
            ) : (
              <div className="space-y-1.5">
                {librarySkills.map((sk) => (
                  <div
                    key={`lib_${sk.source}_${sk.name}`}
                    className="flex items-center justify-between gap-3 rounded-xl border px-3 py-2.5 ml-card"
                  >
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span
                          className={`h-1.5 w-1.5 rounded-full ${sk.ready ? 'bg-emerald-500' : 'bg-amber-500'}`}
                        />
                        <span className="font-mono text-xs font-semibold">{sk.name}</span>
                        <span className="rounded px-1.5 py-0.5 text-[9px] ml-accent-soft">
                          {sk.category}
                        </span>
                        <span className="rounded px-1.5 py-0.5 font-mono text-[9px] opacity-65 ml-subtle">
                          {sk.source}
                        </span>
                      </div>
                      <div className="mt-0.5 line-clamp-2 text-[11px] opacity-65">{sk.description}</div>
                    </div>
                    <button
                      type="button"
                      disabled={busyName === sk.name}
                      onClick={() => void handleMount(sk.name)}
                      className="flex items-center gap-1 rounded-lg px-3 py-1.5 text-[11px] font-semibold text-white shadow-sm hover:opacity-95 disabled:opacity-45 shrink-0"
                      style={{ background: 'var(--ml-user-bubble)' }}
                    >
                      {busyName === sk.name ? (
                        <Loader2 className="h-3 w-3 animate-spin" />
                      ) : mountMode === 'symlink' ? (
                        <Link2 className="h-3 w-3" />
                      ) : (
                        <Copy className="h-3 w-3" />
                      )}
                      Mount
                    </button>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
};
