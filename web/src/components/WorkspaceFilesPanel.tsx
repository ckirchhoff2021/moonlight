import React, { useCallback, useEffect, useMemo, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import rehypeKatex from 'rehype-katex';
import rehypeRaw from 'rehype-raw';
import rehypeSanitize, { defaultSchema } from 'rehype-sanitize';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';
import {
  AtSign,
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  ExternalLink,
  Eye,
  EyeOff,
  File,
  FileAudio,
  FileCode2,
  FileDiff,
  FileJson,
  FileText,
  FileVideo,
  Folder,
  FolderGit2,
  FolderOpen,
  Image as ImageIcon,
  Loader2,
  Lock,
  Maximize2,
  Plus,
  RefreshCw,
  Search,
  X,
} from 'lucide-react';
import { api } from '../lib/api';
import { useApp } from '../lib/store';
import type { WorkspaceFilePreviewResp, WorkspaceTreeEntry } from '../lib/types';
import { HighlightedCode } from './CodeHighlighter';
import { DiffViewer } from './DiffViewer';
import { stripYamlFrontmatter } from './KBMarkdownView';

const WORKSPACE_MD_SANITIZE_SCHEMA = {
  ...defaultSchema,
  attributes: {
    ...defaultSchema.attributes,
    code: [...(defaultSchema.attributes?.code || []), 'className'],
    span: [...(defaultSchema.attributes?.span || []), 'className'],
    div: [...(defaultSchema.attributes?.div || []), 'className'],
  },
};

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function getFileIcon(entry: WorkspaceTreeEntry, expanded?: boolean): React.FC<{ className?: string }> {
  if (entry.is_dir) return expanded ? FolderOpen : Folder;
  const ext = entry.ext.toLowerCase();
  if (['.png', '.jpg', '.jpeg', '.webp', '.gif', '.svg', '.bmp', '.ico'].includes(ext)) return ImageIcon;
  if (['.wav', '.mp3', '.m4a', '.ogg', '.flac', '.opus'].includes(ext)) return FileAudio;
  if (['.mp4', '.webm', '.mov', '.mkv'].includes(ext)) return FileVideo;
  if (['.json', '.jsonl', '.toml', '.yaml', '.yml'].includes(ext)) return FileJson;
  if (['.md', '.markdown', '.mdx', '.txt', '.pdf', '.log'].includes(ext)) return FileText;
  if (
    [
      '.py',
      '.ts',
      '.tsx',
      '.js',
      '.jsx',
      '.swift',
      '.rs',
      '.go',
      '.java',
      '.c',
      '.cpp',
      '.h',
      '.css',
      '.html',
      '.sh',
      '.zsh',
      '.sql',
    ].includes(ext)
  ) {
    return FileCode2;
  }
  return File;
}

function gitBadgeClass(status: string | null): string {
  if (status === 'A' || status === '?') return 'bg-emerald-500/15 text-emerald-500';
  if (status === 'D') return 'bg-rose-500/15 text-rose-500';
  return 'bg-amber-500/15 text-amber-500';
}

const CodeLinesView: React.FC<{ content: string; language?: string | null; expanded?: boolean }> = ({
  content,
  language,
  expanded = false,
}) => {
  const lines = useMemo(() => content.split('\n'), [content]);
  if (language && content.length <= 60_000) {
    return (
      <div className={`overflow-auto text-[11px] leading-5 ${expanded ? 'h-full' : 'max-h-64'}`}>
        <HighlightedCode code={content} lang={language} className="text-[11px] leading-5" />
      </div>
    );
  }
  return (
    <div
      className={`overflow-auto font-mono text-[11px] leading-5 ${
        expanded ? 'h-full' : 'max-h-64'
      }`}
    >
      <table className="w-full border-collapse">
        <tbody>
          {lines.map((line, idx) => (
            <tr key={idx} className="hover:bg-black/5 dark:hover:bg-white/5">
              <td className="select-none pr-3 pl-2.5 text-right align-top opacity-35 w-10 tabular-nums">
                {idx + 1}
              </td>
              <td className="pr-3 whitespace-pre break-normal">{line || ' '}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
};

interface FilePreviewSurfaceProps {
  preview: WorkspaceFilePreviewResp;
  expanded?: boolean;
  onExpand?: () => void;
  onClose: () => void;
  onMention: (relPath: string) => void;
}

const FilePreviewSurface: React.FC<FilePreviewSurfaceProps> = ({
  preview,
  expanded = false,
  onExpand,
  onClose,
  onMention,
}) => {
  const [showRawMd, setShowRawMd] = useState(false);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    setShowRawMd(false);
    setCopied(false);
  }, [preview.rel_path]);

  const handleCopy = async () => {
    if (preview.content) {
      await navigator.clipboard.writeText(preview.content);
    } else {
      await navigator.clipboard.writeText(`${preview.cwd}/${preview.rel_path}`);
    }
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1600);
  };

  return (
    <div
      className={`ml-card flex flex-col overflow-hidden border ${
        expanded ? 'h-[84vh] w-full max-w-5xl rounded-2xl shadow-2xl' : 'rounded-xl'
      }`}
    >
      {/* Preview Header */}
      <div className="flex items-center justify-between gap-2 border-b px-2.5 py-2 ml-subtle">
        <div className="min-w-0">
          <div className="flex items-center gap-1.5">
            <span className="truncate text-xs font-semibold">{preview.name}</span>
            {preview.language && (
              <span className="shrink-0 rounded px-1.5 py-0.5 font-mono text-[9px] uppercase ml-accent-soft">
                {preview.language}
              </span>
            )}
          </div>
          <div className="truncate font-mono text-[10px] opacity-55" title={preview.rel_path}>
            {preview.rel_path} · {formatBytes(preview.size_bytes)}
            {preview.line_count > 0 ? ` · ${preview.line_count} lines` : ''}
          </div>
        </div>

        <div className="flex items-center gap-0.5 shrink-0">
          {preview.kind === 'markdown' && (
            <button
              type="button"
              onClick={() => setShowRawMd((v) => !v)}
              className="rounded-md px-1.5 py-1 text-[10px] font-medium opacity-75 hover:opacity-100 hover:bg-black/5 dark:hover:bg-white/5"
              title="Toggle rendered / raw Markdown"
            >
              {showRawMd ? 'Preview' : 'Raw'}
            </button>
          )}
          <button
            type="button"
            onClick={() => onMention(preview.rel_path)}
            title="Reference file in chat (@path)"
            className="rounded-md p-1 opacity-70 hover:opacity-100 hover:bg-black/5 dark:hover:bg-white/5"
          >
            <AtSign className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            onClick={() => void handleCopy()}
            title={preview.content ? 'Copy file content' : 'Copy file path'}
            className="rounded-md p-1 opacity-70 hover:opacity-100 hover:bg-black/5 dark:hover:bg-white/5"
          >
            {copied ? <Check className="h-3.5 w-3.5 text-emerald-500" /> : <Copy className="h-3.5 w-3.5" />}
          </button>
          {preview.preview_url && (
            <a
              href={preview.preview_url}
              target="_blank"
              rel="noreferrer"
              title="Open raw file"
              className="rounded-md p-1 opacity-70 hover:opacity-100 hover:bg-black/5 dark:hover:bg-white/5"
            >
              <ExternalLink className="h-3.5 w-3.5" />
            </a>
          )}
          {!expanded && onExpand && (
            <button
              type="button"
              onClick={onExpand}
              title="Expand file preview"
              className="rounded-md p-1 opacity-70 hover:opacity-100 hover:bg-black/5 dark:hover:bg-white/5"
            >
              <Maximize2 className="h-3.5 w-3.5" />
            </button>
          )}
          <button
            type="button"
            onClick={onClose}
            title="Close preview"
            className="rounded-md p-1 opacity-70 hover:opacity-100 hover:bg-black/5 dark:hover:bg-white/5"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {preview.truncated && (
        <div className="border-b bg-amber-500/10 px-3 py-1 text-[10px] text-amber-500">
          Preview truncated to first 512 KB of {formatBytes(preview.size_bytes)}.
        </div>
      )}

      {/* Preview Body */}
      <div className={`min-h-0 flex-1 overflow-auto ${expanded ? '' : 'max-h-72'}`}>
        {preview.kind === 'image' && preview.preview_url && (
          <div className="flex items-center justify-center p-3">
            <img
              src={preview.preview_url}
              alt={preview.name}
              onClick={onExpand}
              className={`rounded-lg object-contain bg-black/15 ${
                expanded ? 'max-h-[72vh] max-w-full' : 'max-h-52 w-full cursor-zoom-in'
              }`}
            />
          </div>
        )}

        {preview.kind === 'audio' && preview.preview_url && (
          <div className="p-3">
            <audio controls preload="metadata" src={preview.preview_url} className="w-full h-9" />
          </div>
        )}

        {preview.kind === 'video' && preview.preview_url && (
          <div className="p-2.5">
            <video
              controls
              preload="metadata"
              src={preview.preview_url}
              className={`w-full rounded-lg bg-black ${expanded ? 'max-h-[72vh]' : 'max-h-52'}`}
            />
          </div>
        )}

        {preview.kind === 'pdf' && preview.preview_url && (
          <div className={expanded ? 'h-full' : 'p-3 text-center space-y-2'}>
            {expanded ? (
              <iframe src={preview.preview_url} title={preview.name} className="h-full w-full border-0" />
            ) : (
              <>
                <div className="text-xs opacity-70">PDF Document ({formatBytes(preview.size_bytes)})</div>
                <div className="flex items-center justify-center gap-2">
                  {onExpand && (
                    <button
                      type="button"
                      onClick={onExpand}
                      className="rounded-lg px-2.5 py-1 text-[11px] font-medium text-white"
                      style={{ background: 'var(--ml-user-bubble)' }}
                    >
                      Open Viewer
                    </button>
                  )}
                  <a
                    href={preview.preview_url}
                    target="_blank"
                    rel="noreferrer"
                    className="rounded-lg border px-2.5 py-1 text-[11px] font-medium ml-subtle"
                  >
                    Open Raw
                  </a>
                </div>
              </>
            )}
          </div>
        )}

        {preview.kind === 'markdown' && preview.content !== null && (
          showRawMd ? (
            <CodeLinesView content={preview.content} language="markdown" expanded={expanded} />
          ) : (
            <div className="prose prose-xs sm:prose-sm max-w-none dark:prose-invert p-3.5 prose-pre:rounded-xl">
              <ReactMarkdown
                remarkPlugins={[remarkGfm, remarkMath]}
                rehypePlugins={[rehypeRaw, [rehypeSanitize, WORKSPACE_MD_SANITIZE_SCHEMA], rehypeKatex]}
              >
                {stripYamlFrontmatter(preview.content)}
              </ReactMarkdown>
            </div>
          )
        )}

        {(preview.kind === 'code' || preview.kind === 'text') && preview.content !== null && (
          <CodeLinesView content={preview.content} language={preview.language} expanded={expanded} />
        )}

        {preview.kind === 'binary' && (
          <div className="p-6 text-center space-y-1.5">
            <File className="mx-auto h-6 w-6 opacity-40" />
            <div className="text-xs font-medium opacity-75">Binary File</div>
            <div className="text-[11px] opacity-55">
              {preview.mime_type} · {formatBytes(preview.size_bytes)} — inline text preview unavailable.
            </div>
          </div>
        )}
      </div>
    </div>
  );
};

export const WorkspaceFilesPanel: React.FC = () => {
  const {
    activeSession,
    cwd,
    sessionFiles,
    refreshSessionFiles,
    setWorkspacePickerOpen,
    openNewSessionModal,
    injectToChat,
    pushToast,
  } = useApp();

  const workspaceCwd = activeSession?.cwd || cwd;
  const folderName = workspaceCwd.split('/').filter(Boolean).pop() || workspaceCwd;

  const [subTab, setSubTab] = useState<'explorer' | 'changes'>('explorer');
  const [showHidden, setShowHidden] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');
  const [debouncedQuery, setDebouncedQuery] = useState('');
  const [rootEntries, setRootEntries] = useState<WorkspaceTreeEntry[]>([]);
  const [isGitRepo, setIsGitRepo] = useState(false);
  const [truncated, setTruncated] = useState(false);
  const [loadingRoot, setLoadingRoot] = useState(false);
  const [treeError, setTreeError] = useState<string | null>(null);

  const [expandedDirs, setExpandedDirs] = useState<Record<string, boolean>>({});
  const [dirChildren, setDirChildren] = useState<Record<string, WorkspaceTreeEntry[]>>({});
  const [loadingDirs, setLoadingDirs] = useState<Record<string, boolean>>({});

  const [selectedPath, setSelectedPath] = useState<string | null>(null);
  const [preview, setPreview] = useState<WorkspaceFilePreviewResp | null>(null);
  const [loadingPreview, setLoadingPreview] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [expandedModal, setExpandedModal] = useState(false);

  // Debounce filename filter query
  useEffect(() => {
    const t = window.setTimeout(() => setDebouncedQuery(searchQuery.trim()), 220);
    return () => window.clearTimeout(t);
  }, [searchQuery]);

  const loadRoot = useCallback(async () => {
    if (!workspaceCwd) return;
    setLoadingRoot(true);
    setTreeError(null);
    try {
      const res = await api.getWorkspaceTree(workspaceCwd, {
        relPath: '',
        showHidden,
        query: debouncedQuery,
      });
      setRootEntries(res.entries);
      setIsGitRepo(res.is_git_repo);
      setTruncated(res.truncated);
    } catch (err) {
      setTreeError(err instanceof Error ? err.message : 'Failed to load workspace files');
      setRootEntries([]);
    } finally {
      setLoadingRoot(false);
    }
  }, [workspaceCwd, showHidden, debouncedQuery]);

  // Reset tree state when switching workspace
  useEffect(() => {
    setExpandedDirs({});
    setDirChildren({});
    setSelectedPath(null);
    setPreview(null);
    setPreviewError(null);
    setExpandedModal(false);
  }, [workspaceCwd, showHidden]);

  useEffect(() => {
    void loadRoot();
  }, [loadRoot]);

  const toggleDir = async (relPath: string) => {
    const nextOpen = !expandedDirs[relPath];
    setExpandedDirs((prev) => ({ ...prev, [relPath]: nextOpen }));
    if (nextOpen && !dirChildren[relPath]) {
      setLoadingDirs((prev) => ({ ...prev, [relPath]: true }));
      try {
        const res = await api.getWorkspaceTree(workspaceCwd, { relPath, showHidden });
        setDirChildren((prev) => ({ ...prev, [relPath]: res.entries }));
      } catch (err) {
        pushToast('error', err instanceof Error ? err.message : 'Failed to expand folder');
      } finally {
        setLoadingDirs((prev) => ({ ...prev, [relPath]: false }));
      }
    }
  };

  const openFilePreview = async (relPath: string, openModalDirectly = false) => {
    setSelectedPath(relPath);
    setLoadingPreview(true);
    setPreviewError(null);
    try {
      const res = await api.getWorkspaceFile(workspaceCwd, relPath);
      setPreview(res);
      if (openModalDirectly) setExpandedModal(true);
    } catch (err) {
      setPreview(null);
      setPreviewError(err instanceof Error ? err.message : 'Failed to preview file');
    } finally {
      setLoadingPreview(false);
    }
  };

  const handleRefreshAll = () => {
    setDirChildren({});
    setExpandedDirs({});
    void loadRoot();
    void refreshSessionFiles();
  };

  const handleMention = (relPath: string) => {
    injectToChat(`@${relPath}`);
    pushToast('info', `Added @${relPath} to chat composer`);
  };

  const renderTreeNodes = (entries: WorkspaceTreeEntry[], depth = 0): React.ReactNode => {
    return entries.map((entry) => {
      const isExpanded = Boolean(expandedDirs[entry.rel_path]);
      const isSelected = selectedPath === entry.rel_path;
      const Icon = getFileIcon(entry, isExpanded);
      const isLoading = Boolean(loadingDirs[entry.rel_path]);
      const children = dirChildren[entry.rel_path] || [];

      return (
        <React.Fragment key={entry.rel_path}>
          <button
            type="button"
            onClick={() => {
              if (entry.is_dir) {
                void toggleDir(entry.rel_path);
              } else {
                void openFilePreview(entry.rel_path);
              }
            }}
            title={entry.rel_path}
            style={{ paddingLeft: `${8 + depth * 14}px` }}
            className={`group flex w-full items-center justify-between gap-1.5 rounded-lg pr-2 py-1 text-left text-xs transition-colors ${
              isSelected
                ? 'ml-accent-soft font-medium'
                : 'hover:bg-black/5 dark:hover:bg-white/5'
            }`}
          >
            <div className="flex items-center gap-1.5 min-w-0">
              {entry.is_dir ? (
                isLoading ? (
                  <Loader2 className="h-3 w-3 shrink-0 animate-spin opacity-55" />
                ) : isExpanded ? (
                  <ChevronDown className="h-3 w-3 shrink-0 opacity-55" />
                ) : (
                  <ChevronRight className="h-3 w-3 shrink-0 opacity-55" />
                )
              ) : (
                <span className="w-3 shrink-0" />
              )}
              <Icon
                className={`h-3.5 w-3.5 shrink-0 ${
                  entry.is_dir ? 'opacity-80' : 'opacity-65'
                }`}
              />
              <span className="truncate text-[11.5px]">
                {debouncedQuery ? entry.rel_path : entry.name}
              </span>
            </div>

            <div className="flex items-center gap-1 shrink-0">
              {!entry.is_dir && entry.size > 0 && (
                <span className="hidden group-hover:inline font-mono text-[9px] opacity-45">
                  {formatBytes(entry.size)}
                </span>
              )}
              {entry.git_status && (
                <span
                  className={`rounded px-1 py-0.2 font-mono text-[9px] font-semibold ${gitBadgeClass(
                    entry.git_status,
                  )}`}
                >
                  {entry.git_status}
                </span>
              )}
            </div>
          </button>

          {entry.is_dir && isExpanded && !debouncedQuery && children.length > 0 && (
            <div>{renderTreeNodes(children, depth + 1)}</div>
          )}
        </React.Fragment>
      );
    });
  };

  const changesCount = sessionFiles?.files.length || 0;

  return (
    <div className="flex flex-col space-y-2.5">
      {/* Sub-tab switch + Workspace controls */}
      <div className="flex items-center justify-between gap-1.5">
        <div className="ml-subtle inline-flex rounded-lg p-0.5 text-[11px]">
          <button
            type="button"
            onClick={() => setSubTab('explorer')}
            className={`rounded-md px-2.5 py-1 font-medium transition-all ${
              subTab === 'explorer' ? 'ml-card shadow-sm' : 'opacity-65 hover:opacity-100'
            }`}
            style={subTab === 'explorer' ? { color: 'var(--ml-accent-fg)' } : undefined}
          >
            Explorer
          </button>
          <button
            type="button"
            onClick={() => setSubTab('changes')}
            className={`rounded-md px-2.5 py-1 font-medium transition-all ${
              subTab === 'changes' ? 'ml-card shadow-sm' : 'opacity-65 hover:opacity-100'
            }`}
            style={subTab === 'changes' ? { color: 'var(--ml-accent-fg)' } : undefined}
          >
            Changes{changesCount > 0 ? ` ${changesCount}` : ''}
          </button>
        </div>

        <div className="flex items-center gap-0.5">
          {activeSession ? (
            <button
              type="button"
              onClick={() => openNewSessionModal()}
              title="Start a new session in another folder (current session workspace is locked)"
              className="rounded-md p-1 opacity-65 hover:opacity-100 ml-subtle"
            >
              <Plus className="h-3.5 w-3.5" />
            </button>
          ) : (
            <button
              type="button"
              onClick={() => setWorkspacePickerOpen(true)}
              title="Choose project workspace folder"
              className="rounded-md p-1 opacity-65 hover:opacity-100 ml-subtle"
            >
              <FolderOpen className="h-3.5 w-3.5" />
            </button>
          )}
          {subTab === 'explorer' && (
            <button
              type="button"
              onClick={() => setShowHidden((v) => !v)}
              title={showHidden ? 'Hide hidden files' : 'Show hidden & ignored files'}
              className={`rounded-md p-1 transition-colors ${
                showHidden ? 'ml-accent-soft' : 'opacity-65 hover:opacity-100 ml-subtle'
              }`}
            >
              {showHidden ? <Eye className="h-3.5 w-3.5" /> : <EyeOff className="h-3.5 w-3.5" />}
            </button>
          )}
          <button
            type="button"
            onClick={handleRefreshAll}
            title="Refresh workspace files"
            className="rounded-md p-1 opacity-65 hover:opacity-100 ml-subtle"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loadingRoot ? 'animate-spin' : ''}`} />
          </button>
        </div>
      </div>

      {/* Active Workspace Root Strip */}
      <div className="flex items-center justify-between gap-2 rounded-xl border px-2.5 py-1.5 ml-subtle">
        <div className="flex items-center gap-1.5 min-w-0">
          {isGitRepo ? (
            <FolderGit2 className="h-3.5 w-3.5 shrink-0" style={{ color: 'var(--ml-accent-fg)' }} />
          ) : (
            <Folder className="h-3.5 w-3.5 shrink-0 opacity-70" />
          )}
          <span className="truncate font-mono text-[11px] font-semibold" title={workspaceCwd}>
            {folderName}
          </span>
        </div>
        {activeSession ? (
          <span
            title="Workspace directory is locked for this session (Codex standard)"
            className="inline-flex shrink-0 items-center gap-1 rounded px-1.5 py-0.5 text-[9px] font-medium opacity-60 ml-card"
          >
            <Lock className="h-2.5 w-2.5" />
            Locked
          </span>
        ) : (
          <button
            type="button"
            onClick={() => setWorkspacePickerOpen(true)}
            className="shrink-0 text-[10px] font-medium hover:underline"
            style={{ color: 'var(--ml-accent-fg)' }}
          >
            Choose
          </button>
        )}
      </div>

      {subTab === 'explorer' ? (
        <>
          {/* Filter Input */}
          <div className="relative">
            <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 opacity-45" />
            <input
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Filter files in workspace..."
              className="w-full rounded-lg border py-1.5 pl-8 pr-7 text-xs outline-none ml-subtle"
            />
            {searchQuery && (
              <button
                type="button"
                onClick={() => setSearchQuery('')}
                className="absolute right-2 top-2 opacity-50 hover:opacity-100"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            )}
          </div>

          {/* Tree Container */}
          {treeError ? (
            <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-400">
              {treeError}
            </div>
          ) : loadingRoot && rootEntries.length === 0 ? (
            <div className="flex items-center justify-center gap-2 py-8 text-xs opacity-60">
              <Loader2 className="h-4 w-4 animate-spin" />
              <span>Loading workspace tree...</span>
            </div>
          ) : rootEntries.length === 0 ? (
            <div className="ml-subtle rounded-xl border border-dashed px-3 py-6 text-center text-xs opacity-60">
              {debouncedQuery ? `No files matching "${debouncedQuery}"` : 'This workspace folder is empty.'}
            </div>
          ) : (
            <div className="max-h-72 overflow-y-auto rounded-xl border p-1 ml-card space-y-0.5">
              {renderTreeNodes(rootEntries)}
              {truncated && (
                <div className="px-2 py-1 text-[10px] opacity-50">
                  Showing first {rootEntries.length} items. Refine filter to narrow results.
                </div>
              )}
            </div>
          )}
        </>
      ) : (
        /* Git Changes Sub-tab */
        <div className="space-y-2.5">
          {!sessionFiles || sessionFiles.files.length === 0 ? (
            <div className="ml-subtle rounded-xl border border-dashed px-4 py-8 text-center space-y-1.5">
              <FileDiff className="mx-auto h-5 w-5 opacity-40" />
              <div className="text-xs font-medium opacity-75">Working Tree Clean</div>
              <div className="text-[11px] opacity-55">
                No uncommitted Git changes detected in this workspace.
              </div>
            </div>
          ) : (
            sessionFiles.files.map((f) => (
              <div key={f.path} className="space-y-1.5">
                <div className="flex items-center justify-between gap-1.5 rounded-xl border px-2.5 py-1.5 text-xs ml-subtle">
                  <button
                    type="button"
                    onClick={() => void openFilePreview(f.path)}
                    className="truncate text-left font-mono text-[11px] hover:underline"
                    title={`Preview ${f.path}`}
                  >
                    {f.path}
                  </button>
                  <div className="flex items-center gap-1 shrink-0">
                    <button
                      type="button"
                      onClick={() => void openFilePreview(f.path, true)}
                      title="Open full file preview"
                      className="rounded p-1 opacity-65 hover:opacity-100 hover:bg-black/5 dark:hover:bg-white/5"
                    >
                      <Eye className="h-3 w-3" />
                    </button>
                    <span
                      className={`rounded px-1.5 py-0.5 font-mono text-[10px] font-semibold ${gitBadgeClass(
                        f.status,
                      )}`}
                    >
                      {f.status}
                    </span>
                  </div>
                </div>
                {f.diff && <DiffViewer diff={f.diff} title={f.path} defaultCollapsed />}
              </div>
            ))
          )}
        </div>
      )}

      {/* Inline File Preview Dock */}
      {loadingPreview && (
        <div className="ml-card flex items-center justify-center gap-2 rounded-xl border py-6 text-xs opacity-65">
          <Loader2 className="h-4 w-4 animate-spin" />
          <span>Loading file preview...</span>
        </div>
      )}

      {previewError && !loadingPreview && (
        <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-400 flex items-center justify-between gap-2">
          <span className="truncate">{previewError}</span>
          <button type="button" onClick={() => setPreviewError(null)} className="opacity-70 hover:opacity-100">
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      {preview && !loadingPreview && (
        <FilePreviewSurface
          preview={preview}
          onExpand={() => setExpandedModal(true)}
          onClose={() => {
            setPreview(null);
            setSelectedPath(null);
          }}
          onMention={handleMention}
        />
      )}

      {/* Fullscreen Expanded File Preview Modal */}
      {expandedModal && preview && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm"
          onClick={() => setExpandedModal(false)}
        >
          <div className="w-full max-w-5xl" onClick={(e) => e.stopPropagation()}>
            <FilePreviewSurface
              preview={preview}
              expanded
              onClose={() => setExpandedModal(false)}
              onMention={(p) => {
                handleMention(p);
                setExpandedModal(false);
              }}
            />
          </div>
        </div>
      )}
    </div>
  );
};
