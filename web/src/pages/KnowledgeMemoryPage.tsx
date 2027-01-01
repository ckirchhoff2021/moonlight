import React, { useEffect, useMemo, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import {
  Archive,
  BookOpen,
  Brain,
  Calendar,
  FilePlus2,
  FolderTree,
  Pencil,
  Pin,
  Plus,
  RefreshCw,
  Search,
  Trash2,
  X,
} from 'lucide-react';
import { api } from '../lib/api';
import { useApp } from '../lib/store';
import type { KBIndexNote, KBMountDTO, KBSearchHit, MemoryDTO, MemoryLayer } from '../lib/types';

const OBSIDIAN_EMBED_IMG_RE =
  /!\[\[([^\]|]+?\.(?:png|jpe?g|webp|gif|svg|bmp|ico|avif))(?:\|([^\]]+))?\]\]/gi;

/** Convert Obsidian `![[image.png|600]]` embeds into standard Markdown images safely. */
function normalizeObsidianMarkdown(md: string): string {
  return md.replace(OBSIDIAN_EMBED_IMG_RE, (_full, rawPath: string, rawSize?: string) => {
    const cleanPath = rawPath.trim();
    const altBase = cleanPath.split('/').pop() || cleanPath;
    const alt = rawSize?.trim() ? `${altBase}|${rawSize.trim()}` : altBase;
    return `![${alt}](<${cleanPath}>)`;
  });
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

export const KnowledgeMemoryPage: React.FC = () => {
  const { cwd, injectToChat, pushToast } = useApp();
  const [activeTab, setActiveTab] = useState<'kb' | 'memory'>('kb');

  // KB State
  const [mounts, setMounts] = useState<KBMountDTO[]>([]);
  const [selectedMount, setSelectedMount] = useState<string>('');
  const [notes, setNotes] = useState<KBIndexNote[]>([]);
  const [searchQuery, setSearchQuery] = useState('');
  const [searchHits, setSearchHits] = useState<KBSearchHit[]>([]);
  const [searchMode, setSearchMode] = useState<string>('');
  const [searchingKB, setSearchingKB] = useState(false);
  const [reindexing, setReindexing] = useState(false);

  const [selectedNotePath, setSelectedNotePath] = useState<string>('');
  const [noteContent, setNoteContent] = useState<string>('');
  const [noteTitle, setNoteTitle] = useState<string>('');
  const [noteFrontmatter, setNoteFrontmatter] = useState<Record<string, unknown> | null>(null);
  const [loadingNote, setLoadingNote] = useState(false);
  const [lightboxImg, setLightboxImg] = useState<{ src: string; alt: string } | null>(null);

  // Daily Journal Form
  const [dailyEntry, setDailyEntry] = useState('');
  const [dailySection, setDailySection] = useState<'done' | 'insights' | 'next' | 'log'>('done');
  const [submittingDaily, setSubmittingDaily] = useState(false);

  // New KB Note Modal
  const [newNoteOpen, setNewNoteOpen] = useState(false);
  const [newNotePath, setNewNotePath] = useState('research/');
  const [newNoteTitle, setNewNoteTitle] = useState('');
  const [newNoteCategory, setNewNoteCategory] = useState('research');
  const [newNoteTags, setNewNoteTags] = useState('');
  const [newNoteBody, setNewNoteBody] = useState('');

  // Memory State
  const [memories, setMemories] = useState<MemoryDTO[]>([]);
  const [memLayer, setMemLayer] = useState<string>('all');
  const [memQuery, setMemQuery] = useState('');
  const [loadingMem, setLoadingMem] = useState(false);
  const [editingMemory, setEditingMemory] = useState<MemoryDTO | null>(null);
  const [newMemoryOpen, setNewMemoryOpen] = useState(false);
  const [memForm, setMemForm] = useState<{
    layer: MemoryLayer;
    title: string;
    content: string;
    scope_cwd: string;
    pinned: boolean;
  }>({
    layer: 'episodic',
    title: '',
    content: '',
    scope_cwd: cwd,
    pinned: false,
  });

  const loadKBData = async (mountName?: string) => {
    try {
      const mList = await api.listKBMounts();
      setMounts(mList);
      const targetMount = mountName || selectedMount || mList.find((m) => m.is_default)?.name || mList[0]?.name || '';
      if (targetMount !== selectedMount) setSelectedMount(targetMount);
      const idx = await api.getKBIndex(targetMount || undefined);
      setNotes(idx.notes || []);
      if (!selectedNotePath && idx.index_markdown) {
        const activeMountObj = mList.find((m) => m.name === targetMount) || mList[0];
        setSelectedNotePath(activeMountObj?.index_file || 'research/索引.md');
        setNoteTitle('Index');
        setNoteContent(idx.index_markdown);
        setNoteFrontmatter(null);
      }
    } catch {
      // ignore offline
    }
  };

  const loadMemories = async () => {
    setLoadingMem(true);
    try {
      const list = await api.listMemories({
        layer: memLayer === 'all' ? undefined : memLayer,
        query: memQuery.trim() || undefined,
      });
      setMemories(list);
    } catch {
      // ignore offline
    } finally {
      setLoadingMem(false);
    }
  };

  useEffect(() => {
    void loadKBData();
    void loadMemories();
  }, []);

  useEffect(() => {
    void loadMemories();
  }, [memLayer]);

  const openNote = async (path: string, startLine?: number, endLine?: number) => {
    setSelectedNotePath(path);
    setLoadingNote(true);
    try {
      const res = await api.readKBNote(path, startLine, endLine, selectedMount || undefined);
      setNoteTitle(res.title || path.split('/').pop() || path);
      setNoteContent(res.content || '');
      setNoteFrontmatter(res.frontmatter || null);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Failed to read note');
    } finally {
      setLoadingNote(false);
    }
  };

  const handleKBSearch = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!searchQuery.trim()) return;
    setSearchingKB(true);
    try {
      const res = await api.searchKB(searchQuery.trim(), selectedMount || undefined, 12);
      setSearchHits(res.hits || []);
      setSearchMode(res.mode || 'hybrid');
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'KB search failed');
    } finally {
      setSearchingKB(false);
    }
  };

  const handleReindex = async () => {
    setReindexing(true);
    try {
      const res = await api.reindexKB(selectedMount || undefined);
      pushToast('success', `Reindexed ${res.indexed_files ?? 0} notes (${res.mode || 'ok'})`);
      await loadKBData(selectedMount);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Reindex failed');
    } finally {
      setReindexing(false);
    }
  };

  const handleAppendDaily = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!dailyEntry.trim()) return;
    setSubmittingDaily(true);
    try {
      const res = await api.appendDailyKB(dailyEntry.trim(), dailySection, undefined, selectedMount || undefined);
      setDailyEntry('');
      pushToast('success', `Appended to daily journal${res.path ? ` (${res.path})` : ''}`);
      await loadKBData(selectedMount);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Failed to append daily');
    } finally {
      setSubmittingDaily(false);
    }
  };

  const handleCreateNote = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newNotePath.trim() || !newNoteTitle.trim()) return;
    try {
      const tags = newNoteTags
        .split(',')
        .map((t) => t.trim())
        .filter(Boolean);
      const res = await api.createKBNote({
        rel_path: newNotePath.trim(),
        title: newNoteTitle.trim(),
        category: newNoteCategory.trim() || 'research',
        body: newNoteBody,
        tags,
        mount: selectedMount || undefined,
      });
      setNewNoteOpen(false);
      setNewNoteTitle('');
      setNewNoteBody('');
      pushToast('success', `Created note ${res.path || newNotePath}`);
      await loadKBData(selectedMount);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Failed to create note');
    }
  };

  const groupedNotes = useMemo(() => {
    const research: KBIndexNote[] = [];
    const daily: KBIndexNote[] = [];
    const other: KBIndexNote[] = [];
    for (const n of notes) {
      if (n.path.startsWith('research/') || n.section === 'research') research.push(n);
      else if (n.path.startsWith('daily/') || n.section === 'daily') daily.push(n);
      else other.push(n);
    }
    return { research, daily, other };
  }, [notes]);

  const handleSaveMemory = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!memForm.title.trim() || !memForm.content.trim()) return;
    try {
      if (editingMemory) {
        await api.updateMemory(editingMemory.id, {
          layer: memForm.layer,
          title: memForm.title.trim(),
          content: memForm.content.trim(),
          scope_cwd: memForm.scope_cwd || null,
          pinned: memForm.pinned,
        });
        pushToast('success', 'Memory updated');
      } else {
        await api.addMemory({
          layer: memForm.layer,
          title: memForm.title.trim(),
          content: memForm.content.trim(),
          scope_cwd: memForm.scope_cwd || null,
          pinned: memForm.pinned,
        });
        pushToast('success', 'Memory saved');
      }
      setEditingMemory(null);
      setNewMemoryOpen(false);
      await loadMemories();
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Save memory failed');
    }
  };

  const handleTogglePinMemory = async (m: MemoryDTO) => {
    try {
      await api.updateMemory(m.id, { pinned: !m.pinned });
      await loadMemories();
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Pin update failed');
    }
  };

  const handleDeleteMemory = async (m: MemoryDTO) => {
    try {
      await api.deleteMemory(m.id);
      await loadMemories();
      pushToast('info', `Deleted memory "${m.title}"`);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Delete failed');
    }
  };

  const handleArchiveMemoryToKB = async (m: MemoryDTO) => {
    try {
      const res = await api.exportMemoryToKB(m.id, {
        category: 'memory-archive',
        mount: selectedMount || undefined,
      });
      pushToast('success', `Archived to Obsidian KB${res.path ? `: ${res.path}` : ''}`);
      await loadKBData(selectedMount);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Archive to KB failed');
    }
  };

  return (
    <div className="flex flex-1 flex-col overflow-hidden">
      {/* Header */}
      <header className="flex flex-wrap items-center justify-between gap-3 border-b bg-white px-5 py-3 dark:bg-[#0c0f16]">
        <div>
          <h1 className="text-base font-semibold">Knowledge Base & Multi-Layer Memory</h1>
          <p className="text-xs text-slate-500 dark:text-slate-400">
            Obsidian Vault 4-layer progressive retrieval, daily journal, and transparent episodic memory
          </p>
        </div>
        <div className="flex items-center gap-2">
          <div className="flex rounded-xl border bg-slate-50 p-0.5 text-xs dark:bg-slate-900">
            <button
              onClick={() => setActiveTab('kb')}
              className={`flex items-center gap-1.5 rounded-lg px-3 py-1 font-medium ${
                activeTab === 'kb' ? 'bg-indigo-600 text-white' : 'text-slate-500 hover:text-slate-800 dark:text-slate-400'
              }`}
            >
              <BookOpen className="h-3.5 w-3.5" />
              Obsidian KB ({notes.length})
            </button>
            <button
              onClick={() => setActiveTab('memory')}
              className={`flex items-center gap-1.5 rounded-lg px-3 py-1 font-medium ${
                activeTab === 'memory'
                  ? 'bg-indigo-600 text-white'
                  : 'text-slate-500 hover:text-slate-800 dark:text-slate-400'
              }`}
            >
              <Brain className="h-3.5 w-3.5" />
              Memories ({memories.length})
            </button>
          </div>
        </div>
      </header>

      {activeTab === 'kb' ? (
        <div className="flex flex-1 overflow-hidden">
          {/* Left Vault Tree & Daily Journal */}
          <aside className="flex w-80 shrink-0 flex-col border-r bg-slate-50/70 dark:bg-[#0d1018] overflow-y-auto p-3.5 space-y-4">
            {/* Mount Switcher + Actions */}
            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">Mounted Vault</span>
                <div className="flex items-center gap-1">
                  <button
                    disabled={reindexing}
                    onClick={() => void handleReindex()}
                    title="Reindex FAISS / Embeddings"
                    className="flex items-center gap-1 rounded-md border bg-white px-2 py-0.5 text-[10px] hover:bg-slate-100 dark:bg-slate-900 dark:hover:bg-slate-800"
                  >
                    <RefreshCw className={`h-3 w-3 ${reindexing ? 'animate-spin' : ''}`} />
                    Reindex
                  </button>
                  <button
                    onClick={() => setNewNoteOpen(true)}
                    title="Create new note"
                    className="flex items-center gap-1 rounded-md bg-indigo-600 px-2 py-0.5 text-[10px] font-medium text-white hover:bg-indigo-500"
                  >
                    <FilePlus2 className="h-3 w-3" />
                    Note
                  </button>
                </div>
              </div>
              <select
                value={selectedMount}
                onChange={(e) => {
                  setSelectedMount(e.target.value);
                  void loadKBData(e.target.value);
                }}
                className="w-full rounded-lg border bg-white px-2.5 py-1.5 text-xs outline-none dark:bg-slate-900"
              >
                {mounts.length === 0 ? (
                  <option value="">obsidian-personal (default)</option>
                ) : (
                  mounts.map((m) => (
                    <option key={m.name} value={m.name}>
                      {m.name} ({m.path})
                    </option>
                  ))
                )}
              </select>
            </div>

            {/* Quick Daily Journal Append */}
            <form onSubmit={(e) => void handleAppendDaily(e)} className="rounded-xl border bg-white p-3 space-y-2 dark:bg-[#111520]">
              <div className="flex items-center gap-1.5 text-xs font-semibold">
                <Calendar className="h-3.5 w-3.5 text-amber-500" />
                Quick Daily Journal
              </div>
              <textarea
                rows={2}
                value={dailyEntry}
                onChange={(e) => setDailyEntry(e.target.value)}
                placeholder="Log progress, insight, or next action..."
                className="w-full rounded-lg border bg-slate-50 p-2 text-xs outline-none focus:border-indigo-500 dark:bg-slate-900"
              />
              <div className="flex items-center justify-between gap-2">
                <select
                  value={dailySection}
                  onChange={(e) => setDailySection(e.target.value as typeof dailySection)}
                  className="rounded-lg border bg-slate-50 px-2 py-1 text-[11px] dark:bg-slate-900"
                >
                  <option value="done">Done</option>
                  <option value="insights">Insights</option>
                  <option value="next">Next</option>
                  <option value="log">Log</option>
                </select>
                <button
                  type="submit"
                  disabled={submittingDaily || !dailyEntry.trim()}
                  className="rounded-lg bg-amber-600 px-3 py-1 text-[11px] font-medium text-white hover:bg-amber-500 disabled:opacity-40"
                >
                  Append Daily
                </button>
              </div>
            </form>

            {/* Vault Tree */}
            <div className="space-y-3">
              {[
                { label: 'research/', items: groupedNotes.research },
                { label: 'daily/', items: groupedNotes.daily },
                { label: 'other/', items: groupedNotes.other },
              ]
                .filter((g) => g.items.length > 0)
                .map((group) => (
                  <div key={group.label}>
                    <div className="mb-1 flex items-center gap-1.5 text-[11px] font-semibold text-slate-500">
                      <FolderTree className="h-3.5 w-3.5 text-indigo-500" />
                      {group.label} ({group.items.length})
                    </div>
                    <div className="space-y-0.5 pl-1">
                      {group.items.map((n) => (
                        <button
                          key={n.path}
                          onClick={() => void openNote(n.path)}
                          className={`block w-full truncate rounded-lg px-2 py-1.5 text-left text-xs transition-colors ${
                            selectedNotePath === n.path
                              ? 'bg-indigo-500/15 font-medium text-indigo-600 dark:text-indigo-300'
                              : 'text-slate-600 hover:bg-slate-200/60 dark:text-slate-300 dark:hover:bg-slate-800/60'
                          }`}
                          title={n.path}
                        >
                          {n.title || n.path.split('/').pop()}
                        </button>
                      ))}
                    </div>
                  </div>
                ))}
            </div>
          </aside>

          {/* Right: Hybrid Search + Note Preview */}
          <div className="flex flex-1 flex-col overflow-hidden">
            <form onSubmit={(e) => void handleKBSearch(e)} className="flex items-center gap-2 border-b bg-white px-5 py-3 dark:bg-[#10141e]">
              <div className="relative flex-1">
                <Search className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-400" />
                <input
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  placeholder="Hybrid search across Obsidian vault (BM25 + Qwen3-Embedding FAISS)..."
                  className="w-full rounded-xl border bg-slate-50 pl-9 pr-3 py-2 text-xs outline-none focus:border-indigo-500 dark:bg-slate-900"
                />
              </div>
              <button
                type="submit"
                disabled={searchingKB}
                className="rounded-xl bg-indigo-600 px-4 py-2 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
              >
                {searchingKB ? 'Searching...' : 'Search KB'}
              </button>
            </form>

            <div className="flex-1 overflow-y-auto p-5 space-y-5">
              {searchHits.length > 0 && (
                <div className="space-y-2">
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-semibold text-slate-500">
                      Search Results ({searchHits.length})
                    </span>
                    {searchMode && (
                      <span className="rounded-full bg-indigo-500/10 px-2 py-0.5 font-mono text-[10px] text-indigo-600 dark:text-indigo-300">
                        mode: {searchMode}
                      </span>
                    )}
                  </div>
                  <div className="grid grid-cols-1 gap-2 lg:grid-cols-2">
                    {searchHits.map((h, i) => (
                      <button
                        key={`${h.path}_${i}`}
                        onClick={() => void openNote(h.path, h.start_line, h.end_line)}
                        className="rounded-xl border bg-white p-3 text-left hover:border-indigo-500/50 dark:bg-[#10141e]"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="truncate text-xs font-semibold text-indigo-600 dark:text-indigo-300">
                            {h.title || h.path}
                          </span>
                          <span className="font-mono text-[10px] text-slate-400">
                            score {h.score.toFixed(2)}
                          </span>
                        </div>
                        <div className="mt-0.5 truncate font-mono text-[10px] text-slate-400">
                          {h.path}
                          {h.heading ? ` § ${h.heading}` : ''}
                          {h.start_line !== undefined ? ` (L${h.start_line}-${h.end_line ?? h.start_line})` : ''}
                        </div>
                        <p className="mt-1.5 line-clamp-2 text-[11px] text-slate-600 dark:text-slate-300">{h.snippet}</p>
                      </button>
                    ))}
                  </div>
                </div>
              )}

              {/* Note Markdown Preview */}
              <div className="rounded-2xl border bg-white p-5 dark:bg-[#10141e]">
                <div className="mb-3 flex flex-wrap items-center justify-between gap-2 border-b pb-3">
                  <div>
                    <h2 className="text-base font-semibold">{noteTitle || 'Select a note to preview'}</h2>
                    {selectedNotePath && (
                      <div className="font-mono text-[11px] text-slate-400">{selectedNotePath}</div>
                    )}
                  </div>
                  {selectedNotePath && (
                    <button
                      onClick={() => injectToChat(`@kb Please read and summarize [[${selectedNotePath}]] `)}
                      className="rounded-lg border border-indigo-500/40 bg-indigo-500/10 px-3 py-1 text-xs font-medium text-indigo-600 dark:text-indigo-300"
                    >
                      Reference in Chat
                    </button>
                  )}
                </div>

                {noteFrontmatter && Object.keys(noteFrontmatter).length > 0 && (
                  <div className="mb-4 flex flex-wrap gap-1.5">
                    {Object.entries(noteFrontmatter).map(([k, v]) => (
                      <span
                        key={k}
                        className="rounded-md bg-slate-100 px-2 py-0.5 font-mono text-[10px] text-slate-600 dark:bg-slate-800 dark:text-slate-300"
                      >
                        {k}: {Array.isArray(v) ? v.join(', ') : String(v)}
                      </span>
                    ))}
                  </div>
                )}

                {loadingNote ? (
                  <div className="py-8 text-center text-xs text-slate-400">Loading note...</div>
                ) : noteContent ? (
                  <div className="prose prose-sm max-w-none dark:prose-invert">
                    <ReactMarkdown
                      remarkPlugins={[remarkGfm]}
                      components={{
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
                            : api.kbAssetUrl(rawSrc, selectedNotePath || undefined, selectedMount || undefined);
                          const parsed = parseObsidianImageAlt(alt);
                          const isInlineSmall =
                            parsed.isFormula || (parsed.width !== undefined && parsed.width <= 80);

                          if (isInlineSmall) {
                            return (
                              <img
                                src={resolvedSrc}
                                alt={parsed.label || 'formula'}
                                style={
                                  parsed.isFormula && parsed.width
                                    ? { height: `${Math.max(14, Math.min(parsed.width, 64))}px`, width: 'auto' }
                                    : parsed.width
                                      ? { width: `${parsed.width}px`, height: parsed.height ? `${parsed.height}px` : 'auto' }
                                      : undefined
                                }
                                className="inline-block align-middle mx-0.5 my-0 rounded px-1 py-0.5 dark:bg-white/95"
                              />
                            );
                          }

                          return (
                            <img
                              src={resolvedSrc}
                              alt={parsed.label || rawSrc.split('/').pop() || 'Knowledge base image'}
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
                                      maxWidth: '100%',
                                      width: `${parsed.width}px`,
                                      height: parsed.height ? `${parsed.height}px` : 'auto',
                                    }
                                  : undefined
                              }
                              className="my-3 max-w-full rounded-xl border bg-white/95 p-1 shadow-sm cursor-zoom-in transition-transform hover:opacity-95"
                            />
                          );
                        },
                      }}
                    >
                      {normalizeObsidianMarkdown(noteContent)}
                    </ReactMarkdown>
                  </div>
                ) : (
                  <div className="py-12 text-center text-xs text-slate-400">
                    Browse research/ or daily/ on the left, or run a hybrid search above.
                  </div>
                )}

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
                      className="max-h-[90vh] max-w-[90vw] rounded-xl bg-white p-2 object-contain shadow-2xl"
                    />
                  </div>
                )}
              </div>
            </div>
          </div>
        </div>
      ) : (
        /* Multi-Layer Memory CRUD Tab */
        <div className="flex-1 overflow-y-auto p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap items-center gap-2">
              <div className="relative">
                <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-400" />
                <input
                  value={memQuery}
                  onChange={(e) => setMemQuery(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') void loadMemories();
                  }}
                  placeholder="Search memories..."
                  className="rounded-xl border bg-white pl-8 pr-3 py-1.5 text-xs outline-none focus:border-indigo-500 dark:bg-[#10141e]"
                />
              </div>
              <select
                value={memLayer}
                onChange={(e) => setMemLayer(e.target.value)}
                className="rounded-xl border bg-white px-2.5 py-1.5 text-xs outline-none dark:bg-[#10141e]"
              >
                <option value="all">All Layers</option>
                <option value="episodic">Episodic</option>
                <option value="user_profile">User Profile</option>
                <option value="project">Project</option>
                <option value="working">Working</option>
                <option value="kb_archive">KB Archive</option>
              </select>
              <button
                onClick={() => void loadMemories()}
                className="rounded-xl border bg-white px-3 py-1.5 text-xs hover:bg-slate-100 dark:bg-[#10141e] dark:hover:bg-slate-800"
              >
                Search
              </button>
            </div>
            <button
              onClick={() => {
                setEditingMemory(null);
                setMemForm({ layer: 'episodic', title: '', content: '', scope_cwd: cwd, pinned: false });
                setNewMemoryOpen(true);
              }}
              className="flex items-center gap-1.5 rounded-xl bg-indigo-600 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-indigo-500"
            >
              <Plus className="h-3.5 w-3.5" />
              Add Memory
            </button>
          </div>

          <div className="overflow-hidden rounded-2xl border bg-white dark:bg-[#10141e]">
            <table className="w-full text-left text-xs">
              <thead className="border-b bg-slate-50 text-[11px] uppercase tracking-wider text-slate-400 dark:bg-slate-900/70">
                <tr>
                  <th className="px-4 py-2.5">Title & Content</th>
                  <th className="px-3 py-2.5">Layer</th>
                  <th className="px-3 py-2.5">Scope</th>
                  <th className="px-3 py-2.5">Stats</th>
                  <th className="px-4 py-2.5 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y">
                {loadingMem ? (
                  <tr>
                    <td colSpan={5} className="px-4 py-8 text-center text-slate-400">
                      Loading memories...
                    </td>
                  </tr>
                ) : memories.length === 0 ? (
                  <tr>
                    <td colSpan={5} className="px-4 py-10 text-center text-slate-400">
                      No memories found.
                    </td>
                  </tr>
                ) : (
                  memories.map((m) => (
                    <tr key={m.id} className="hover:bg-slate-50/60 dark:hover:bg-slate-900/30">
                      <td className="px-4 py-3 max-w-md">
                        <div className="flex items-center gap-1.5 font-semibold text-slate-800 dark:text-slate-100">
                          {m.pinned && <Pin className="h-3 w-3 text-amber-500 shrink-0" />}
                          <span>{m.title}</span>
                        </div>
                        <div className="mt-1 line-clamp-2 text-[11px] text-slate-500 dark:text-slate-400">
                          {m.content}
                        </div>
                      </td>
                      <td className="px-3 py-3">
                        <span className="rounded-md bg-indigo-500/10 px-2 py-0.5 font-mono text-[10px] text-indigo-600 dark:text-indigo-300">
                          {m.layer}
                        </span>
                      </td>
                      <td className="px-3 py-3 font-mono text-[11px] text-slate-400 max-w-[160px] truncate">
                        {m.scope_cwd || 'global'}
                      </td>
                      <td className="px-3 py-3 font-mono text-[11px] text-slate-500">
                        hits: {m.hit_count} • conf: {m.confidence.toFixed(2)}
                      </td>
                      <td className="px-4 py-3 text-right">
                        <div className="inline-flex items-center gap-1">
                          <button
                            onClick={() => void handleTogglePinMemory(m)}
                            title={m.pinned ? 'Unpin' : 'Pin'}
                            className={`rounded p-1.5 ${
                              m.pinned ? 'bg-amber-500/15 text-amber-500' : 'text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800'
                            }`}
                          >
                            <Pin className="h-3.5 w-3.5" />
                          </button>
                          <button
                            onClick={() => {
                              setEditingMemory(m);
                              setMemForm({
                                layer: (m.layer as MemoryLayer) || 'episodic',
                                title: m.title,
                                content: m.content,
                                scope_cwd: m.scope_cwd || '',
                                pinned: m.pinned,
                              });
                              setNewMemoryOpen(true);
                            }}
                            title="Edit"
                            className="rounded p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-700 dark:hover:bg-slate-800"
                          >
                            <Pencil className="h-3.5 w-3.5" />
                          </button>
                          <button
                            onClick={() => void handleArchiveMemoryToKB(m)}
                            title="Archive to Obsidian KB"
                            className="rounded p-1.5 text-slate-400 hover:bg-indigo-500/10 hover:text-indigo-500"
                          >
                            <Archive className="h-3.5 w-3.5" />
                          </button>
                          <button
                            onClick={() => void handleDeleteMemory(m)}
                            title="Delete"
                            className="rounded p-1.5 text-slate-400 hover:bg-rose-500/10 hover:text-rose-500"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* New Note Modal */}
      {newNoteOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 backdrop-blur-sm">
          <form
            onSubmit={(e) => void handleCreateNote(e)}
            className="w-full max-w-lg rounded-2xl border bg-white p-5 shadow-2xl dark:bg-[#10141e] space-y-3"
          >
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold">Create Obsidian Note</h3>
              <button type="button" onClick={() => setNewNoteOpen(false)} className="text-slate-400">
                <X className="h-4 w-4" />
              </button>
            </div>
            <input
              required
              value={newNotePath}
              onChange={(e) => setNewNotePath(e.target.value)}
              placeholder="research/my-note.md"
              className="w-full rounded-xl border bg-slate-50 px-3 py-1.5 font-mono text-xs dark:bg-slate-900"
            />
            <input
              required
              value={newNoteTitle}
              onChange={(e) => setNewNoteTitle(e.target.value)}
              placeholder="Note Title"
              className="w-full rounded-xl border bg-slate-50 px-3 py-1.5 text-xs dark:bg-slate-900"
            />
            <div className="grid grid-cols-2 gap-2">
              <input
                value={newNoteCategory}
                onChange={(e) => setNewNoteCategory(e.target.value)}
                placeholder="Category"
                className="rounded-xl border bg-slate-50 px-3 py-1.5 text-xs dark:bg-slate-900"
              />
              <input
                value={newNoteTags}
                onChange={(e) => setNewNoteTags(e.target.value)}
                placeholder="Tags (comma-separated)"
                className="rounded-xl border bg-slate-50 px-3 py-1.5 text-xs dark:bg-slate-900"
              />
            </div>
            <textarea
              rows={5}
              value={newNoteBody}
              onChange={(e) => setNewNoteBody(e.target.value)}
              placeholder="Markdown body..."
              className="w-full rounded-xl border bg-slate-50 p-2.5 text-xs dark:bg-slate-900"
            />
            <div className="flex justify-end gap-2">
              <button type="button" onClick={() => setNewNoteOpen(false)} className="rounded-xl border px-3 py-1.5 text-xs">
                Cancel
              </button>
              <button type="submit" className="rounded-xl bg-indigo-600 px-4 py-1.5 text-xs font-medium text-white">
                Create Note
              </button>
            </div>
          </form>
        </div>
      )}

      {/* Add/Edit Memory Modal */}
      {newMemoryOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 backdrop-blur-sm">
          <form
            onSubmit={(e) => void handleSaveMemory(e)}
            className="w-full max-w-lg rounded-2xl border bg-white p-5 shadow-2xl dark:bg-[#10141e] space-y-3"
          >
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold">{editingMemory ? 'Edit Memory' : 'Add Memory'}</h3>
              <button type="button" onClick={() => setNewMemoryOpen(false)} className="text-slate-400">
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="grid grid-cols-2 gap-2">
              <select
                value={memForm.layer}
                onChange={(e) => setMemForm((f) => ({ ...f, layer: e.target.value as MemoryLayer }))}
                className="rounded-xl border bg-slate-50 px-3 py-1.5 text-xs dark:bg-slate-900"
              >
                <option value="episodic">episodic</option>
                <option value="user_profile">user_profile</option>
                <option value="project">project</option>
                <option value="working">working</option>
                <option value="kb_archive">kb_archive</option>
              </select>
              <input
                value={memForm.scope_cwd}
                onChange={(e) => setMemForm((f) => ({ ...f, scope_cwd: e.target.value }))}
                placeholder="Scope CWD (optional)"
                className="rounded-xl border bg-slate-50 px-3 py-1.5 font-mono text-xs dark:bg-slate-900"
              />
            </div>
            <input
              required
              value={memForm.title}
              onChange={(e) => setMemForm((f) => ({ ...f, title: e.target.value }))}
              placeholder="Rule / lesson title"
              className="w-full rounded-xl border bg-slate-50 px-3 py-1.5 text-xs dark:bg-slate-900"
            />
            <textarea
              required
              rows={4}
              value={memForm.content}
              onChange={(e) => setMemForm((f) => ({ ...f, content: e.target.value }))}
              placeholder="Detailed trigger, correct action, and pitfall..."
              className="w-full rounded-xl border bg-slate-50 p-2.5 text-xs dark:bg-slate-900"
            />
            <label className="flex items-center gap-2 text-xs">
              <input
                type="checkbox"
                checked={memForm.pinned}
                onChange={(e) => setMemForm((f) => ({ ...f, pinned: e.target.checked }))}
              />
              Pin high-priority memory
            </label>
            <div className="flex justify-end gap-2">
              <button type="button" onClick={() => setNewMemoryOpen(false)} className="rounded-xl border px-3 py-1.5 text-xs">
                Cancel
              </button>
              <button type="submit" className="rounded-xl bg-indigo-600 px-4 py-1.5 text-xs font-medium text-white">
                Save
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
};
