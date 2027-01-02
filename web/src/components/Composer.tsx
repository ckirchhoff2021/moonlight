import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  BookOpen,
  Compass,
  Cpu,
  FileText,
  Flame,
  Loader2,
  Mic,
  Minimize2,
  Paperclip,
  SearchCheck,
  Send,
  Sparkles,
  Square,
  Target,
  Terminal,
  UploadCloud,
  Users,
  X,
  Zap,
} from 'lucide-react';
import { api } from '../lib/api';
import { WavVoiceRecorder } from '../lib/audioRecorder';
import { useApp } from '../lib/store';
import type { AttachmentRef, EngineKind, PermissionMode } from '../lib/types';
import { SLASH_WORKFLOWS, matchSlashWorkflow } from '../lib/workflows';

interface SuggestionItem {
  id: string;
  label: string;
  description: string;
  insertText: string;
  executeImmediately?: () => Promise<void> | void;
  kind: 'workflow' | 'slash' | 'cli' | 'skill' | 'service' | 'file' | 'kb' | 'memory';
  workflowName?: string;
}

export const Composer: React.FC = () => {
  const {
    activeSessionId,
    composerDraft,
    setComposerDraft,
    sendChatMessage,
    cancelActiveTurn,
    streamTurn,
    clis,
    skills,
    services,
    sessionFiles,
    contextStats,
    cwd,
    createNewSession,
    updateActiveSession,
    compactActiveSession,
    refreshServicesAndMemory,
    refreshTasks,
    pushToast,
    setPage,
  } = useApp();

  const [attachments, setAttachments] = useState<AttachmentRef[]>([]);
  const [uploading, setUploading] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const [selectedIdx, setSelectedIdx] = useState(0);
  const [dismissedPopup, setDismissedPopup] = useState(false);
  const [compactingBanner, setCompactingBanner] = useState(false);
  const [dismissedWarningKey, setDismissedWarningKey] = useState<string | null>(null);

  // SenseVoice voice input state
  const [voiceState, setVoiceState] = useState<'idle' | 'recording' | 'transcribing'>('idle');
  const [voiceLevel, setVoiceLevel] = useState(0);
  const [voiceSeconds, setVoiceSeconds] = useState(0);
  const [voiceLang, setVoiceLang] = useState<'auto' | 'zh' | 'en'>('auto');
  const recorderRef = useRef<WavVoiceRecorder | null>(null);

  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const composerDraftRef = useRef(composerDraft);
  composerDraftRef.current = composerDraft;

  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 180)}px`;
  }, [composerDraft]);

  useEffect(() => {
    return () => {
      recorderRef.current?.cancel();
      recorderRef.current = null;
    };
  }, []);

  const isGenerating = streamTurn?.status === 'running';

  const warningKey =
    contextStats?.should_compact && activeSessionId
      ? `${activeSessionId}:${contextStats.status}:${contextStats.compacted_times}`
      : null;
  const showCompactAlert = Boolean(warningKey && dismissedWarningKey !== warningKey);

  const handleBannerCompact = async () => {
    setCompactingBanner(true);
    try {
      await compactActiveSession();
    } finally {
      setCompactingBanner(false);
    }
  };

  const formatDuration = (sec: number) => {
    const s = Math.max(0, Math.floor(sec));
    const mm = String(Math.floor(s / 60)).padStart(2, '0');
    const ss = String(s % 60).padStart(2, '0');
    return `${mm}:${ss}`;
  };

  const handleStartVoice = async () => {
    if (voiceState !== 'idle') return;
    try {
      const rec = new WavVoiceRecorder();
      recorderRef.current = rec;
      setVoiceLevel(0);
      setVoiceSeconds(0);
      await rec.start(({ level, durationSec }) => {
        setVoiceLevel(level);
        setVoiceSeconds(durationSec);
      });
      setVoiceState('recording');
    } catch (err) {
      recorderRef.current?.cancel();
      recorderRef.current = null;
      setVoiceState('idle');
      pushToast(
        'error',
        err instanceof Error
          ? `Microphone access failed: ${err.message}`
          : 'Unable to access microphone',
      );
    }
  };

  const handleCancelVoice = () => {
    recorderRef.current?.cancel();
    recorderRef.current = null;
    setVoiceState('idle');
    setVoiceLevel(0);
    setVoiceSeconds(0);
  };

  const handleStopAndTranscribeVoice = async () => {
    if (voiceState !== 'recording' || !recorderRef.current) return;
    const rec = recorderRef.current;
    recorderRef.current = null;
    setVoiceState('transcribing');
    setVoiceLevel(0);
    try {
      const recorded = await rec.stop();
      if (recorded.durationSec < 0.25) {
        pushToast('info', 'Recording too short — hold or speak a bit longer');
        setVoiceState('idle');
        return;
      }
      const res = await api.transcribeVoice(recorded.blob, {
        language: voiceLang,
        executionMode: 'auto',
        filename: 'voice_input.wav',
      });
      const transcript = (res.text || '').trim();
      if (!transcript) {
        pushToast('info', 'No speech detected by SenseVoice');
      } else {
        const cur = composerDraftRef.current;
        const needsSpace = cur.length > 0 && !/[\s\n]$/.test(cur);
        const nextText = `${cur}${needsSpace ? ' ' : ''}${transcript}`;
        setComposerDraft(nextText);
        window.requestAnimationFrame(() => {
          const el = textareaRef.current;
          if (el) {
            el.focus();
            el.selectionStart = nextText.length;
            el.selectionEnd = nextText.length;
            el.style.height = 'auto';
            el.style.height = `${Math.min(el.scrollHeight, 180)}px`;
          }
        });
        const secStr = res.latency_ms ? `${(res.latency_ms / 1000).toFixed(1)}s` : '';
        const modeTag = res.execution_mode === 'code' ? 'SenseVoice direct' : 'SenseVoice :8101';
        pushToast(
          'success',
          `Transcribed${secStr ? ` in ${secStr}` : ''} (${res.language || voiceLang} · ${modeTag})`,
        );
      }
    } catch (err) {
      pushToast(
        'error',
        err instanceof Error ? err.message : 'SenseVoice transcription failed',
      );
    } finally {
      setVoiceState('idle');
      setVoiceSeconds(0);
    }
  };

  const slashCommands: SuggestionItem[] = useMemo(
    () => [
      ...SLASH_WORKFLOWS.map<SuggestionItem>((wf) => ({
        id: `wf_${wf.name}`,
        label: `${wf.command} `,
        description: `${wf.badge} — ${wf.description}`,
        insertText: `${wf.command} `,
        kind: 'workflow',
        workflowName: wf.name,
      })),
      {
        id: 'slash_mode_plan',
        label: '/mode plan',
        description: 'Switch to read-only planning mode',
        insertText: '/mode plan',
        kind: 'slash',
        executeImmediately: () => updateActiveSession({ mode: 'plan' }),
      },
      {
        id: 'slash_mode_accept',
        label: '/mode accept-edits',
        description: 'Auto-approve workspace edits, ask on risky shell/CLI',
        insertText: '/mode accept-edits',
        kind: 'slash',
        executeImmediately: () => updateActiveSession({ mode: 'accept-edits' }),
      },
      {
        id: 'slash_mode_auto',
        label: '/mode auto',
        description: 'Full auto mode (dangerous blacklist still blocked)',
        insertText: '/mode auto',
        kind: 'slash',
        executeImmediately: () => updateActiveSession({ mode: 'auto' }),
      },
      {
        id: 'slash_engine_deepagents',
        label: '/engine deepagents',
        description: 'Switch runtime engine to deepagents',
        insertText: '/engine deepagents',
        kind: 'slash',
        executeImmediately: () => updateActiveSession({ engine: 'deepagents' }),
      },
      {
        id: 'slash_engine_native',
        label: '/engine native',
        description: 'Switch runtime engine to lightweight native ReAct',
        insertText: '/engine native',
        kind: 'slash',
        executeImmediately: () => updateActiveSession({ engine: 'native' }),
      },
      {
        id: 'slash_model',
        label: '/model ',
        description: 'Set model override (e.g. local_qwen/qwen35-9b)',
        insertText: '/model ',
        kind: 'slash',
      },
      {
        id: 'slash_dispatch',
        label: '/dispatch ',
        description: 'Dispatch task to external CLI (e.g. /dispatch codex "...")',
        insertText: '/dispatch ',
        kind: 'slash',
      },
      {
        id: 'slash_skill',
        label: '/skill ',
        description: 'Invoke a local skill by name',
        insertText: '/skill ',
        kind: 'slash',
      },
      {
        id: 'slash_service',
        label: '/service ',
        description: 'Target an offline inference service',
        insertText: '/service ',
        kind: 'slash',
      },
      {
        id: 'slash_kb',
        label: '/kb ',
        description: 'Query Obsidian knowledge base',
        insertText: '/kb ',
        kind: 'slash',
      },
      {
        id: 'slash_daily',
        label: '/daily ',
        description: 'Append entry to today Obsidian daily journal',
        insertText: '/daily ',
        kind: 'slash',
      },
      {
        id: 'slash_learn',
        label: '/learn',
        description: 'Reflect on this session into L1 evolution proposals',
        insertText: '/learn',
        kind: 'slash',
        executeImmediately: async () => {
          if (!activeSessionId) return;
          const res = await api.triggerReflect(activeSessionId);
          pushToast('success', `Generated ${res.proposals?.length ?? 0} L1 reflection proposal(s)`);
        },
      },
      {
        id: 'slash_evolve',
        label: '/evolve',
        description: 'Open Self-Evolution workspace',
        insertText: '/evolve',
        kind: 'slash',
        executeImmediately: () => setPage('evolution'),
      },
      {
        id: 'slash_compact',
        label: '/compact',
        description: 'Summarize older turns to save context tokens',
        insertText: '/compact',
        kind: 'slash',
        executeImmediately: () => compactActiveSession(),
      },
      {
        id: 'slash_clear',
        label: '/clear',
        description: 'Start a fresh session in current workspace',
        insertText: '/clear',
        kind: 'slash',
        executeImmediately: async () => {
          await createNewSession();
        },
      },
    ],
    [activeSessionId, compactActiveSession, createNewSession, pushToast, setPage, updateActiveSession],
  );

  const mentionItems: SuggestionItem[] = useMemo(() => {
    const items: SuggestionItem[] = [
      {
        id: 'ref_kb',
        label: '@kb ',
        description: 'Reference Obsidian knowledge base notes',
        insertText: '@kb ',
        kind: 'kb',
      },
      {
        id: 'ref_memory',
        label: '@memory ',
        description: 'Recall from multi-layer episodic/user memory',
        insertText: '@memory ',
        kind: 'memory',
      },
      {
        id: 'ref_file',
        label: '@file:',
        description: 'Reference a file in the current workspace',
        insertText: '@file:',
        kind: 'file',
      },
    ];

    for (const c of clis) {
      items.push({
        id: `cli_${c.name}`,
        label: `@${c.name}`,
        description: `${c.description || c.category} (${c.available ? 'ready' : 'unavailable'})`,
        insertText: `@${c.name} `,
        kind: 'cli',
      });
    }
    for (const s of skills) {
      items.push({
        id: `skill_${s.name}`,
        label: `@skill:${s.name}`,
        description: s.description || s.category,
        insertText: `@skill:${s.name} `,
        kind: 'skill',
      });
    }
    for (const svc of services) {
      items.push({
        id: `svc_${svc.id}`,
        label: `@service:${svc.id}`,
        description: `${svc.model_name} (:${svc.port}, ${svc.status})`,
        insertText: `@service:${svc.id} `,
        kind: 'service',
      });
    }
    for (const f of sessionFiles?.files || []) {
      items.push({
        id: `file_${f.path}`,
        label: `@file:${f.path}`,
        description: `Modified file (${f.status})`,
        insertText: `@file:${f.path} `,
        kind: 'file',
      });
    }
    return items;
  }, [clis, services, sessionFiles?.files, skills]);

  const activeWorkflowMatch = useMemo(() => matchSlashWorkflow(composerDraft), [composerDraft]);

  const activeSuggestions = useMemo(() => {
    if (dismissedPopup) return [];
    const text = composerDraft;
    if (text.startsWith('/') && !text.includes('\n')) {
      const q = text.toLowerCase();
      return slashCommands
        .filter((c) => c.label.toLowerCase().includes(q) || c.description.toLowerCase().includes(q))
        .slice(0, 12);
    }
    const match = /(?:^|\s)(@[^\s]*)$/.exec(text);
    if (match) {
      const token = match[1].toLowerCase();
      return mentionItems.filter((m) => m.label.toLowerCase().includes(token)).slice(0, 10);
    }
    return [];
  }, [composerDraft, dismissedPopup, mentionItems, slashCommands]);

  const applySuggestion = async (item: SuggestionItem) => {
    if (item.kind === 'slash' || item.kind === 'workflow') {
      if (item.executeImmediately) {
        setComposerDraft('');
        setDismissedPopup(true);
        try {
          await item.executeImmediately();
        } catch (err) {
          pushToast('error', err instanceof Error ? err.message : 'Command failed');
        }
        return;
      }
      setComposerDraft(item.insertText);
    } else {
      setComposerDraft(composerDraft.replace(/(?:^|\s)@[^\s]*$/, (full) => {
        const leading = full.startsWith(' ') ? ' ' : '';
        return `${leading}${item.insertText}`;
      }));
    }
    setDismissedPopup(true);
    textareaRef.current?.focus();
  };

  const handleUploadFiles = async (files: FileList | File[]) => {
    const arr = Array.from(files);
    if (arr.length === 0) return;
    setUploading(true);
    try {
      let sid = activeSessionId;
      if (!sid) {
        const created = await createNewSession();
        if (!created) return;
        sid = created.id;
      }
      for (const file of arr) {
        const uploaded = await api.uploadAttachment(sid, file);
        setAttachments((prev) => [
          ...prev,
          {
            id: uploaded.id,
            filename: uploaded.filename,
            path: uploaded.path,
            mime_type: uploaded.mime_type,
          },
        ]);
      }
      pushToast('success', `Uploaded ${arr.length} file(s)`);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Upload failed');
    } finally {
      setUploading(false);
    }
  };

  const handleSend = async () => {
    const trimmed = composerDraft.trim();
    if (!trimmed && attachments.length === 0) return;
    if (isGenerating) return;

    // Client-side slash command execution
    if (trimmed === '/compact') {
      setComposerDraft('');
      await compactActiveSession();
      return;
    }
    if (trimmed === '/learn') {
      if (!activeSessionId) {
        pushToast('info', 'Start a session first before running /learn');
        return;
      }
      setComposerDraft('');
      try {
        const res = await api.triggerReflect(activeSessionId);
        pushToast('success', `L1 reflection created ${res.proposals?.length ?? 0} proposal(s)`);
      } catch (err) {
        pushToast('error', err instanceof Error ? err.message : '/learn failed');
      }
      return;
    }
    if (trimmed === '/clear') {
      setComposerDraft('');
      await createNewSession();
      return;
    }
    if (trimmed === '/evolve') {
      setComposerDraft('');
      setPage('evolution');
      return;
    }
    if (trimmed.startsWith('/mode ')) {
      const m = trimmed.slice(6).trim() as PermissionMode;
      if (m === 'plan' || m === 'accept-edits' || m === 'auto') {
        setComposerDraft('');
        await updateActiveSession({ mode: m });
        pushToast('success', `Mode switched to ${m}`);
        return;
      }
    }
    if (trimmed.startsWith('/engine ')) {
      const e = trimmed.slice(8).trim() as EngineKind;
      if (e === 'deepagents' || e === 'native') {
        setComposerDraft('');
        await updateActiveSession({ engine: e });
        pushToast('success', `Engine switched to ${e}`);
        return;
      }
    }
    if (trimmed.startsWith('/model ')) {
      const model = trimmed.slice(7).trim();
      setComposerDraft('');
      await updateActiveSession({ model_override: model || null });
      pushToast('success', model ? `Model set to ${model}` : 'Model reset to default');
      return;
    }
    if (trimmed.startsWith('/daily ')) {
      const entry = trimmed.slice(7).trim();
      if (entry) {
        setComposerDraft('');
        try {
          const res = await api.appendDailyKB(entry, 'done');
          pushToast('success', `Appended to daily journal${res.path ? ` (${res.path})` : ''}`);
        } catch (err) {
          pushToast('error', err instanceof Error ? err.message : 'Failed to append daily journal');
        }
        return;
      }
    }
    if (trimmed === '/dispatch') {
      pushToast('info', 'Usage: /dispatch <cli_name> <prompt>');
      return;
    }
    if (trimmed === '/service') {
      pushToast('info', 'Usage: /service <service_id> <start|stop|preload|unload>');
      return;
    }
    if (trimmed === '/kb') {
      pushToast('info', 'Usage: /kb <query>');
      return;
    }
    if (trimmed === '/skill') {
      pushToast('info', 'Usage: /skill <skill_name> [task]');
      return;
    }
    if (trimmed.startsWith('/dispatch ')) {
      const rest = trimmed.slice(10).trim();
      const spaceIdx = rest.indexOf(' ');
      if (spaceIdx <= 0) {
        pushToast('info', 'Usage: /dispatch <cli_name> <prompt>');
        return;
      }
      const cliName = rest.slice(0, spaceIdx).trim();
      const prompt = rest.slice(spaceIdx + 1).trim();
      if (!prompt) {
        pushToast('info', 'Usage: /dispatch <cli_name> <prompt>');
        return;
      }
      setComposerDraft('');
      try {
        const res = await api.dispatchCLI({
          cli_name: cliName,
          prompt_or_args: prompt,
          cwd,
          session_id: activeSessionId || undefined,
          background: true,
        });
        await refreshTasks();
        pushToast('success', `Dispatched ${cliName} (Task ${res.task_id})`);
      } catch (err) {
        pushToast('error', err instanceof Error ? err.message : 'Dispatch failed');
      }
      return;
    }
    if (trimmed.startsWith('/service ')) {
      const parts = trimmed.slice(9).trim().split(/\s+/);
      const serviceId = parts[0];
      const action = (parts[1] || 'start') as 'start' | 'stop' | 'preload' | 'unload';
      if (!serviceId || !['start', 'stop', 'preload', 'unload'].includes(action)) {
        pushToast('info', 'Usage: /service <service_id> <start|stop|preload|unload>');
        return;
      }
      setComposerDraft('');
      try {
        await api.serviceAction(serviceId, action);
        await refreshServicesAndMemory();
        pushToast('success', `Service ${serviceId}: ${action} requested`);
      } catch (err) {
        pushToast('error', err instanceof Error ? err.message : `Service ${action} failed`);
      }
      return;
    }
    if (trimmed.startsWith('/kb ')) {
      const query = trimmed.slice(4).trim();
      if (!query) {
        pushToast('info', 'Usage: /kb <query>');
        return;
      }
      setComposerDraft('');
      try {
        const res = await api.searchKB(query, undefined, 5);
        const top = res.hits?.[0];
        if (top) {
          pushToast(
            'success',
            `KB (${res.mode || 'hybrid'}): ${res.hits.length} hit(s) — top: ${top.title || top.path}`,
          );
          await sendChatMessage(`@kb ${query}`);
        } else {
          pushToast('info', `No KB matches for "${query}"`);
        }
      } catch (err) {
        pushToast('error', err instanceof Error ? err.message : 'KB query failed');
      }
      return;
    }
    if (trimmed.startsWith('/skill ')) {
      const rest = trimmed.slice(7).trim();
      if (!rest) {
        pushToast('info', 'Usage: /skill <skill_name> [task]');
        return;
      }
      const spaceIdx = rest.indexOf(' ');
      const skillName = spaceIdx > 0 ? rest.slice(0, spaceIdx).trim() : rest;
      const taskText = spaceIdx > 0 ? rest.slice(spaceIdx + 1).trim() : '';
      const matched = skills.find((s) => s.name.toLowerCase() === skillName.toLowerCase());
      if (!matched) {
        pushToast('error', `Unknown skill "${skillName}"`);
        return;
      }
      setComposerDraft('');
      if (!taskText) {
        pushToast('info', `Loaded @skill:${matched.name} — describe your task to run it.`);
        setComposerDraft(`@skill:${matched.name} `);
        return;
      }
      await sendChatMessage(`@skill:${matched.name} ${taskText}`);
      return;
    }

    const toSend = trimmed;
    const filesToSend = [...attachments];
    setComposerDraft('');
    setAttachments([]);
    setDismissedPopup(false);
    await sendChatMessage(toSend, filesToSend.length > 0 ? filesToSend : undefined);
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (activeSuggestions.length > 0) {
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        setSelectedIdx((i) => (i + 1) % activeSuggestions.length);
        return;
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault();
        setSelectedIdx((i) => (i - 1 + activeSuggestions.length) % activeSuggestions.length);
        return;
      }
      if (e.key === 'Tab' || (e.key === 'Enter' && !e.shiftKey)) {
        e.preventDefault();
        const item = activeSuggestions[selectedIdx] || activeSuggestions[0];
        if (item) void applySuggestion(item);
        return;
      }
      if (e.key === 'Escape') {
        e.preventDefault();
        setDismissedPopup(true);
        return;
      }
    }

    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      void handleSend();
    }
  };

  const iconForWorkflow = (name?: string) => {
    switch (name) {
      case 'goal':
        return <Target className="h-3.5 w-3.5 text-emerald-500 shrink-0" />;
      case 'teamwork':
        return <Users className="h-3.5 w-3.5 text-violet-400 shrink-0" />;
      case 'plan':
        return <Compass className="h-3.5 w-3.5 text-sky-400 shrink-0" />;
      case 'grill-me':
        return <Flame className="h-3.5 w-3.5 text-amber-400 shrink-0" />;
      case 'boost':
        return <Zap className="h-3.5 w-3.5 text-fuchsia-400 shrink-0" />;
      case 'review':
        return <SearchCheck className="h-3.5 w-3.5 text-teal-400 shrink-0" />;
      default:
        return <Sparkles className="h-3.5 w-3.5 text-indigo-400 shrink-0" />;
    }
  };

  const iconForKind = (item: SuggestionItem) => {
    if (item.kind === 'workflow') return iconForWorkflow(item.workflowName);
    switch (item.kind) {
      case 'cli':
        return <Terminal className="h-3.5 w-3.5 text-emerald-500" />;
      case 'skill':
        return <Sparkles className="h-3.5 w-3.5 text-violet-500" />;
      case 'service':
        return <Cpu className="h-3.5 w-3.5 text-amber-500" />;
      case 'kb':
      case 'memory':
        return <BookOpen className="h-3.5 w-3.5 text-indigo-500" />;
      default:
        return <FileText className="h-3.5 w-3.5 text-slate-400" />;
    }
  };

  const activateWorkflowChip = (command: string) => {
    const trimmed = composerDraft.trim();
    const existing = matchSlashWorkflow(trimmed);
    const body = existing ? existing.body : trimmed;
    setComposerDraft(body ? `${command} ${body}` : `${command} `);
    setDismissedPopup(true);
    textareaRef.current?.focus();
  };

  return (
    <div
      onDragOver={(e) => {
        e.preventDefault();
        setDragOver(true);
      }}
      onDragLeave={() => setDragOver(false)}
      onDrop={(e) => {
        e.preventDefault();
        setDragOver(false);
        if (e.dataTransfer.files?.length) {
          void handleUploadFiles(e.dataTransfer.files);
        }
      }}
      className="ml-header relative border-t px-4 py-3"
    >
      {dragOver && (
        <div className="absolute inset-2 z-30 flex items-center justify-center gap-2 rounded-2xl border-2 border-dashed border-indigo-500 bg-indigo-500/10 text-xs font-medium text-indigo-600 dark:text-indigo-300">
          <UploadCloud className="h-5 w-5" />
          Drop files here to attach to session
        </div>
      )}

      <div className="relative w-full">
        {/* Autocomplete Popup */}
        {activeSuggestions.length > 0 && (
          <div className="ml-card absolute bottom-full left-0 right-0 mb-2 z-30 max-h-72 overflow-y-auto rounded-xl border p-1.5 shadow-2xl">
            <div className="px-2 py-1 text-[10px] font-semibold uppercase tracking-wider opacity-55">
              {composerDraft.startsWith('/') ? 'Workflows & Slash Commands' : 'References (@file / @cli / @skill / @service / @kb / @memory)'}
            </div>
            {activeSuggestions.map((item, idx) => (
              <button
                key={item.id}
                onMouseDown={(e) => {
                  e.preventDefault();
                  void applySuggestion(item);
                }}
                className={`flex w-full items-center justify-between gap-3 rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors ${
                  idx === selectedIdx
                    ? 'ml-accent-soft'
                    : 'hover:bg-black/5 dark:hover:bg-white/5'
                }`}
              >
                <div className="flex items-center gap-2 min-w-0">
                  {iconForKind(item)}
                  <span className="font-mono font-semibold shrink-0">{item.label}</span>
                  <span className="truncate text-[11px] opacity-65">{item.description}</span>
                </div>
                <span className="text-[10px] opacity-45 shrink-0">
                  {item.kind === 'workflow' ? 'Workflow' : 'Tab'}
                </span>
              </button>
            ))}
          </div>
        )}

        {/* Context Length Compaction Reminder Banner */}
        {showCompactAlert && contextStats && (
          <div
            className={`mb-2 flex flex-wrap items-center justify-between gap-2 rounded-xl border px-3 py-2 text-xs ${
              contextStats.status === 'critical'
                ? 'border-rose-500/45 bg-rose-500/12 text-rose-400'
                : 'border-amber-500/45 bg-amber-500/12 text-amber-400'
            }`}
          >
            <div className="flex items-center gap-2 min-w-0">
              <AlertTriangle className="h-4 w-4 shrink-0" />
              <span className="truncate">
                Context window is{' '}
                <strong className="font-mono">{contextStats.usage_pct}%</strong> full (
                <span className="font-mono">
                  {contextStats.context_tokens.toLocaleString()} / {contextStats.context_limit.toLocaleString()}
                </span>{' '}
                tokens). Compact older turns to keep responses fast and accurate.
              </span>
            </div>
            <div className="flex items-center gap-1.5 shrink-0">
              <button
                type="button"
                disabled={compactingBanner}
                onClick={() => void handleBannerCompact()}
                className={`inline-flex items-center gap-1 rounded-lg px-2.5 py-1 text-[11px] font-semibold text-white transition-opacity hover:opacity-95 disabled:opacity-50 ${
                  contextStats.status === 'critical' ? 'bg-rose-600' : 'bg-amber-600'
                }`}
              >
                {compactingBanner ? (
                  <Loader2 className="h-3 w-3 animate-spin" />
                ) : (
                  <Minimize2 className="h-3 w-3" />
                )}
                <span>Compact Now</span>
              </button>
              <button
                type="button"
                onClick={() => setDismissedWarningKey(warningKey)}
                title="Dismiss reminder"
                className="rounded p-1 opacity-70 hover:opacity-100"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>
        )}

        {/* Voice Recording / SenseVoice Transcription Bar */}
        {voiceState !== 'idle' && (
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-rose-500/35 bg-rose-500/10 px-3 py-2 text-xs">
            {voiceState === 'recording' ? (
              <>
                <div className="flex items-center gap-2.5 min-w-0">
                  <span className="h-2.5 w-2.5 rounded-full bg-rose-500 animate-pulse shrink-0" />
                  <span className="font-semibold text-rose-400">Recording voice</span>
                  <span className="font-mono text-[11px] opacity-80">{formatDuration(voiceSeconds)}</span>
                  <div className="flex items-end gap-0.5 h-4">
                    {[0.35, 0.7, 1.0, 0.85, 0.55, 0.9, 0.45].map((mult, idx) => (
                      <span
                        key={idx}
                        className="w-1 rounded-full bg-rose-400 transition-all duration-75"
                        style={{
                          height: `${Math.max(20, Math.min(100, Math.round(voiceLevel * mult * 100 + 18)))}%`,
                        }}
                      />
                    ))}
                  </div>
                </div>
                <div className="flex items-center gap-1.5 shrink-0">
                  <select
                    value={voiceLang}
                    onChange={(e) => setVoiceLang(e.target.value as 'auto' | 'zh' | 'en')}
                    title="SenseVoice recognition language"
                    className="rounded-lg border px-1.5 py-1 text-[10.5px] font-medium outline-none ml-card"
                  >
                    <option value="auto">Auto</option>
                    <option value="zh">中文</option>
                    <option value="en">EN</option>
                  </select>
                  <button
                    type="button"
                    onClick={handleCancelVoice}
                    className="rounded-lg border px-2 py-1 text-[11px] opacity-80 hover:opacity-100 ml-card"
                  >
                    Cancel
                  </button>
                  <button
                    type="button"
                    onClick={() => void handleStopAndTranscribeVoice()}
                    className="flex items-center gap-1 rounded-lg bg-rose-600 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-rose-500"
                  >
                    <Square className="h-3 w-3 fill-current" />
                    <span>Done & Transcribe</span>
                  </button>
                </div>
              </>
            ) : (
              <div className="flex items-center gap-2 text-indigo-400">
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                <span className="font-medium">Transcribing audio with local SenseVoiceSmall...</span>
              </div>
            )}
          </div>
        )}

        {/* Active Workflow Banner */}
        {activeWorkflowMatch && (
          <div className="mb-2 flex items-center justify-between gap-2 rounded-xl border px-3 py-1.5 text-xs ml-subtle">
            <div className="flex items-center gap-2 min-w-0">
              {iconForWorkflow(activeWorkflowMatch.workflow.name)}
              <span
                className={`rounded-md border px-1.5 py-0.5 font-mono text-[10px] font-semibold shrink-0 ${activeWorkflowMatch.workflow.colorClass}`}
              >
                {activeWorkflowMatch.workflow.command}
              </span>
              <span className="font-medium truncate">{activeWorkflowMatch.workflow.title}</span>
              <span className="hidden sm:inline truncate text-[11px] opacity-60">
                · {activeWorkflowMatch.workflow.hint}
              </span>
            </div>
            <button
              type="button"
              onClick={() => setComposerDraft(activeWorkflowMatch.body)}
              title="Clear workflow command"
              className="rounded p-0.5 opacity-60 hover:opacity-100"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        )}

        {/* Attachment Chips */}
        {attachments.length > 0 && (
          <div className="mb-2 flex flex-wrap gap-1.5">
            {attachments.map((att) => (
              <span
                key={att.id}
                className="inline-flex items-center gap-1.5 rounded-lg border bg-slate-100 px-2.5 py-1 text-xs dark:bg-slate-800"
              >
                <Paperclip className="h-3 w-3 text-indigo-500" />
                <span className="max-w-[180px] truncate font-mono text-[11px]">{att.filename}</span>
                <button
                  onClick={() => setAttachments((prev) => prev.filter((a) => a.id !== att.id))}
                  className="text-slate-400 hover:text-rose-500"
                >
                  <X className="h-3 w-3" />
                </button>
              </span>
            ))}
          </div>
        )}

        {/* Input Box */}
        <div className="ml-card flex items-end gap-2 rounded-2xl border p-2 shadow-sm transition-shadow focus-within:ring-2" style={{ ['--tw-ring-color' as string]: 'var(--ml-accent-ring)' }}>
          <input
            ref={fileInputRef}
            type="file"
            multiple
            className="hidden"
            onChange={(e) => {
              if (e.target.files?.length) {
                void handleUploadFiles(e.target.files);
                e.target.value = '';
              }
            }}
          />
          <button
            type="button"
            disabled={uploading}
            onClick={() => fileInputRef.current?.click()}
            title="Attach file (or drag & drop)"
            className="rounded-xl p-2 text-slate-500 hover:bg-slate-200 hover:text-slate-800 dark:text-slate-400 dark:hover:bg-slate-800 dark:hover:text-slate-100 disabled:opacity-50"
          >
            <Paperclip className="h-4 w-4" />
          </button>

          <textarea
            ref={textareaRef}
            rows={1}
            value={composerDraft}
            onChange={(e) => {
              setComposerDraft(e.target.value);
              setDismissedPopup(false);
              setSelectedIdx(0);
              e.target.style.height = 'auto';
              e.target.style.height = `${Math.min(e.target.scrollHeight, 180)}px`;
            }}
            onKeyDown={handleKeyDown}
            placeholder="Message Moonlight... (/ for commands, @ for files, CLIs, skills, KB, memory)"
            className="max-h-44 flex-1 resize-none bg-transparent py-1.5 text-sm leading-relaxed outline-none placeholder:text-slate-400"
          />

          <button
            type="button"
            disabled={voiceState === 'transcribing'}
            onClick={() => {
              if (voiceState === 'recording') {
                void handleStopAndTranscribeVoice();
              } else {
                void handleStartVoice();
              }
            }}
            title={
              voiceState === 'recording'
                ? 'Stop recording and transcribe with SenseVoice'
                : voiceState === 'transcribing'
                  ? 'Transcribing with SenseVoice...'
                  : 'Voice input via local SenseVoiceSmall (click to record)'
            }
            className={`rounded-xl p-2 transition-colors disabled:opacity-50 ${
              voiceState === 'recording'
                ? 'bg-rose-600 text-white animate-pulse hover:bg-rose-500'
                : 'text-slate-500 hover:bg-slate-200 hover:text-slate-800 dark:text-slate-400 dark:hover:bg-slate-800 dark:hover:text-slate-100'
            }`}
          >
            {voiceState === 'transcribing' ? (
              <Loader2 className="h-4 w-4 animate-spin text-indigo-500" />
            ) : voiceState === 'recording' ? (
              <Square className="h-4 w-4 fill-current" />
            ) : (
              <Mic className="h-4 w-4" />
            )}
          </button>

          {isGenerating ? (
            <button
              type="button"
              onClick={() => void cancelActiveTurn()}
              title="Stop generation"
              className="flex items-center gap-1.5 rounded-xl bg-rose-600 px-3 py-2 text-xs font-medium text-white hover:bg-rose-500 transition-colors"
            >
              <Square className="h-3.5 w-3.5 fill-current" />
              Stop
            </button>
          ) : (
            <button
              type="button"
              disabled={!composerDraft.trim() && attachments.length === 0}
              onClick={() => void handleSend()}
              className="flex items-center gap-1.5 rounded-xl bg-indigo-600 px-3.5 py-2 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-40 transition-colors"
            >
              <Send className="h-3.5 w-3.5" />
              Send
            </button>
          )}
        </div>

        <div className="mt-1.5 flex flex-wrap items-center justify-between gap-2 px-1 text-[10px] opacity-65">
          <div className="flex flex-wrap items-center gap-1">
            {SLASH_WORKFLOWS.map((wf) => {
              const active = activeWorkflowMatch?.workflow.name === wf.name;
              return (
                <button
                  key={wf.name}
                  type="button"
                  onClick={() => activateWorkflowChip(wf.command)}
                  title={`${wf.title}: ${wf.description}`}
                  className={`inline-flex items-center gap-1 rounded-md border px-1.5 py-0.5 font-mono text-[10px] transition-all ${
                    active
                      ? wf.colorClass
                      : 'border-transparent hover:border-current/20 hover:opacity-100 ml-subtle'
                  }`}
                >
                  {wf.command}
                </button>
              );
            })}
          </div>
          <span className="hidden md:inline">Enter to send • Shift+Enter newline • / commands • @ mentions</span>
        </div>
      </div>
    </div>
  );
};
