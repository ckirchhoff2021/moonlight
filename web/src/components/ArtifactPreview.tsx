import React, { useEffect, useId, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import {
  Download,
  ExternalLink,
  FileAudio,
  FileCode2,
  FileText,
  FileVideo,
  Image as ImageIcon,
  Maximize2,
  X,
} from 'lucide-react';
import { api } from '../lib/api';
import type { ArtifactDTO } from '../lib/types';

function sanitizeSvg(rawSvg: string): string {
  try {
    const parser = new DOMParser();
    const doc = parser.parseFromString(rawSvg, 'image/svg+xml');
    const parseErr = doc.querySelector('parsererror');
    const root = !parseErr ? doc.documentElement : null;
    const targetDoc = root
      ? doc
      : parser.parseFromString(rawSvg, 'text/html');
    const sanitizeRoot = root || targetDoc.body;
    if (!sanitizeRoot) return '';

    const blockedTags = new Set(['script', 'iframe', 'object', 'embed', 'applet', 'link', 'meta']);
    const walk = (node: Element) => {
      const children = Array.from(node.children);
      for (const child of children) {
        if (blockedTags.has(child.tagName.toLowerCase())) {
          child.remove();
          continue;
        }
        for (const attr of Array.from(child.attributes)) {
          const name = attr.name.toLowerCase();
          const val = attr.value.replace(/[\u0000-\u0020]+/g, '').toLowerCase();
          if (name.startsWith('on')) {
            child.removeAttribute(attr.name);
          } else if (
            (name === 'href' || name === 'xlink:href' || name === 'src' || name === 'action' || name === 'formaction') &&
            (val.startsWith('javascript:') || val.startsWith('vbscript:') || val.startsWith('data:text/html'))
          ) {
            child.removeAttribute(attr.name);
          }
        }
        walk(child);
      }
    };
    walk(sanitizeRoot);
    return root ? new XMLSerializer().serializeToString(root) : sanitizeRoot.innerHTML;
  } catch {
    return '';
  }
}

export const MermaidBlock: React.FC<{ code: string }> = ({ code }) => {
  const uid = useId().replace(/[^a-zA-Z0-9_]/g, '_');
  const [svg, setSvg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [showRaw, setShowRaw] = useState(false);
  const [expanded, setExpanded] = useState(false);

  useEffect(() => {
    let active = true;
    setErr(null);
    (async () => {
      try {
        const mermaidMod = await import('mermaid');
        const mermaid = mermaidMod.default;
        const isDark = document.documentElement.classList.contains('dark');
        mermaid.initialize({
          startOnLoad: false,
          theme: isDark ? 'dark' : 'default',
          securityLevel: 'strict',
          flowchart: { useMaxWidth: true },
        });
        const rendered = await mermaid.render(`mmd_${uid}_${Date.now().toString(36)}`, code);
        const safeSvg = sanitizeSvg(rendered.svg);
        if (active) {
          if (safeSvg) setSvg(safeSvg);
          else setErr('Sanitized SVG was empty');
        }
      } catch (e) {
        if (active) setErr(e instanceof Error ? e.message : 'Mermaid render failed');
      }
    })();
    return () => {
      active = false;
    };
  }, [code, uid]);

  return (
    <>
      <div className="my-4 overflow-hidden rounded-xl border ml-card shadow-sm">
        <div className="flex items-center justify-between border-b px-3 py-1.5 text-[11px] ml-subtle">
          <span className="font-mono font-medium opacity-75">Mermaid Diagram</span>
          <div className="flex items-center gap-1">
            {!showRaw && svg && !err && (
              <button
                type="button"
                onClick={() => setExpanded(true)}
                title="Expand diagram"
                className="rounded px-2 py-0.5 opacity-75 hover:opacity-100 hover:bg-black/5 dark:hover:bg-white/10"
              >
                Expand
              </button>
            )}
            <button
              type="button"
              onClick={() => setShowRaw((v) => !v)}
              className="rounded px-2 py-0.5 opacity-75 hover:opacity-100 hover:bg-black/5 dark:hover:bg-white/10"
            >
              {showRaw ? 'Diagram' : 'Source'}
            </button>
          </div>
        </div>
        {!showRaw && svg && !err ? (
          <div
            onClick={() => setExpanded(true)}
            title="Click to expand diagram"
            className="overflow-x-auto p-4 flex justify-center cursor-zoom-in [&>svg]:max-w-full [&>svg]:h-auto"
            dangerouslySetInnerHTML={{ __html: svg }}
          />
        ) : (
          <div className="p-3">
            {err && !showRaw && (
              <div className="mb-2 text-[11px] text-amber-500">Preview fallback ({err})</div>
            )}
            <pre className="overflow-x-auto font-mono text-xs opacity-80">{code}</pre>
          </div>
        )}
      </div>

      {expanded && svg && (
        <div
          onClick={() => setExpanded(false)}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-6 backdrop-blur-sm"
        >
          <button
            type="button"
            onClick={() => setExpanded(false)}
            className="absolute right-5 top-5 rounded-full bg-white/15 p-2 text-white hover:bg-white/25"
          >
            <X className="h-5 w-5" />
          </button>
          <div
            onClick={(e) => e.stopPropagation()}
            className="ml-card max-h-[90vh] max-w-[92vw] overflow-auto rounded-2xl border p-6 shadow-2xl [&>svg]:max-w-none"
            dangerouslySetInnerHTML={{ __html: svg }}
          />
        </div>
      )}
    </>
  );
};

interface ArtifactPreviewProps {
  artifact: ArtifactDTO;
  compact?: boolean;
}

export const ArtifactPreview: React.FC<ArtifactPreviewProps> = ({ artifact, compact = false }) => {
  const [lightboxOpen, setLightboxOpen] = useState(false);
  const [textContent, setTextContent] = useState<string | null>(null);
  const [loadingText, setLoadingText] = useState(false);

  const url = api.artifactContentUrl(artifact.id);
  const mime = (artifact.mime_type || '').toLowerCase();
  const kind = (artifact.kind || '').toLowerCase();
  const pathLower = (artifact.path || '').toLowerCase();

  const isImage = mime.startsWith('image/') || kind === 'image' || /\.(png|jpe?g|webp|gif|svg)$/.test(pathLower);
  const isAudio = mime.startsWith('audio/') || kind === 'audio' || /\.(wav|mp3|m4a|ogg|flac)$/.test(pathLower);
  const isVideo = mime.startsWith('video/') || kind === 'video' || /\.(mp4|webm|mov)$/.test(pathLower);
  const isMermaid = kind === 'mermaid' || pathLower.endsWith('.mmd') || pathLower.endsWith('.mermaid');
  const isMarkdown = mime.includes('markdown') || kind === 'markdown' || /\.(md|markdown)$/.test(pathLower);
  const isHtml = mime.includes('html') || kind === 'html' || /\.(html|htm)$/.test(pathLower);
  const isTextLike =
    isMermaid ||
    isMarkdown ||
    mime.startsWith('text/') ||
    mime.includes('json') ||
    /\.(txt|json|py|ts|tsx|js|toml|yaml|yml|csv|log)$/.test(pathLower);

  useEffect(() => {
    if (!isTextLike || compact) return;
    let active = true;
    setLoadingText(true);
    fetch(url)
      .then((r) => (r.ok ? r.text() : Promise.reject(new Error(`HTTP ${r.status}`))))
      .then((txt) => {
        if (active) setTextContent(txt);
      })
      .catch(() => {
        if (active) setTextContent(null);
      })
      .finally(() => {
        if (active) setLoadingText(false);
      });
    return () => {
      active = false;
    };
  }, [isTextLike, compact, url]);

  const Icon = isImage
    ? ImageIcon
    : isAudio
      ? FileAudio
      : isVideo
        ? FileVideo
        : isMarkdown || isHtml
          ? FileText
          : FileCode2;

  return (
    <>
      <div className="overflow-hidden rounded-xl border bg-white dark:bg-[#111520]">
        <div className="flex items-center justify-between gap-2 border-b bg-slate-50/80 px-3 py-2 dark:bg-slate-900/60">
          <div className="flex items-center gap-2 min-w-0">
            <Icon className="h-4 w-4 shrink-0 text-indigo-500" />
            <div className="min-w-0">
              <div className="truncate text-xs font-medium text-slate-800 dark:text-slate-100">
                {artifact.title || artifact.path.split('/').pop() || artifact.id}
              </div>
              <div className="truncate font-mono text-[10px] text-slate-400" title={artifact.path}>
                {artifact.path}
              </div>
            </div>
          </div>
          <div className="flex items-center gap-1 shrink-0">
            {isImage && (
              <button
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
              title="Open raw"
              className="rounded-md p-1 text-slate-400 hover:bg-slate-200 hover:text-slate-700 dark:hover:bg-slate-800 dark:hover:text-slate-200"
            >
              <ExternalLink className="h-3.5 w-3.5" />
            </a>
            <a
              href={url}
              download={artifact.title || undefined}
              title="Download"
              className="rounded-md p-1 text-slate-400 hover:bg-slate-200 hover:text-slate-700 dark:hover:bg-slate-800 dark:hover:text-slate-200"
            >
              <Download className="h-3.5 w-3.5" />
            </a>
          </div>
        </div>

        <div className="p-2.5">
          {isImage && (
            <img
              src={url}
              alt={artifact.title || 'Artifact image'}
              onClick={() => setLightboxOpen(true)}
              className={`cursor-zoom-in rounded-lg object-contain bg-slate-950/20 ${
                compact ? 'max-h-40 w-full' : 'max-h-80 w-full'
              }`}
            />
          )}

          {isAudio && (
            <audio controls className="w-full h-9" preload="metadata" src={url}>
              Audio playback not supported.
            </audio>
          )}

          {isVideo && (
            <video
              controls
              preload="metadata"
              src={url}
              className={`w-full rounded-lg bg-black ${compact ? 'max-h-44' : 'max-h-80'}`}
            />
          )}

          {isHtml && !compact && (
            <iframe
              src={url}
              title={artifact.title || 'HTML Artifact'}
              sandbox="allow-scripts"
              className="h-72 w-full rounded-lg border bg-white"
            />
          )}

          {isTextLike && !compact && (
            <div className="max-h-72 overflow-auto rounded-lg border bg-slate-50 p-3 text-xs dark:bg-[#0b0e14]">
              {loadingText ? (
                <div className="text-slate-400">Loading content...</div>
              ) : textContent === null ? (
                <div className="text-slate-400">Preview unavailable — use Open/Download above.</div>
              ) : isMermaid ? (
                <MermaidBlock code={textContent} />
              ) : isMarkdown ? (
                <div className="prose prose-sm dark:prose-invert max-w-none">
                  <ReactMarkdown remarkPlugins={[remarkGfm]}>{textContent}</ReactMarkdown>
                </div>
              ) : (
                <pre className="whitespace-pre-wrap font-mono text-[11px] text-slate-700 dark:text-slate-300">
                  {textContent.slice(0, 12000)}
                </pre>
              )}
            </div>
          )}

          {!isImage && !isAudio && !isVideo && (!isTextLike || compact) && !isHtml && (
            <div className="text-[11px] text-slate-500 dark:text-slate-400">
              {artifact.mime_type || artifact.kind || 'file'} • Ready to open or download
            </div>
          )}
        </div>
      </div>

      {lightboxOpen && isImage && (
        <div
          onClick={() => setLightboxOpen(false)}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-6 backdrop-blur-sm"
        >
          <button
            onClick={() => setLightboxOpen(false)}
            className="absolute right-5 top-5 rounded-full bg-white/10 p-2 text-white hover:bg-white/20"
          >
            <X className="h-5 w-5" />
          </button>
          <img
            src={url}
            alt={artifact.title || 'Preview'}
            onClick={(e) => e.stopPropagation()}
            className="max-h-[90vh] max-w-[90vw] rounded-xl object-contain shadow-2xl"
          />
        </div>
      )}
    </>
  );
};
