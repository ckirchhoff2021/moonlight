import React, { useEffect, useState } from 'react';
import { useApp } from '../lib/store';

const LANG_ALIASES: Record<string, string> = {
  py: 'python',
  python3: 'python',
  js: 'javascript',
  mjs: 'javascript',
  cjs: 'javascript',
  ts: 'typescript',
  mts: 'typescript',
  sh: 'bash',
  zsh: 'bash',
  shell: 'bash',
  yml: 'yaml',
  md: 'markdown',
  rs: 'rust',
  'c++': 'cpp',
  cc: 'cpp',
  h: 'c',
  hpp: 'cpp',
  dockerfile: 'docker',
  txt: 'text',
  plaintext: 'text',
};

const SUPPORTED_WEB_LANGS = new Set([
  'bash',
  'c',
  'cpp',
  'css',
  'diff',
  'docker',
  'go',
  'html',
  'java',
  'javascript',
  'json',
  'jsx',
  'kotlin',
  'markdown',
  'python',
  'ruby',
  'rust',
  'scss',
  'sql',
  'swift',
  'toml',
  'tsx',
  'typescript',
  'xml',
  'yaml',
]);

function normalizeLang(raw?: string): string {
  const cleaned = (raw || '').trim().toLowerCase().replace(/^language-/, '');
  const mapped = LANG_ALIASES[cleaned] || cleaned;
  return SUPPORTED_WEB_LANGS.has(mapped) ? mapped : 'text';
}

const highlightCache = new Map<string, string>();
const MAX_CACHE_SIZE = 200;

let shikiPromise: Promise<typeof import('shiki/bundle/web')> | null = null;

function loadShiki() {
  if (!shikiPromise) {
    shikiPromise = import('shiki/bundle/web');
  }
  return shikiPromise;
}

export function useShikiHtml(code: string, lang?: string, mode?: 'dark' | 'light'): string | null {
  const { theme } = useApp();
  const effectiveMode = mode || theme;
  const normLang = normalizeLang(lang);
  const shikiTheme = effectiveMode === 'light' ? 'github-light-default' : 'github-dark-default';
  const cacheKey = `${shikiTheme}:${normLang}:${code.length}:${code.slice(0, 64)}:${code.slice(-64)}`;

  const [html, setHtml] = useState<string | null>(() => {
    if (normLang === 'text' || code.length > 60_000) return null;
    return highlightCache.get(cacheKey) ?? null;
  });

  useEffect(() => {
    if (normLang === 'text' || !code || code.length > 60_000) {
      setHtml(null);
      return;
    }
    const cached = highlightCache.get(cacheKey);
    if (cached) {
      setHtml(cached);
      return;
    }
    let cancelled = false;
    loadShiki()
      .then((mod) =>
        mod.codeToHtml(code, {
          lang: normLang,
          theme: shikiTheme,
        }),
      )
      .then((rendered) => {
        if (cancelled) return;
        if (highlightCache.size >= MAX_CACHE_SIZE) {
          const firstKey = highlightCache.keys().next().value;
          if (firstKey) highlightCache.delete(firstKey);
        }
        highlightCache.set(cacheKey, rendered);
        setHtml(rendered);
      })
      .catch(() => {
        if (!cancelled) setHtml(null);
      });
    return () => {
      cancelled = true;
    };
  }, [cacheKey, code, normLang, shikiTheme]);

  return html;
}

interface HighlightedCodeProps {
  code: string;
  lang?: string;
  mode?: 'dark' | 'light';
  className?: string;
}

export const HighlightedCode: React.FC<HighlightedCodeProps> = ({
  code,
  lang,
  mode,
  className = '',
}) => {
  const html = useShikiHtml(code, lang, mode);

  if (html) {
    return (
      <div
        className={`ml-shiki overflow-x-auto font-mono text-xs leading-6 ${className}`}
        dangerouslySetInnerHTML={{ __html: html }}
      />
    );
  }

  return (
    <pre className={`m-0 overflow-x-auto p-3.5 font-mono text-xs leading-6 bg-transparent ${className}`}>
      <code>{code}</code>
    </pre>
  );
};
