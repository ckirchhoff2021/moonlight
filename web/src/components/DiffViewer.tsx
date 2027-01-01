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

export const DiffViewer: React.FC<DiffViewerProps> = ({
  diff,
  title,
  defaultCollapsed = false,
  maxHeightClass = 'max-h-96',
}) => {
  const [collapsed, setCollapsed] = useState(defaultCollapsed);
  const [copied, setCopied] = useState(false);

  const lines = useMemo(() => parseUnifiedDiff(diff), [diff]);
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
      <div className="rounded-lg border px-3 py-2 text-xs text-slate-500 dark:text-slate-400">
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
    <div className="overflow-hidden rounded-xl border bg-slate-50 dark:bg-[#0b0e14]">
      <div
        onClick={() => setCollapsed((v) => !v)}
        className="flex cursor-pointer items-center justify-between border-b bg-slate-100/80 px-3 py-1.5 text-xs dark:bg-slate-900/80"
      >
        <div className="flex items-center gap-2 min-w-0">
          {collapsed ? (
            <ChevronRight className="h-3.5 w-3.5 shrink-0 text-slate-400" />
          ) : (
            <ChevronDown className="h-3.5 w-3.5 shrink-0 text-slate-400" />
          )}
          <FileCode2 className="h-3.5 w-3.5 shrink-0 text-indigo-500" />
          <span className="truncate font-mono text-[11px] font-medium text-slate-700 dark:text-slate-200">
            {title || 'Unified Diff'}
          </span>
        </div>
        <div className="flex items-center gap-2.5 shrink-0">
          <span className="font-mono text-[11px] text-emerald-600 dark:text-emerald-400">+{stats.adds}</span>
          <span className="font-mono text-[11px] text-rose-600 dark:text-rose-400">-{stats.dels}</span>
          <button
            onClick={handleCopy}
            title="Copy diff"
            className="rounded p-1 text-slate-400 hover:bg-slate-200 hover:text-slate-700 dark:hover:bg-slate-800 dark:hover:text-slate-200"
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
                    ? 'bg-indigo-500/10 text-indigo-600 dark:text-indigo-300 font-semibold'
                    : line.type === 'header'
                      ? 'bg-slate-100/70 text-slate-500 dark:bg-slate-900/50 dark:text-slate-400'
                      : 'text-slate-700 dark:text-slate-300';

            return (
              <div key={i} className={`flex whitespace-pre px-2 ${bgClass}`}>
                <span className="w-9 shrink-0 select-none pr-2 text-right text-[10px] text-slate-400/70">
                  {line.oldLine ?? ''}
                </span>
                <span className="w-9 shrink-0 select-none pr-2 text-right text-[10px] text-slate-400/70">
                  {line.newLine ?? ''}
                </span>
                <span className="flex-1">{line.content || ' '}</span>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
};
