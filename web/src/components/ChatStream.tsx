import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import rehypeKatex from 'rehype-katex';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';
import {
  AlertTriangle,
  ArrowDown,
  BookOpen,
  Bot,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  Copy,
  Download,
  ExternalLink,
  FolderOpen,
  FolderPlus,
  Image as ImageIcon,
  Layers,
  Loader2,
  Lock,
  Plus,
  Maximize2,
  Search,
  ShieldAlert,
  Sparkles,
  Terminal,
  ThumbsDown,
  ThumbsUp,
  User,
  Wrench,
  X,
  XCircle,
} from 'lucide-react';
import { api } from '../lib/api';
import { useApp } from '../lib/store';
import type { ApprovalItem, ArtifactDTO, KBCitation, MessageDTO, ToolCallRecord } from '../lib/types';
import { matchSlashWorkflow } from '../lib/workflows';
import { ArtifactPreview, MermaidBlock } from './ArtifactPreview';
import { HighlightedCode } from './CodeHighlighter';
import { DiffViewer } from './DiffViewer';

const MEDIA_TOKEN_SPLIT_RE = /[\s`"'<>()[\]{},;]+/;
const MAX_MEDIA_PATH_TOKEN_LEN = 512;

function classifyMediaExt(filePath: string): 'image' | 'audio' | 'video' | null {
  const lower = filePath.toLowerCase();
  if (/\.(png|jpe?g|webp|gif|svg|bmp)$/.test(lower)) return 'image';
  if (/\.(wav|mp3|m4a|ogg|flac)$/.test(lower)) return 'audio';
  if (/\.(mp4|webm|mov)$/.test(lower)) return 'video';
  return null;
}

function extractInlineMediaPaths(
  content: string,
  toolCalls: ToolCallRecord[] | undefined,
  existingArtifactPaths: Set<string>,
): Array<{ path: string; kind: 'image' | 'audio' | 'video' }> {
  const blobs: string[] = [];
  if (content) blobs.push(content);
  for (const tc of toolCalls || []) {
    if (tc.output) blobs.push(tc.output.length > 65536 ? tc.output.slice(0, 65536) : tc.output);
  }
  const seen = new Set<string>(existingArtifactPaths);
  const out: Array<{ path: string; kind: 'image' | 'audio' | 'video' }> = [];
  for (const blob of blobs) {
    // Linear-time tokenization (immune to regex backtracking on base64 / long outputs)
    for (const rawToken of blob.split(MEDIA_TOKEN_SPLIT_RE)) {
      if (!rawToken || rawToken.length > MAX_MEDIA_PATH_TOKEN_LEN || rawToken[0] !== '/') continue;
      if (rawToken.includes(';base64,') || rawToken.includes('://')) continue;
      const p = rawToken.replace(/[.!?。，、；：！？]+$/, '');
      if (!p || p.length < 4 || seen.has(p)) continue;
      const kind = classifyMediaExt(p);
      if (!kind) continue;
      seen.add(p);
      out.push({ path: p, kind });
    }
  }
  return out;
}

const InlineMediaCard: React.FC<{ path: string; kind: 'image' | 'audio' | 'video' }> = ({ path, kind }) => {
  const [lightboxOpen, setLightboxOpen] = useState(false);
  const [failed, setFailed] = useState(false);
  const url = api.mediaPreviewUrl(path);
  const filename = path.split('/').pop() || path;

  if (failed) return null;

  return (
    <>
      <div className="overflow-hidden rounded-xl border bg-white dark:bg-[#111520]">
        <div className="flex items-center justify-between gap-2 border-b bg-slate-50/80 px-3 py-2 dark:bg-slate-900/60">
          <div className="flex items-center gap-2 min-w-0">
            <ImageIcon className="h-4 w-4 shrink-0 text-indigo-500" />
            <div className="min-w-0">
              <div className="truncate text-xs font-medium text-slate-800 dark:text-slate-100">{filename}</div>
              <div className="truncate font-mono text-[10px] text-slate-400" title={path}>
                {path}
              </div>
            </div>
          </div>
          <div className="flex items-center gap-1 shrink-0">
            {kind === 'image' && (
              <button
                type="button"
                onClick={() => setLightboxOpen(true)}
                title="Expand image"
                className="rounded-md p-1 text-slate-400 hover:bg-slate-200 hover:text-slate-700 dark:hover:bg-slate-800 dark:hover:text-slate-200"
              >
                <Maximize2 className="h-3.5 w-3.5" />
              </button>
            )}
            <a
              href={url}
              target="_blank"
              rel="noreferrer"
              title="Open in new tab"
              className="rounded-md p-1 text-slate-400 hover:bg-slate-200 hover:text-slate-700 dark:hover:bg-slate-800 dark:hover:text-slate-200"
            >
              <ExternalLink className="h-3.5 w-3.5" />
            </a>
            <a
              href={url}
              download={filename}
              title="Download"
              className="rounded-md p-1 text-slate-400 hover:bg-slate-200 hover:text-slate-700 dark:hover:bg-slate-800 dark:hover:text-slate-200"
            >
              <Download className="h-3.5 w-3.5" />
            </a>
          </div>
        </div>
        <div className="p-2.5">
          {kind === 'image' && (
            <img
              src={url}
              alt={filename}
              onClick={() => setLightboxOpen(true)}
              onError={() => setFailed(true)}
              className="max-h-96 w-full cursor-zoom-in rounded-lg bg-slate-950/20 object-contain"
            />
          )}
          {kind === 'audio' && (
            <audio controls preload="metadata" src={url} onError={() => setFailed(true)} className="h-9 w-full" />
          )}
          {kind === 'video' && (
            <video
              controls
              preload="metadata"
              src={url}
              onError={() => setFailed(true)}
              className="max-h-96 w-full rounded-lg bg-black"
            />
          )}
        </div>
      </div>

      {lightboxOpen && kind === 'image' && (
        <div
          onClick={() => setLightboxOpen(false)}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/85 p-6 backdrop-blur-sm"
        >
          <button
            type="button"
            onClick={() => setLightboxOpen(false)}
            className="absolute right-5 top-5 rounded-full bg-white/10 p-2 text-white hover:bg-white/20"
          >
            <X className="h-5 w-5" />
          </button>
          <img
            src={url}
            alt={filename}
            onClick={(e) => e.stopPropagation()}
            className="max-h-[90vh] max-w-[90vw] rounded-xl object-contain shadow-2xl"
          />
        </div>
      )}
    </>
  );
};

const CodeBlock: React.FC<{ className?: string; children: React.ReactNode }> = ({ className, children }) => {
  const [copied, setCopied] = useState(false);
  const raw = String(children).replace(/\n$/, '');
  const match = /language-([^\s]+)/.exec(className || '');
  const lang = match?.[1]?.toLowerCase() || '';

  if (!className && !raw.includes('\n')) {
    return (
      <code className="rounded bg-slate-200/70 px-1.5 py-0.5 font-mono text-[12px] text-indigo-700 dark:bg-slate-800 dark:text-indigo-300">
        {children}
      </code>
    );
  }

  if (lang === 'mermaid') {
    return <MermaidBlock code={raw} />;
  }

  const handleCopy = async () => {
    await navigator.clipboard.writeText(raw);
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1800);
  };

  return (
    <div className="my-3 overflow-hidden rounded-xl border ml-card shadow-sm">
      <div className="flex items-center justify-between border-b px-3 py-1.5 text-[11px] opacity-80 ml-subtle">
        <span className="font-mono">{lang || 'text'}</span>
        <button
          onClick={() => void handleCopy()}
          className="flex items-center gap-1 rounded px-1.5 py-0.5 hover:bg-black/5 dark:hover:bg-white/10"
        >
          {copied ? <Check className="h-3 w-3 text-emerald-500" /> : <Copy className="h-3 w-3" />}
          <span>{copied ? 'Copied' : 'Copy'}</span>
        </button>
      </div>
      <HighlightedCode code={raw} lang={lang} />
    </div>
  );
};

function safeDecodeLocalPath(raw: string): string {
  const cleaned = raw.startsWith('file://') ? raw.replace(/^file:\/\//, '') : raw;
  try {
    return decodeURIComponent(cleaned);
  } catch {
    return cleaned;
  }
}

interface ParsedUserAttachment {
  filename: string;
  path: string;
  mimeType: string;
}

function splitUserAttachments(rawContent: string): {
  text: string;
  attachments: ParsedUserAttachment[];
} {
  const marker = '\n\n[Attachments]\n';
  let text = rawContent;
  let block = '';
  const idx = rawContent.indexOf(marker);
  if (idx >= 0) {
    text = rawContent.slice(0, idx);
    block = rawContent.slice(idx + marker.length);
  } else if (rawContent.startsWith('[Attachments]\n')) {
    text = '';
    block = rawContent.slice('[Attachments]\n'.length);
  } else {
    return { text: rawContent, attachments: [] };
  }

  const attachments: ParsedUserAttachment[] = [];
  for (const line of block.split('\n')) {
    const m = /^-\s+(.+?):\s+(.+?)\s+\(([^)]*)\)\s*$/.exec(line.trim());
    if (m) {
      attachments.push({
        filename: m[1].trim(),
        path: m[2].trim(),
        mimeType: m[3].trim(),
      });
    }
  }
  return { text, attachments };
}

const MarkdownContent: React.FC<{ content: string }> = ({ content }) => (
  <div className="ml-prose prose prose-sm max-w-none dark:prose-invert prose-p:leading-[1.72] prose-pre:bg-transparent prose-pre:p-0">
    <ReactMarkdown
      remarkPlugins={[remarkGfm, remarkMath]}
      rehypePlugins={[rehypeKatex]}
      components={{
        code({ className, children }) {
          return <CodeBlock className={className}>{children}</CodeBlock>;
        },
        img({ src, alt }) {
          const rawSrc = (src || '').trim();
          const resolvedSrc =
            rawSrc.startsWith('file://')
              ? api.mediaPreviewUrl(safeDecodeLocalPath(rawSrc))
              : rawSrc.startsWith('/') && !rawSrc.startsWith('/api/')
                ? api.mediaPreviewUrl(safeDecodeLocalPath(rawSrc))
                : rawSrc;
          return (
            <img
              src={resolvedSrc}
              alt={alt || 'Image preview'}
              className="my-2 max-h-96 rounded-xl border bg-slate-950/20 object-contain"
            />
          );
        },
      }}
    >
      {content}
    </ReactMarkdown>
  </div>
);

const ThinkingFoldout: React.FC<{ thinking: string; defaultOpen?: boolean }> = ({
  thinking,
  defaultOpen = false,
}) => {
  const [open, setOpen] = useState(defaultOpen);
  if (!thinking.trim()) return null;

  return (
    <div className="mb-2.5 overflow-hidden rounded-xl border bg-slate-50/70 dark:bg-slate-900/40">
      <button
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center justify-between px-3 py-1.5 text-left text-xs text-slate-500 hover:bg-slate-100/70 dark:text-slate-400 dark:hover:bg-slate-800/50"
      >
        <span className="flex items-center gap-1.5 font-medium">
          {open ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
          <Sparkles className="h-3.5 w-3.5 text-violet-500" />
          Thinking Process
        </span>
        <span className="font-mono text-[10px] text-slate-400">{thinking.length} chars</span>
      </button>
      {open && (
        <div className="border-t px-3 py-2 font-mono text-[11px] leading-relaxed whitespace-pre-wrap text-slate-600 dark:text-slate-300 max-h-64 overflow-y-auto">
          {thinking}
        </div>
      )}
    </div>
  );
};

const MAX_TOOL_OUTPUT_PREVIEW_CHARS = 12_000;

const ToolTimelineCard: React.FC<{ tool: ToolCallRecord }> = ({ tool }) => {
  const [expanded, setExpanded] = useState(Boolean(tool.diff || tool.error || tool.status === 'running'));
  const [showFullOutput, setShowFullOutput] = useState(false);
  const status = tool.status || 'completed';

  const badge =
    status === 'running'
      ? { cls: 'bg-indigo-500/15 text-indigo-600 dark:text-indigo-300', icon: Loader2, spin: true, label: 'Running' }
      : status === 'completed'
        ? { cls: 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-300', icon: CheckCircle2, spin: false, label: 'Done' }
        : status === 'rejected' || status === 'failed'
          ? { cls: 'bg-rose-500/15 text-rose-600 dark:text-rose-300', icon: XCircle, spin: false, label: status === 'rejected' ? 'Denied' : 'Failed' }
          : { cls: 'bg-amber-500/15 text-amber-600 dark:text-amber-300', icon: Clock, spin: false, label: status };

  const StatusIcon = badge.icon;

  return (
    <div className="rounded-xl border bg-white/80 dark:bg-[#111520] overflow-hidden">
      <div
        onClick={() => setExpanded((v) => !v)}
        className="flex cursor-pointer items-center justify-between gap-2 px-3 py-2 hover:bg-slate-50 dark:hover:bg-slate-900/60"
      >
        <div className="flex items-center gap-2 min-w-0">
          {expanded ? (
            <ChevronDown className="h-3.5 w-3.5 shrink-0 text-slate-400" />
          ) : (
            <ChevronRight className="h-3.5 w-3.5 shrink-0 text-slate-400" />
          )}
          <Wrench className="h-3.5 w-3.5 shrink-0 text-slate-500" />
          <span className="font-mono text-xs font-semibold truncate">
            {tool.tool_name}
          </span>
          {tool.subagent_namespace && (
            <span className="shrink-0 rounded px-1.5 py-0.5 font-mono text-[10px] ml-accent-soft">
              subagent
            </span>
          )}
          {tool.args && Object.keys(tool.args).length > 0 && (
            <span className="truncate font-mono text-[11px] text-slate-400">
              {JSON.stringify(tool.args).slice(0, 80)}
            </span>
          )}
        </div>
        <span className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-medium shrink-0 ${badge.cls}`}>
          <StatusIcon className={`h-3 w-3 ${badge.spin ? 'animate-spin' : ''}`} />
          {badge.label}
        </span>
      </div>

      {expanded && (
        <div className="border-t p-2.5 space-y-2 bg-slate-50/50 dark:bg-slate-950/30">
          {tool.args && Object.keys(tool.args).length > 0 && (
            <div>
              <div className="mb-1 text-[10px] font-semibold uppercase tracking-wider text-slate-400">Arguments</div>
              <pre className="max-h-36 overflow-auto rounded-lg border bg-white p-2 font-mono text-[11px] text-slate-700 dark:bg-[#0b0e14] dark:text-slate-300">
                {JSON.stringify(tool.args, null, 2)}
              </pre>
            </div>
          )}

          {tool.diff && <DiffViewer diff={tool.diff} title={`${tool.tool_name} changes`} />}

          {tool.output && (
            <div>
              <div className="mb-1 flex items-center justify-between gap-2 text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                <span className="flex items-center gap-1">
                  <Terminal className="h-3 w-3" /> Output
                </span>
                {tool.output.length > MAX_TOOL_OUTPUT_PREVIEW_CHARS && (
                  <button
                    type="button"
                    onClick={() => setShowFullOutput((v) => !v)}
                    className="rounded px-1.5 py-0.5 text-[10px] font-medium normal-case text-indigo-400 hover:bg-indigo-500/10"
                  >
                    {showFullOutput
                      ? 'Collapse output'
                      : `Show full (${tool.output.length.toLocaleString()} chars)`}
                  </button>
                )}
              </div>
              <pre className="max-h-56 overflow-auto rounded-lg border bg-slate-950 p-2.5 font-mono text-[11px] text-slate-200 whitespace-pre-wrap">
                {showFullOutput || tool.output.length <= MAX_TOOL_OUTPUT_PREVIEW_CHARS
                  ? tool.output
                  : `${tool.output.slice(0, MAX_TOOL_OUTPUT_PREVIEW_CHARS)}\n\n... [${(tool.output.length - MAX_TOOL_OUTPUT_PREVIEW_CHARS).toLocaleString()} more chars hidden to keep UI responsive]`}
              </pre>
            </div>
          )}

          {tool.error && (
            <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 p-2 font-mono text-[11px] text-rose-600 dark:text-rose-300">
              {tool.error}
            </div>
          )}

          {tool.citations && tool.citations.length > 0 && (
            <div className="flex flex-wrap gap-1.5 pt-1">
              {tool.citations.map((c, idx) => (
                <CitationBadge key={idx} citation={c} />
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
};

const READONLY_EXPLORE_TOOLS = new Set([
  'read_file',
  'list_dir',
  'ls',
  'search_files',
  'grep',
  'glob',
  'kb_index',
  'kb_outline',
  'kb_read',
  'kb_search',
  'kb_links',
  'memory_search',
]);

function isCollapsibleExploreTool(tc: ToolCallRecord): boolean {
  if (!READONLY_EXPLORE_TOOLS.has(tc.tool_name)) return false;
  if (tc.diff || tc.error) return false;
  if (tc.status === 'failed' || tc.status === 'rejected' || tc.status === 'approval_required') {
    return false;
  }
  return true;
}

type ToolRenderChunk =
  | { kind: 'single'; tool: ToolCallRecord; key: string }
  | { kind: 'explore_group'; tools: ToolCallRecord[]; key: string };

function groupToolTimeline(tools: ToolCallRecord[], prefix: string): ToolRenderChunk[] {
  const chunks: ToolRenderChunk[] = [];
  let idx = 0;
  while (idx < tools.length) {
    if (isCollapsibleExploreTool(tools[idx])) {
      const start = idx;
      const batch: ToolCallRecord[] = [];
      while (idx < tools.length && isCollapsibleExploreTool(tools[idx])) {
        batch.push(tools[idx]);
        idx++;
      }
      if (batch.length >= 2) {
        chunks.push({ kind: 'explore_group', tools: batch, key: `${prefix}_grp_${start}` });
      } else {
        const only = batch[0];
        chunks.push({
          kind: 'single',
          tool: only,
          key: only.tool_call_id || only.id || `${prefix}_tc_${start}`,
        });
      }
    } else {
      const tc = tools[idx];
      chunks.push({
        kind: 'single',
        tool: tc,
        key: tc.tool_call_id || tc.id || `${prefix}_tc_${idx}`,
      });
      idx++;
    }
  }
  return chunks;
}

const ExploreToolGroupCard: React.FC<{ tools: ToolCallRecord[] }> = ({ tools }) => {
  const hasRunning = tools.some((t) => t.status === 'running');
  const [open, setOpen] = useState(false);

  const summary = useMemo(() => {
    let reads = 0;
    let searches = 0;
    let lists = 0;
    let kb = 0;
    for (const t of tools) {
      if (t.tool_name === 'read_file') reads++;
      else if (t.tool_name === 'list_dir' || t.tool_name === 'ls') lists++;
      else if (t.tool_name.startsWith('kb_') || t.tool_name === 'memory_search') kb++;
      else searches++;
    }
    const parts: string[] = [];
    if (reads) parts.push(`${reads} file${reads > 1 ? 's' : ''} read`);
    if (searches) parts.push(`${searches} search${searches > 1 ? 'es' : ''}`);
    if (lists) parts.push(`${lists} dir${lists > 1 ? 's' : ''}`);
    if (kb) parts.push(`${kb} KB/memory lookup${kb > 1 ? 's' : ''}`);
    return parts.join(' · ') || `${tools.length} read steps`;
  }, [tools]);

  return (
    <div className="rounded-xl border ml-subtle overflow-hidden">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center justify-between gap-2 px-3 py-1.5 text-left text-xs opacity-80 hover:opacity-100 transition-opacity"
      >
        <span className="flex items-center gap-2 min-w-0">
          {open ? (
            <ChevronDown className="h-3.5 w-3.5 shrink-0 opacity-60" />
          ) : (
            <ChevronRight className="h-3.5 w-3.5 shrink-0 opacity-60" />
          )}
          {hasRunning ? (
            <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin" style={{ color: 'var(--ml-accent-fg)' }} />
          ) : (
            <Search className="h-3.5 w-3.5 shrink-0 opacity-65" />
          )}
          <span className="font-medium truncate">
            {hasRunning ? 'Exploring' : 'Explored'} — {summary}
          </span>
        </span>
        <span className="inline-flex items-center gap-1 font-mono text-[10px] opacity-60 shrink-0 tabular-nums">
          <Layers className="h-3 w-3" />
          {tools.length}
        </span>
      </button>
      {open && (
        <div className="border-t p-2 space-y-1.5">
          {tools.map((tc, i) => (
            <ToolTimelineCard key={tc.tool_call_id || tc.id || `grp_tc_${i}`} tool={tc} />
          ))}
        </div>
      )}
    </div>
  );
};

const ToolTimelineList: React.FC<{ tools: ToolCallRecord[]; prefix: string }> = ({ tools, prefix }) => {
  const chunks = useMemo(() => groupToolTimeline(tools, prefix), [tools, prefix]);
  return (
    <div className="space-y-1.5">
      {chunks.map((chunk) =>
        chunk.kind === 'explore_group' ? (
          <ExploreToolGroupCard key={chunk.key} tools={chunk.tools} />
        ) : (
          <ToolTimelineCard key={chunk.key} tool={chunk.tool} />
        ),
      )}
    </div>
  );
};

const CopyMessageButton: React.FC<{ content: string }> = ({ content }) => {
  const [copied, setCopied] = useState(false);
  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(content);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    } catch {
      // ignore
    }
  };
  return (
    <button
      type="button"
      onClick={() => void handleCopy()}
      title="Copy Markdown"
      className="rounded-md p-1 text-slate-400 hover:bg-slate-200/70 hover:text-slate-700 dark:hover:bg-slate-800 dark:hover:text-slate-200 transition-colors"
    >
      {copied ? <Check className="h-3.5 w-3.5 text-emerald-500" /> : <Copy className="h-3.5 w-3.5" />}
    </button>
  );
};

const CitationBadge: React.FC<{ citation: KBCitation }> = ({ citation }) => (
  <span
    title={citation.snippet || citation.path}
    className="inline-flex items-center gap-1 rounded-md border border-indigo-500/30 bg-indigo-500/10 px-2 py-0.5 text-[11px] text-indigo-700 dark:text-indigo-300"
  >
    <BookOpen className="h-3 w-3" />
    <span>{citation.title || citation.path.split('/').pop()}</span>
    {citation.heading && <span className="opacity-75">§ {citation.heading}</span>}
    {citation.start_line !== undefined && (
      <span className="font-mono text-[10px] opacity-70">
        :{citation.start_line}
        {citation.end_line ? `-${citation.end_line}` : ''}
      </span>
    )}
  </span>
);

const ApprovalCard: React.FC<{ approval: ApprovalItem }> = ({ approval }) => {
  const { respondToApproval } = useApp();
  const [denyMode, setDenyMode] = useState(false);
  const [reason, setReason] = useState('');
  const [submitting, setSubmitting] = useState(false);

  const resolved = approval.status !== 'pending';
  const aid = approval.approval_id || approval.id;

  const submit = async (decision: 'allow_once' | 'allow_session' | 'deny') => {
    setSubmitting(true);
    try {
      await respondToApproval(aid, decision, decision === 'deny' ? reason || 'Denied by user' : undefined);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="rounded-xl border border-amber-500/40 bg-amber-500/5 p-3.5 shadow-sm">
      <div className="flex items-start justify-between gap-2">
        <div className="flex items-center gap-2">
          <ShieldAlert className="h-4 w-4 text-amber-500 shrink-0" />
          <div>
            <div className="text-xs font-semibold text-amber-800 dark:text-amber-300">
              Approval Required — <span className="font-mono">{approval.tool_name}</span>
            </div>
            <div className="text-[11px] text-slate-500 dark:text-slate-400">
              Category: <span className="font-mono">{approval.action_category}</span>
            </div>
          </div>
        </div>
        {resolved && (
          <span
            className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase ${
              approval.status === 'deny'
                ? 'bg-rose-500/15 text-rose-600 dark:text-rose-300'
                : 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-300'
            }`}
          >
            {approval.status.replace('_', ' ')}
          </span>
        )}
      </div>

      <pre className="mt-2.5 max-h-40 overflow-auto rounded-lg border bg-slate-950 p-2.5 font-mono text-[11px] text-amber-100 whitespace-pre-wrap">
        {approval.command_preview}
      </pre>

      {!resolved && (
        <div className="mt-3 space-y-2">
          {denyMode && (
            <input
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              placeholder="Optional reason to send back to agent..."
              className="w-full rounded-lg border bg-white px-2.5 py-1.5 text-xs outline-none focus:border-rose-500 dark:bg-slate-900"
            />
          )}
          <div className="flex flex-wrap items-center gap-2">
            <button
              disabled={submitting}
              onClick={() => void submit('allow_once')}
              className="rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-500 disabled:opacity-50"
            >
              Allow Once
            </button>
            <button
              disabled={submitting}
              onClick={() => void submit('allow_session')}
              className="rounded-lg border border-indigo-500/40 bg-indigo-500/10 px-3 py-1.5 text-xs font-medium text-indigo-600 hover:bg-indigo-500/20 dark:text-indigo-300 disabled:opacity-50"
            >
              Allow Session
            </button>
            {denyMode ? (
              <>
                <button
                  disabled={submitting}
                  onClick={() => void submit('deny')}
                  className="rounded-lg bg-rose-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-rose-500 disabled:opacity-50"
                >
                  Confirm Deny
                </button>
                <button
                  onClick={() => setDenyMode(false)}
                  className="rounded-lg px-2 py-1.5 text-xs text-slate-500 hover:bg-slate-200 dark:hover:bg-slate-800"
                >
                  Cancel
                </button>
              </>
            ) : (
              <button
                disabled={submitting}
                onClick={() => setDenyMode(true)}
                className="rounded-lg border border-rose-500/30 px-3 py-1.5 text-xs font-medium text-rose-600 hover:bg-rose-500/10 dark:text-rose-400 disabled:opacity-50"
              >
                Deny
              </button>
            )}
          </div>
        </div>
      )}
    </div>
  );
};

export const ChatStream: React.FC = () => {
  const {
    messages,
    artifacts,
    pendingApprovals,
    streamTurn,
    sendFeedback,
    injectToChat,
    activeSession,
    cwd,
    skills,
    openNativeFolderPicker,
    setWorkspacePickerOpen,
    openNewSessionModal,
    setMountSkillModalOpen,
  } = useApp();

  const scrollContainerRef = useRef<HTMLDivElement | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);
  const isNearBottomRef = useRef(true);
  const [showJumpToLatest, setShowJumpToLatest] = useState(false);

  const handleScroll = useCallback(() => {
    const el = scrollContainerRef.current;
    if (!el) return;
    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    const near = distanceFromBottom < 120;
    isNearBottomRef.current = near;
    setShowJumpToLatest(!near);
  }, []);

  const jumpToBottom = useCallback((smooth = true) => {
    isNearBottomRef.current = true;
    setShowJumpToLatest(false);
    bottomRef.current?.scrollIntoView({ behavior: smooth ? 'smooth' : 'auto', block: 'end' });
  }, []);

  // Only auto-scroll when user is already near the bottom (never hijack scroll-up reading)
  useEffect(() => {
    if (isNearBottomRef.current) {
      bottomRef.current?.scrollIntoView({ behavior: 'auto', block: 'end' });
    }
  }, [messages.length, streamTurn?.text, streamTurn?.thinking, streamTurn?.tools.length, pendingApprovals.length]);

  const artifactsByTurn = new Map<string, ArtifactDTO[]>();
  for (const art of artifacts) {
    const tid = String(art.metadata?.turn_id || '');
    if (tid) {
      artifactsByTurn.set(tid, [...(artifactsByTurn.get(tid) || []), art]);
    }
  }

  const visibleMessages = messages.filter((m) => m.role !== 'tool');

  if (visibleMessages.length === 0 && !streamTurn && pendingApprovals.length === 0) {
    return (
      <div className="flex flex-1 flex-col items-center justify-center px-6 py-12 text-center">
        <div
          className="mb-4 flex h-14 w-14 items-center justify-center rounded-2xl text-white shadow-lg"
          style={{ background: 'var(--ml-user-bubble)' }}
        >
          <Bot className="h-7 w-7" />
        </div>
        <h2 className="text-lg font-semibold">Moonlight Local AI Workbench</h2>
        <p className="mt-1.5 max-w-md text-xs leading-relaxed opacity-65">
          Unified runtime for coding, Apple Silicon local MLX models, external CLI orchestration, Obsidian knowledge
          retrieval, and guarded self-evolution.
        </p>

        {/* Active Session Project Directory Banner */}
        <div className="mt-4 flex flex-wrap items-center justify-center gap-2 rounded-2xl border px-3.5 py-2 ml-card">
          <div className="flex items-center gap-2 text-xs min-w-0 max-w-sm">
            {activeSession && <Lock className="h-3 w-3 shrink-0 opacity-60" />}
            <FolderOpen className="h-4 w-4 shrink-0" style={{ color: 'var(--ml-accent-fg)' }} />
            <span className="text-[11px] opacity-60 shrink-0">Project:</span>
            <span className="truncate font-mono text-[11px] font-medium" title={activeSession?.cwd || cwd}>
              {activeSession?.cwd || cwd}
            </span>
          </div>
          <div className="flex items-center gap-1.5">
            {activeSession ? (
              <>
                <button
                  type="button"
                  onClick={() => setMountSkillModalOpen(true)}
                  className="flex items-center gap-1 rounded-lg px-2.5 py-1 text-[11px] font-semibold text-white hover:opacity-95"
                  style={{ background: 'var(--ml-user-bubble)' }}
                >
                  <Sparkles className="h-3 w-3" />
                  <span>
                    Mount Skills ({skills.filter((s) => s.active_in_session).length})
                  </span>
                </button>
                <button
                  type="button"
                  onClick={() => openNewSessionModal()}
                  className="flex items-center gap-1 rounded-lg border px-2 py-1 text-[11px] font-medium ml-subtle hover:opacity-95"
                  title="Workspace is locked for this session; start a new session for another folder"
                >
                  <Plus className="h-3 w-3" />
                  <span>New Session...</span>
                </button>
              </>
            ) : (
              <>
                <button
                  type="button"
                  onClick={() => void openNativeFolderPicker()}
                  className="flex items-center gap-1 rounded-lg px-2.5 py-1 text-[11px] font-semibold text-white hover:opacity-95"
                  style={{ background: 'var(--ml-user-bubble)' }}
                >
                  <FolderPlus className="h-3 w-3" />
                  <span>Choose Folder...</span>
                </button>
                <button
                  type="button"
                  onClick={() => setWorkspacePickerOpen(true)}
                  className="rounded-lg border px-2 py-1 text-[11px] font-medium ml-subtle hover:opacity-95"
                >
                  Browse
                </button>
              </>
            )}
          </div>
        </div>
        <div className="mt-6 grid max-w-2xl grid-cols-1 gap-2.5 sm:grid-cols-2 text-left">
          {[
            {
              title: '/plan — Architecture & Plan',
              prompt: '/plan Inspect this workspace and draft a step-by-step plan for adding a new feature.',
            },
            {
              title: '/grill-me — Design Interview',
              prompt: '/grill-me Stress-test my product design and ask high-leverage questions before coding.',
            },
            {
              title: '/goal — Autonomous Execution',
              prompt: '/goal Implement, test, and verify the next milestone end-to-end without stopping early.',
            },
            {
              title: '/teamwork — Multi-Agent Mode',
              prompt: '/teamwork Split this project task into research, implementation, and verification roles.',
            },
          ].map((item) => (
            <button
              key={item.title}
              onClick={() => injectToChat(item.prompt)}
              className="ml-card rounded-xl border p-3 hover:opacity-95 transition-opacity text-left"
            >
              <div className="text-xs font-semibold">{item.title}</div>
              <div className="mt-1 line-clamp-2 font-mono text-[11px] opacity-60">
                {item.prompt}
              </div>
            </button>
          ))}
        </div>
      </div>
    );
  }

  const renderMessage = (msg: MessageDTO) => {
    const isUser = msg.role === 'user';
    const isSystem = msg.role === 'system';
    const turnArtifacts = artifactsByTurn.get(msg.turn_id) || [];
    const artifactPathSet = new Set(turnArtifacts.map((a) => a.path));
    const inlineMedia = !isUser && !isSystem
      ? extractInlineMediaPaths(msg.content || '', msg.tool_calls, artifactPathSet)
      : [];

    if (isSystem) {
      return (
        <div key={msg.id} className="w-full rounded-xl border bg-slate-100/70 px-3.5 py-2 text-xs text-slate-600 dark:bg-slate-900/50 dark:text-slate-300">
          <span className="font-mono text-[10px] uppercase tracking-wider text-slate-400 mr-2">System</span>
          {msg.content}
        </div>
      );
    }

    if (isUser) {
      const { text: userText, attachments: userAttachments } = splitUserAttachments(msg.content || '');
      const wfMatch = matchSlashWorkflow(userText);
      return (
        <div key={msg.id} className="flex justify-end">
          <div className="flex max-w-[82%] items-start gap-2.5">
            <div className="ml-user-bubble rounded-2xl rounded-tr-sm px-4 py-2.5 text-sm shadow-md space-y-2">
              {wfMatch ? (
                <div className="space-y-1.5">
                  <div className="inline-flex items-center gap-1.5 rounded-md bg-white/15 px-2 py-0.5 font-mono text-[11px] font-semibold">
                    <span>{wfMatch.workflow.command}</span>
                    <span className="opacity-80 font-sans font-normal">· {wfMatch.workflow.badge}</span>
                  </div>
                  {wfMatch.body && (
                    <div className="whitespace-pre-wrap leading-relaxed">{wfMatch.body}</div>
                  )}
                </div>
              ) : userText ? (
                <div className="whitespace-pre-wrap leading-relaxed">{userText}</div>
              ) : null}
              {userAttachments.length > 0 && (
                <div className="flex flex-wrap gap-2 pt-0.5">
                  {userAttachments.map((att, idx) => {
                    const ext = att.filename.toLowerCase();
                    const isImg =
                      att.mimeType.startsWith('image/') ||
                      /\.(png|jpe?g|webp|gif|svg|bmp)$/i.test(ext);
                    const isAudio =
                      att.mimeType.startsWith('audio/') ||
                      /\.(wav|mp3|m4a|ogg|flac|opus)$/i.test(ext);
                    const isVideo =
                      att.mimeType.startsWith('video/') ||
                      /\.(mp4|webm|mov|mkv)$/i.test(ext);
                    const url = api.mediaPreviewUrl(att.path);

                    if (isImg) {
                      return (
                        <a
                          key={`${att.path}_${idx}`}
                          href={url}
                          target="_blank"
                          rel="noreferrer"
                          className="block overflow-hidden rounded-xl border border-white/20 bg-black/20"
                          title={att.filename}
                        >
                          <img
                            src={url}
                            alt={att.filename}
                            className="max-h-48 max-w-[240px] object-contain"
                          />
                        </a>
                      );
                    }
                    if (isAudio) {
                      return (
                        <div
                          key={`${att.path}_${idx}`}
                          className="rounded-xl border border-white/20 bg-black/20 px-2.5 py-1.5 text-xs space-y-1 min-w-[220px]"
                        >
                          <div className="truncate font-mono text-[10.5px] opacity-90">{att.filename}</div>
                          <audio controls preload="metadata" src={url} className="h-8 w-full" />
                        </div>
                      );
                    }
                    if (isVideo) {
                      return (
                        <video
                          key={`${att.path}_${idx}`}
                          controls
                          preload="metadata"
                          src={url}
                          className="max-h-48 max-w-[260px] rounded-xl border border-white/20 bg-black"
                        />
                      );
                    }
                    return (
                      <span
                        key={`${att.path}_${idx}`}
                        className="inline-flex items-center gap-1 rounded-lg bg-white/15 px-2 py-1 font-mono text-[11px]"
                        title={att.path}
                      >
                        {att.filename}
                      </span>
                    );
                  })}
                </div>
              )}
            </div>
            <div className="ml-accent-soft flex h-7 w-7 shrink-0 items-center justify-center rounded-full">
              <User className="h-3.5 w-3.5" />
            </div>
          </div>
        </div>
      );
    }

    return (
      <div key={msg.id} className="group flex items-start gap-3">
        <div
          className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-white shadow-sm"
          style={{ background: 'var(--ml-user-bubble)' }}
        >
          <Bot className="h-3.5 w-3.5" />
        </div>
        <div className="min-w-0 flex-1 space-y-2.5">
          {msg.thinking && <ThinkingFoldout thinking={msg.thinking} />}

          {msg.tool_calls && msg.tool_calls.length > 0 && (
            <ToolTimelineList tools={msg.tool_calls} prefix={msg.id} />
          )}

          {msg.content && (
            <div className="px-0.5 py-0.5">
              <MarkdownContent content={msg.content} />
            </div>
          )}

          {(turnArtifacts.length > 0 || inlineMedia.length > 0) && (
            <div className="grid grid-cols-1 gap-2.5 lg:grid-cols-2">
              {turnArtifacts.map((art) => (
                <ArtifactPreview key={art.id} artifact={art} />
              ))}
              {inlineMedia.map((media) => (
                <InlineMediaCard key={media.path} path={media.path} kind={media.kind} />
              ))}
            </div>
          )}

          <div className="flex items-center gap-1 px-0.5 opacity-75 group-hover:opacity-100 transition-opacity">
            {msg.content && <CopyMessageButton content={msg.content} />}
            <button
              onClick={() => void sendFeedback(msg.id, msg.feedback === 1 ? 0 : 1)}
              title="Helpful (L2 trace positive label)"
              className={`rounded-md p-1 transition-colors ${
                msg.feedback === 1
                  ? 'bg-emerald-500/15 text-emerald-500'
                  : 'text-slate-400 hover:bg-slate-200/70 hover:text-slate-700 dark:hover:bg-slate-800 dark:hover:text-slate-200'
              }`}
            >
              <ThumbsUp className="h-3.5 w-3.5" />
            </button>
            <button
              onClick={() => void sendFeedback(msg.id, msg.feedback === -1 ? 0 : -1)}
              title="Needs improvement (L2 trace negative label)"
              className={`rounded-md p-1 transition-colors ${
                msg.feedback === -1
                  ? 'bg-rose-500/15 text-rose-500'
                  : 'text-slate-400 hover:bg-slate-200/70 hover:text-slate-700 dark:hover:bg-slate-800 dark:hover:text-slate-200'
              }`}
            >
              <ThumbsDown className="h-3.5 w-3.5" />
            </button>
            <span className="ml-1 font-mono text-[10.5px] opacity-55 tabular-nums">
              {new Date(msg.created_at).toLocaleTimeString()}
            </span>
          </div>
        </div>
      </div>
    );
  };

  // Deduplicate approvals across streamTurn and pendingApprovals
  const activeApprovalsMap = new Map<string, ApprovalItem>();
  for (const a of streamTurn?.approvals || []) activeApprovalsMap.set(a.approval_id || a.id, a);
  for (const a of pendingApprovals) activeApprovalsMap.set(a.approval_id || a.id, a);
  const combinedApprovals = Array.from(activeApprovalsMap.values());

  return (
    <div className="relative flex-1 min-h-0 flex flex-col overflow-hidden">
      <div
        ref={scrollContainerRef}
        onScroll={handleScroll}
        className="flex-1 overflow-y-auto px-4 sm:px-6 py-5"
      >
        <div className="mx-auto w-full max-w-3xl xl:max-w-4xl space-y-6">
          {visibleMessages.map(renderMessage)}

          {streamTurn && (
            <div className="flex items-start gap-3">
              <div
                className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-white shadow-sm"
                style={{ background: 'var(--ml-user-bubble)' }}
              >
                <Bot className="h-3.5 w-3.5" />
              </div>
              <div className="min-w-0 flex-1 space-y-2.5">
                {streamTurn.thinking && <ThinkingFoldout thinking={streamTurn.thinking} defaultOpen />}

                {streamTurn.tools.length > 0 && (
                  <ToolTimelineList tools={streamTurn.tools} prefix={streamTurn.turnId} />
                )}

                {combinedApprovals.map((app) => (
                  <ApprovalCard key={app.approval_id || app.id} approval={app} />
                ))}

                {(streamTurn.text || streamTurn.status === 'running') && (
                  <div className="px-0.5 py-0.5">
                    {streamTurn.text ? (
                      <MarkdownContent content={streamTurn.text} />
                    ) : (
                      <div className="flex items-center gap-2 text-xs opacity-65 py-1">
                        <Loader2
                          className="h-3.5 w-3.5 animate-spin"
                          style={{ color: 'var(--ml-accent-fg)' }}
                        />
                        <span>Thinking & executing...</span>
                      </div>
                    )}
                  </div>
                )}

                {streamTurn.artifacts.length > 0 && (
                  <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2">
                    {streamTurn.artifacts.map((art) => (
                      <ArtifactPreview key={art.id} artifact={art} />
                    ))}
                  </div>
                )}

                {streamTurn.citations.length > 0 && (
                  <div className="flex flex-wrap gap-1.5">
                    {streamTurn.citations.map((c, idx) => (
                      <CitationBadge key={idx} citation={c} />
                    ))}
                  </div>
                )}

                {streamTurn.error && (
                  <div className="flex items-center gap-2 rounded-xl border border-rose-500/30 bg-rose-500/10 px-3.5 py-2.5 text-xs text-rose-500 dark:text-rose-300">
                    <AlertTriangle className="h-4 w-4 shrink-0" />
                    <span>{streamTurn.error}</span>
                  </div>
                )}
              </div>
            </div>
          )}

          {!streamTurn &&
            pendingApprovals.map((app) => <ApprovalCard key={app.approval_id || app.id} approval={app} />)}

          <div ref={bottomRef} />
        </div>
      </div>

      {showJumpToLatest && (
        <button
          type="button"
          onClick={() => jumpToBottom(true)}
          className="ml-card absolute bottom-4 left-1/2 -translate-x-1/2 z-20 inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs font-medium shadow-xl hover:opacity-95 transition-opacity"
        >
          <ArrowDown className="h-3.5 w-3.5" style={{ color: 'var(--ml-accent-fg)' }} />
          <span>Jump to latest</span>
        </button>
      )}
    </div>
  );
};
