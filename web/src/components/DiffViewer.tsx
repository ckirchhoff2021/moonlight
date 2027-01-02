import React, { useMemo, useState } from 'react';
import { Check, ChevronDown, ChevronRight, Copy, FileCode2 } from 'lucide-react';

interface DiffViewerProps {
  diff: string;
  title?: string;
  defaultCollapsed?: boolean;
  maxHeightClass?: string;
}

interface ParsedLine {
  type: 'header' | 'hunk' | 'add' | 'del' | 'context';
  content: string;
  oldLine?: number | null;
  newLine?: number | null;
}

function parseUnifiedDiff(diff: string): ParsedLine[] {
  const rawLines = diff.split('\n');
  const parsed: ParsedLine[] = [];
  let oldNum = 0;
  let newNum = 0;

  for (const line of rawLines) {
    if (
      line.startsWith('diff --git') ||
      line.startsWith('index ') ||
      line.startsWith('--- ') ||
      line.startsWith('+++ ')
    ) {
      parsed.push({ type: 'header', content: line });
    } else if (line.startsWith('@@')) {
      const m = /@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(line);
      if (m) {
        oldNum = Number(m[1]);
        newNum = Number(m[2]);
      }
      parsed.push({ type: 'hunk', content: line });
    } else if (line.startsWith('+')) {
      parsed.push({ type: 'add', content: line, oldLine: null, newLine: newNum++ });
    } else if (line.startsWith('-')) {
      parsed.push({ type: 'del', content: line, oldLine: oldNum++, newLine: null });
    } else {
      parsed.push({
        type: 'context',
        content: line,
        oldLine: oldNum ? oldNum++ : null,
        newLine: newNum ? newNum++ : null,
      });
    }
  }
  return parsed;
}

interface InlineSegment {
  text: string;
  changed: boolean;
}

function computeInlineDiff(oldText: string, newText: string): {
  oldSegs: InlineSegment[];
  newSegs: InlineSegment[];
} {
  let prefix = 0;
  const minLen = Math.min(oldText.length, newText.length);
  while (prefix < minLen && oldText[prefix] === newText[prefix]) prefix++;

  let suffix = 0;
  while (
    suffix < minLen - prefix &&
    oldText[oldText.length - 1 - suffix] === newText[newText.length - 1 - suffix]
  ) {
    suffix++;
  }

  const build = (s: string): InlineSegment[] => {
    const out: InlineSegment[] = [];
    if (prefix > 0) out.push({ text: s.slice(0, prefix), changed: false });
    const mid = s.slice(prefix, s.length - suffix);
    if (mid) out.push({ text: mid, changed: true });
    if (suffix > 0) out.push({ text: s.slice(s.length - suffix), changed: false });
    return out.length > 0 ? out : [{ text: s, changed: false }];
  };
  return { oldSegs: build(oldText), newSegs: build(newText) };
}

export const DiffViewer: React.FC<DiffViewerProps> = ({
  diff,
  title,
  defaultCollapsed = false,
  maxHeightClass = 'max-h-96',
}) => {
  const [collapsed, setCollapsed] = useState(defaultCollapsed);
  const [copied, setCopied] = useState(false);

  const lines = useMemo(() => parseUnifiedDiff(diff), [diff]);
  const inlineHighlights = useMemo(() => {
    const map = new Map<number, InlineSegment[]>();
    for (let i = 0; i < lines.length - 1; i++) {
      if (lines[i].type === 'del' && lines[i + 1].type === 'add') {
        const { oldSegs, newSegs } = computeInlineDiff(
          lines[i].content.slice(1),
          lines[i + 1].content.slice(1),
        );
        map.set(i, oldSegs);
        map.set(i + 1, newSegs);
        i++;
      }
    }
    return map;
  }, [lines]);
  const stats = useMemo(() => {
    let adds = 0;
    let dels = 0;
    for (const l of lines) {
      if (l.type === 'add') adds++;
      if (l.type === 'del') dels++;
    }
    return { adds, dels };
  }, [lines]);

  if (!diff.trim()) {
    return (
      <div className="rounded-lg border px-3 py-2 text-xs opacity-65">
        No diff content available.
      </div>
    );
  }

  const handleCopy = async (e: React.MouseEvent) => {
    e.stopPropagation();
    await navigator.clipboard.writeText(diff);
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1800);
  };

  return (
    <div className="ml-card overflow-hidden rounded-xl border">
      <div
        onClick={() => setCollapsed((v) => !v)}
        className="ml-subtle flex cursor-pointer items-center justify-between border-b px-3 py-1.5 text-xs"
      >
        <div className="flex items-center gap-2 min-w-0">
          {collapsed ? (
            <ChevronRight className="h-3.5 w-3.5 shrink-0 opacity-55" />
          ) : (
            <ChevronDown className="h-3.5 w-3.5 shrink-0 opacity-55" />
          )}
          <FileCode2 className="h-3.5 w-3.5 shrink-0" style={{ color: 'var(--ml-accent-fg)' }} />
          <span className="truncate font-mono text-[11px] font-medium">
            {title || 'Unified Diff'}
          </span>
        </div>
        <div className="flex items-center gap-2.5 shrink-0 tabular-nums">
          <span className="font-mono text-[11px] text-emerald-600 dark:text-emerald-400">+{stats.adds}</span>
          <span className="font-mono text-[11px] text-rose-600 dark:text-rose-400">-{stats.dels}</span>
          <button
            onClick={handleCopy}
            title="Copy diff"
            className="rounded p-1 opacity-65 hover:opacity-100 hover:bg-black/5 dark:hover:bg-white/10"
          >
            {copied ? <Check className="h-3 w-3 text-emerald-500" /> : <Copy className="h-3 w-3" />}
          </button>
        </div>
      </div>

      {!collapsed && (
        <div className={`overflow-auto font-mono text-[11px] leading-5 ${maxHeightClass}`}>
          {lines.map((line, i) => {
            const bgClass =
              line.type === 'add'
                ? 'bg-emerald-500/10 text-emerald-800 dark:text-emerald-300'
                : line.type === 'del'
                  ? 'bg-rose-500/10 text-rose-800 dark:text-rose-300'
                  : line.type === 'hunk'
                    ? 'ml-accent-soft font-semibold'
                    : line.type === 'header'
                      ? 'ml-subtle opacity-65'
                      : 'opacity-85';
            const segs = inlineHighlights.get(i);

            return (
              <div key={i} className={`flex whitespace-pre px-2 ${bgClass}`}>
                <span className="w-9 shrink-0 select-none pr-2 text-right text-[10px] opacity-40 tabular-nums">
                  {line.oldLine ?? ''}
                </span>
                <span className="w-9 shrink-0 select-none pr-2 text-right text-[10px] opacity-40 tabular-nums">
                  {line.newLine ?? ''}
                </span>
                <span className="flex-1">
                  {segs ? (
                    <>
                      <span>{line.content[0]}</span>
                      {segs.map((seg, idx) =>
                        seg.changed ? (
                          <mark
                            key={idx}
                            className={`rounded-sm px-0.5 text-inherit ${
                              line.type === 'add' ? 'bg-emerald-500/30' : 'bg-rose-500/30'
                            }`}
                          >
                            {seg.text}
                          </mark>
                        ) : (
                          <span key={idx}>{seg.text}</span>
                        ),
                      )}
                    </>
                  ) : (
                    line.content || ' '
                  )}
                </span>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
};
