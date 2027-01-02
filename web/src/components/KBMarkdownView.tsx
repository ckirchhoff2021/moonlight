import React, { useMemo, useState } from 'react';
import ReactMarkdown, { defaultUrlTransform } from 'react-markdown';
import rehypeKatex from 'rehype-katex';
import rehypeRaw from 'rehype-raw';
import rehypeSanitize, { defaultSchema } from 'rehype-sanitize';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';
import {
  AlertTriangle,
  BookOpen,
  Check,
  Copy,
  Flame,
  Info,
  Lightbulb,
  ShieldAlert,
  X,
} from 'lucide-react';
import { api } from '../lib/api';
import { MermaidBlock } from './ArtifactPreview';
import { HighlightedCode } from './CodeHighlighter';

const OBSIDIAN_EMBED_IMG_RE =
  /!\[\[([^\]|]+?\.(?:png|jpe?g|webp|gif|svg|bmp|ico|avif))(?:\|([^\]]+))?\]\]/gi;

// Non-embed Obsidian wikilinks: [[target]] or [[target|label]]
const OBSIDIAN_WIKILINK_RE = /(?<!!)\[\[([^\]|#]+?)(?:#([^\]|]*))?(?:\|([^\]]+))?\]\]/g;

const KB_SANITIZE_SCHEMA = {
  ...defaultSchema,
  attributes: {
    ...defaultSchema.attributes,
    code: [...(defaultSchema.attributes?.code || []), 'className'],
    span: [...(defaultSchema.attributes?.span || []), 'className'],
    div: [...(defaultSchema.attributes?.div || []), 'className'],
  },
  protocols: {
    ...defaultSchema.protocols,
    href: [...(defaultSchema.protocols?.href || []), 'obsidian-wikilink'],
  },
  tagNames: Array.from(
    new Set([
      ...(defaultSchema.tagNames || []),
      'sup',
      'sub',
      'br',
      'mark',
      'u',
      'kbd',
      'details',
      'summary',
    ]),
  ),
};

const YAML_FRONTMATTER_RE = /^\uFEFF?---\r?\n([\s\S]*?)\r?\n---(?:\r?\n|$)/;

/** Strip leading Obsidian / Markdown YAML frontmatter so it is not rendered as raw body text. */
export function stripYamlFrontmatter(md: string): string {
  const match = YAML_FRONTMATTER_RE.exec(md);
  if (!match) return md;
  const body = match[1] || '';
  // Guard against ordinary horizontal rules: valid frontmatter has at least one `key:` line
  if (!/^[A-Za-z0-9_\-\u4e00-\u9fff]+\s*:/m.test(body)) {
    return md;
  }
  return md.slice(match[0].length).replace(/^\r?\n+/, '');
}

/** Normalize Obsidian image embeds & wikilinks into clean Markdown before rendering. */
function preprocessObsidianMarkdown(md: string): string {
  const cleaned = stripYamlFrontmatter(md);
  // Split out fenced code blocks so we never mutate code or Mermaid syntax
  const parts = cleaned.split(/(```[\s\S]*?```)/g);
  return parts
    .map((part, idx) => {
      if (idx % 2 === 1) return part; // inside fenced code block
      let out = part.replace(OBSIDIAN_EMBED_IMG_RE, (_full, rawPath: string, rawSize?: string) => {
        const cleanPath = rawPath.trim();
        const altBase = cleanPath.split('/').pop() || cleanPath;
        const alt = rawSize?.trim() ? `${altBase}|${rawSize.trim()}` : altBase;
        return `![${alt}](<${cleanPath}>)`;
      });
      out = out.replace(
        OBSIDIAN_WIKILINK_RE,
        (_full, target: string, anchor?: string, alias?: string) => {
          const cleanTarget = target.trim();
          const label = (alias || cleanTarget.split('/').pop() || cleanTarget).trim();
          const encoded = encodeURIComponent(anchor ? `${cleanTarget}#${anchor}` : cleanTarget);
          return `[${label}](obsidian-wikilink://${encoded})`;
        },
      );
      return out;
    })
    .join('');
}

/** Parse Obsidian `alt|width` / `alt\|width` / `alt|WxH` image sizing syntax. */
function parseObsidianImageAlt(rawAlt?: string): {
  label: string;
  width?: number;
  height?: number;
  isFormula: boolean;
} {
  const alt = (rawAlt || '').trim();
  const isFormula = alt.toLowerCase().startsWith('formula');
  const m = /^(.*?)(?:\\?\|(\d+)(?:x(\d+))?)$/.exec(alt);
  if (!m) {
    return { label: alt, isFormula };
  }
  const label = m[1].trim();
  const width = Number.parseInt(m[2], 10);
  const height = m[3] ? Number.parseInt(m[3], 10) : undefined;
  return {
    label,
    width: Number.isFinite(width) ? width : undefined,
    height: height && Number.isFinite(height) ? height : undefined,
    isFormula,
  };
}

const KBCodeBlock: React.FC<{ className?: string; children?: React.ReactNode }> = ({
  className,
  children,
}) => {
  const [copied, setCopied] = useState(false);
  const match = /language-([^\s]+)/.exec(className || '');
  const lang = (match?.[1] || '').toLowerCase();
  const raw = String(children ?? '').replace(/\n$/, '');
  const isBlock = Boolean(match) || raw.includes('\n');

  if (!isBlock) {
    return (
      <code className="rounded-md border px-1.5 py-0.5 font-mono text-[12px] ml-subtle">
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
    window.setTimeout(() => setCopied(false), 1600);
  };

  return (
    <div className="my-4 overflow-hidden rounded-xl border ml-card shadow-sm">
      <div className="flex items-center justify-between border-b px-3 py-1.5 text-[11px] opacity-80 ml-subtle">
        <span className="font-mono">{lang || 'code'}</span>
        <button
          type="button"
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

interface CalloutMeta {
  label: string;
  cls: string;
  icon: React.FC<{ className?: string }>;
}

const CALLOUT_STYLES: Record<string, CalloutMeta> = {
  note: { label: 'Note', cls: 'border-sky-500/40 bg-sky-500/8 text-sky-400', icon: Info },
  info: { label: 'Info', cls: 'border-sky-500/40 bg-sky-500/8 text-sky-400', icon: Info },
  abstract: { label: 'Summary', cls: 'border-cyan-500/40 bg-cyan-500/8 text-cyan-400', icon: BookOpen },
  summary: { label: 'Summary', cls: 'border-cyan-500/40 bg-cyan-500/8 text-cyan-400', icon: BookOpen },
  tip: { label: 'Tip', cls: 'border-emerald-500/40 bg-emerald-500/8 text-emerald-400', icon: Lightbulb },
  hint: { label: 'Hint', cls: 'border-emerald-500/40 bg-emerald-500/8 text-emerald-400', icon: Lightbulb },
  important: { label: 'Important', cls: 'border-violet-500/40 bg-violet-500/8 text-violet-400', icon: Flame },
  warning: { label: 'Warning', cls: 'border-amber-500/40 bg-amber-500/8 text-amber-400', icon: AlertTriangle },
  caution: { label: 'Caution', cls: 'border-rose-500/40 bg-rose-500/8 text-rose-400', icon: ShieldAlert },
  danger: { label: 'Danger', cls: 'border-rose-500/40 bg-rose-500/8 text-rose-400', icon: ShieldAlert },
};

function extractPlainText(node: React.ReactNode): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(extractPlainText).join('');
  if (React.isValidElement<{ children?: React.ReactNode }>(node)) {
    return extractPlainText(node.props.children);
  }
  return '';
}

function stripCalloutHeaderFromFirstChild(first: React.ReactNode): React.ReactNode[] {
  if (!React.isValidElement<{ children?: React.ReactNode }>(first)) {
    return [];
  }
  const kids = React.Children.toArray(first.props.children);
  const out: React.ReactNode[] = [];
  let headerRemoved = false;
  for (const kid of kids) {
    if (!headerRemoved && typeof kid === 'string') {
      const nlIdx = kid.indexOf('\n');
      headerRemoved = true;
      if (nlIdx >= 0) {
        const after = kid.slice(nlIdx + 1);
        if (after) out.push(after);
      }
      continue;
    }
    if (!headerRemoved) {
      // Skip any non-string part belonging to the callout header line until newline
      continue;
    }
    out.push(kid);
  }
  return out;
}

const KBBlockquote: React.FC<{ children?: React.ReactNode }> = ({ children }) => {
  const childArray = React.Children.toArray(children).filter(
    (c) => !(typeof c === 'string' && !c.trim()),
  );
  const first = childArray[0];
  const firstText = extractPlainText(first).trim();
  const calloutMatch = /^\[!([a-zA-Z]+)\][+-]?\s*(.*)$/.exec(firstText.split('\n')[0] || '');

  if (calloutMatch) {
    const kind = calloutMatch[1].toLowerCase();
    const meta = CALLOUT_STYLES[kind] || CALLOUT_STYLES.note;
    const Icon = meta.icon;
    const title = calloutMatch[2]?.trim() || meta.label;
    const remainingFirstChildren = stripCalloutHeaderFromFirstChild(first);
    const rest = childArray.slice(1);

    return (
      <div className={`my-4 rounded-xl border-l-4 border px-4 py-3 ${meta.cls}`}>
        <div className="mb-1.5 flex items-center gap-2 text-xs font-semibold">
          <Icon className="h-4 w-4 shrink-0" />
          <span>{title}</span>
        </div>
        <div className="text-[13px] leading-relaxed text-[var(--ml-text)] space-y-1.5 [&>p]:my-1">
          {remainingFirstChildren.length > 0 && <p>{remainingFirstChildren}</p>}
          {rest}
        </div>
      </div>
    );
  }

  return (
    <blockquote className="my-4 rounded-r-xl border-l-4 border-indigo-500/50 pl-4 pr-3 py-2 ml-subtle italic opacity-90 [&>p]:my-1">
      {children}
    </blockquote>
  );
};

interface KBMarkdownViewProps {
  content: string;
  notePath?: string;
  mount?: string;
  onOpenWikilink?: (target: string) => void;
}

export const KBMarkdownView: React.FC<KBMarkdownViewProps> = ({
  content,
  notePath,
  mount,
  onOpenWikilink,
}) => {
  const [lightboxImg, setLightboxImg] = useState<{ src: string; alt: string } | null>(null);
  const normalized = useMemo(() => preprocessObsidianMarkdown(content), [content]);

  return (
    <>
      <article className="mx-auto max-w-4xl text-[14.5px] leading-[1.78] text-[var(--ml-text)]">
        <ReactMarkdown
          remarkPlugins={[remarkGfm, remarkMath]}
          rehypePlugins={[rehypeRaw, [rehypeSanitize, KB_SANITIZE_SCHEMA], rehypeKatex]}
          urlTransform={(url) =>
            url.startsWith('obsidian-wikilink://') ? url : defaultUrlTransform(url)
          }
          components={{
            h1({ children }) {
              return (
                <h1 className="mt-2 mb-4 pb-2.5 border-b text-2xl font-bold tracking-tight">
                  {children}
                </h1>
              );
            },
            h2({ children }) {
              return (
                <h2 className="mt-8 mb-3 pb-1.5 border-b text-lg font-semibold tracking-tight">
                  {children}
                </h2>
              );
            },
            h3({ children }) {
              return (
                <h3 className="mt-6 mb-2 text-[15.5px] font-semibold tracking-tight">
                  {children}
                </h3>
              );
            },
            h4({ children }) {
              return <h4 className="mt-4 mb-1.5 text-sm font-semibold opacity-90">{children}</h4>;
            },
            p({ children }) {
              return <p className="my-3 leading-[1.78]">{children}</p>;
            },
            sup({ children }) {
              return (
                <sup
                  className="ml-0.5 align-super text-[10.5px] font-semibold leading-none opacity-85"
                  style={{ color: 'var(--ml-accent-fg)' }}
                >
                  {children}
                </sup>
              );
            },
            sub({ children }) {
              return <sub className="align-sub text-[10.5px] leading-none opacity-85">{children}</sub>;
            },
            mark({ children }) {
              return (
                <mark className="rounded bg-amber-400/25 px-1 py-0.5 text-inherit">
                  {children}
                </mark>
              );
            },
            kbd({ children }) {
              return (
                <kbd className="rounded border px-1.5 py-0.5 font-mono text-[11px] ml-subtle shadow-sm">
                  {children}
                </kbd>
              );
            },
            ul({ children }) {
              return <ul className="my-3 list-disc pl-6 space-y-1.5">{children}</ul>;
            },
            ol({ children }) {
              return <ol className="my-3 list-decimal pl-6 space-y-1.5">{children}</ol>;
            },
            li({ children }) {
              return <li className="leading-relaxed">{children}</li>;
            },
            hr() {
              return <hr className="my-6 border-t opacity-40" />;
            },
            blockquote({ children }) {
              return <KBBlockquote>{children}</KBBlockquote>;
            },
            table({ children }) {
              return (
                <div className="my-4 overflow-x-auto rounded-xl border ml-card shadow-sm">
                  <table className="w-full border-collapse text-[13px]">{children}</table>
                </div>
              );
            },
            thead({ children }) {
              return <thead className="ml-subtle border-b text-left text-xs font-semibold">{children}</thead>;
            },
            tr({ children }) {
              return (
                <tr className="border-b last:border-b-0 hover:bg-black/[0.025] dark:hover:bg-white/[0.025] transition-colors">
                  {children}
                </tr>
              );
            },
            th({ children }) {
              return <th className="px-3.5 py-2.5 font-semibold whitespace-nowrap">{children}</th>;
            },
            td({ children }) {
              return <td className="px-3.5 py-2 align-top leading-relaxed">{children}</td>;
            },
            a({ href, children }) {
              if (href?.startsWith('obsidian-wikilink://')) {
                const target = decodeURIComponent(href.slice('obsidian-wikilink://'.length));
                return (
                  <button
                    type="button"
                    onClick={() => onOpenWikilink?.(target)}
                    title={`Open note: ${target}`}
                    className="inline font-medium underline decoration-dotted underline-offset-4 hover:opacity-80"
                    style={{ color: 'var(--ml-accent-fg)' }}
                  >
                    {children}
                  </button>
                );
              }
              return (
                <a
                  href={href}
                  target="_blank"
                  rel="noreferrer"
                  className="font-medium underline underline-offset-2 hover:opacity-80"
                  style={{ color: 'var(--ml-accent-fg)' }}
                >
                  {children}
                </a>
              );
            },
            code({ className, children }) {
              return <KBCodeBlock className={className}>{children}</KBCodeBlock>;
            },
            pre({ children }) {
              // Let KBCodeBlock render its own outer container cleanly
              return <>{children}</>;
            },
            img({ src, alt }) {
              const rawSrc = (src || '').trim();
              if (!rawSrc) return null;
              const isExternal =
                rawSrc.startsWith('http://') ||
                rawSrc.startsWith('https://') ||
                rawSrc.startsWith('data:') ||
                rawSrc.startsWith('/api/');
              const resolvedSrc = isExternal
                ? rawSrc
                : api.kbAssetUrl(rawSrc, notePath || undefined, mount || undefined);
              const parsed = parseObsidianImageAlt(alt);

              // Case 1: Inline formula PNG with Obsidian width syntax (`![formula|18]`, `![formula|141]`)
              // These are 2x Retina PNGs where `|W` is the EXACT CSS width in pixels (~22px natural height).
              if (parsed.isFormula && parsed.width) {
                return (
                  <img
                    src={resolvedSrc}
                    alt={parsed.label || 'formula'}
                    style={{
                      width: `${parsed.width}px`,
                      maxWidth: '100%',
                      height: 'auto',
                    }}
                    className="inline-block align-middle mx-0.5 my-0 rounded px-1 py-0.5 dark:bg-white/95"
                  />
                );
              }

              // Case 2: Display equation PNG (`![formula](assets/media/...)` without explicit |W)
              // Typically 2x-3x Retina wide equations (e.g. 1988x156); cap height to ~64px centered.
              if (parsed.isFormula) {
                return (
                  <span className="my-3 flex justify-center">
                    <img
                      src={resolvedSrc}
                      alt={parsed.label || 'formula'}
                      onClick={() => setLightboxImg({ src: resolvedSrc, alt: 'Equation' })}
                      style={{ maxHeight: '64px', width: 'auto', maxWidth: '100%' }}
                      className="rounded-lg border bg-white/95 px-3 py-2 shadow-sm cursor-zoom-in"
                    />
                  </span>
                );
              }

              // Case 3: Small explicit inline icon/thumbnail (`|<=80`)
              if (parsed.width !== undefined && parsed.width <= 80) {
                return (
                  <img
                    src={resolvedSrc}
                    alt={parsed.label || ''}
                    style={{
                      width: `${parsed.width}px`,
                      height: parsed.height ? `${parsed.height}px` : 'auto',
                    }}
                    className="inline-block align-middle mx-0.5 rounded"
                  />
                );
              }

              // Case 4: Normal diagrams, charts, and illustrations — cleanly constrained to fit nicely
              const caption =
                parsed.label && !/\.(png|jpe?g|webp|gif|svg)$/i.test(parsed.label)
                  ? parsed.label
                  : '';
              return (
                <span className="my-4 flex flex-col items-center gap-1.5">
                  <img
                    src={resolvedSrc}
                    alt={parsed.label || rawSrc.split('/').pop() || 'Diagram'}
                    loading="lazy"
                    onClick={() =>
                      setLightboxImg({
                        src: resolvedSrc,
                        alt: parsed.label || rawSrc.split('/').pop() || 'Image preview',
                      })
                    }
                    style={
                      parsed.width
                        ? {
                            width: `${parsed.width}px`,
                            maxWidth: '100%',
                            maxHeight: '440px',
                            height: 'auto',
                          }
                        : undefined
                    }
                    className="max-h-[420px] w-auto max-w-full rounded-xl border bg-white/95 p-1.5 object-contain shadow-sm cursor-zoom-in transition-opacity hover:opacity-95"
                  />
                  {caption && <span className="text-[11px] opacity-55">{caption}</span>}
                </span>
              );
            },
          }}
        >
          {normalized}
        </ReactMarkdown>
      </article>

      {lightboxImg && (
        <div
          onClick={() => setLightboxImg(null)}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-6 backdrop-blur-sm"
        >
          <button
            type="button"
            onClick={() => setLightboxImg(null)}
            title="Close preview"
            className="absolute right-5 top-5 rounded-full bg-white/15 p-2 text-white hover:bg-white/25"
          >
            <X className="h-5 w-5" />
          </button>
          <img
            src={lightboxImg.src}
            alt={lightboxImg.alt}
            onClick={(e) => e.stopPropagation()}
            className="max-h-[90vh] max-w-[92vw] rounded-xl bg-white p-2.5 object-contain shadow-2xl"
          />
        </div>
      )}
    </>
  );
};
