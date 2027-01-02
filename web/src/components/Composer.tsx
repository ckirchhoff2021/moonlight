import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  BookOpen,
  BrainCircuit,
  Check,
  ChevronDown,
  Compass,
  Cpu,
  FileText,
  Flame,
  Loader2,
  Mic,
  Minimize2,
  Paperclip,
  Play,
  SearchCheck,
  Send,
  Settings,
  Shield,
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
import type { AttachmentRef, EngineKind, PermissionMode, ServiceDTO } from '../lib/types';
import { SLASH_WORKFLOWS, matchSlashWorkflow } from '../lib/workflows';

interface LocalQwenOption {
  serviceId: 'qwen35-4b' | 'qwen35-9b';
  value: string;
  label: string;
  memHint: string;
}

const LOCAL_QWEN_OPTIONS: LocalQwenOption[] = [
  {
    serviceId: 'qwen35-4b',
    value: 'local_qwen/qwen35-4b',
    label: 'Qwen3.5-4B',
    memHint: '~3.8 GB',
  },
  {
    serviceId: 'qwen35-9b',
    value: 'local_qwen/qwen35-9b',
    label: 'Qwen3.5-9B',
    memHint: '~7.5 GB',
  },
];

function isImageAttachment(att: AttachmentRef): boolean {
  if (att.mime_type?.toLowerCase().startsWith('image/')) return true;
  return /\.(png|jpe?g|webp|gif|bmp)$/i.test(att.filename || att.path || '');
}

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
    activeSession,
    activeSessionId,
    draftMode,
    draftModelOverride,
    composerDraft,
    setComposerDraft,
    sendChatMessage,
    cancelActiveTurn,
    streamTurn,
    clis,
    skills,
    services,
    providers,
    routing,
    sessionFiles,
    contextStats,
    cwd,
    createNewSession,
    updateActiveSession,
    compactActiveSession,
    refreshServicesAndMemory,
    refreshTasks,
    setMountSkillModalOpen,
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
  const [modelMenuOpen, setModelMenuOpen] = useState(false);
  const [launchingServiceId, setLaunchingServiceId] = useState<string | null>(null);
  const modelMenuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!modelMenuOpen) return;
    const handleOutside = (e: MouseEvent) => {
      if (modelMenuRef.current && !modelMenuRef.current.contains(e.target as Node)) {
        setModelMenuOpen(false);
      }
    };
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setModelMenuOpen(false);
    };
    document.addEventListener('mousedown', handleOutside);
    document.addEventListener('keydown', handleKey);
    return () => {
      document.removeEventListener('mousedown', handleOutside);
      document.removeEventListener('keydown', handleKey);
    };
  }, [modelMenuOpen]);

  const envModelOptions = useMemo(() => {
    const localEnvProvs = providers.filter(
      (p) => p.enabled && p.source === 'local_env' && p.has_key && p.default_model,
    );
    const sourceList =
      localEnvProvs.length > 0
        ? localEnvProvs
        : providers.filter((p) => p.enabled && p.id === 'research_brain' && p.default_model);

    const opts: Array<{ value: string; label: string; modelId: string }> = [];
    const seen = new Set<string>();
    for (const p of sourceList) {
      const m = p.default_model || p.models[0];
      if (!m) continue;
      const val = `${p.id}/${m}`;
      if (!seen.has(val)) {
        seen.add(val);
        opts.push({ value: val, label: p.display_name, modelId: m });
      }
    }
    return opts;
  }, [providers]);

  const serviceById = useMemo(() => {
    const map = new Map<string, ServiceDTO>();
    for (const svc of services) map.set(svc.id, svc);
    return map;
  }, [services]);

  const currentMode: PermissionMode = activeSession?.mode || draftMode;
  const currentModel = activeSession ? activeSession.model_override || '' : draftModelOverride || '';
  const defaultBrain = routing?.brain?.primary || envModelOptions[0]?.value || '';
  const effectiveModel = currentModel || defaultBrain;

  const activeModelDisplay = useMemo(() => {
    const envMatch = envModelOptions.find((o) => o.value === effectiveModel);
    if (envMatch) return envMatch.label;
    const localMatch = LOCAL_QWEN_OPTIONS.find((o) => o.value === effectiveModel);
    if (localMatch) {
      const svc = serviceById.get(localMatch.serviceId);
      const online = svc?.status === 'ready';
      return `${localMatch.label}${online ? '' : ' (Offline)'}`;
    }
    if (effectiveModel) {
      const parts = effectiveModel.split('/');
      return parts[parts.length - 1] || effectiveModel;
    }
    return 'Select Model';
  }, [effectiveModel, envModelOptions, serviceById]);

  const activeSkillsCount = useMemo(
    () => skills.filter((s) => s.active_in_session).length,
    [skills],
  );

  const handleSelectEnvModel = async (value: string) => {
    const nextOverride = value === defaultBrain ? null : value;
    await updateActiveSession({ model_override: nextOverride });
    setModelMenuOpen(false);
  };

  const handleSelectLocalQwen = async (opt: LocalQwenOption) => {
    const svc = serviceById.get(opt.serviceId);
    if (svc?.status !== 'ready') {
      pushToast('info', `${opt.label} is offline. Click "Start" on the right to launch it first.`);
      return;
    }
    await updateActiveSession({ model_override: opt.value });
    setModelMenuOpen(false);
  };

  const handleLaunchLocalQwen = async (e: React.MouseEvent, opt: LocalQwenOption) => {
    e.stopPropagation();
    setLaunchingServiceId(opt.serviceId);
    try {
      pushToast('info', `Starting local ${opt.label} (:8103)...`);
      await api.serviceAction(opt.serviceId, 'start');
      await refreshServicesAndMemory();
      await updateActiveSession({ model_override: opt.value });
      pushToast('success', `${opt.label} is online and selected as active model`);
      setModelMenuOpen(false);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : `Failed to start ${opt.label}`);
    } finally {
      setLaunchingServiceId(null);
    }
  };

  const handleStopLocalQwen = async (e: React.MouseEvent, opt: LocalQwenOption) => {
    e.stopPropagation();
    setLaunchingServiceId(opt.serviceId);
    try {
      await api.serviceAction(opt.serviceId, 'stop');
      await refreshServicesAndMemory();
      if (effectiveModel === opt.value) {
        await updateActiveSession({ model_override: null });
      }
      pushToast('success', `Stopped ${opt.label} and freed unified memory`);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : `Failed to stop ${opt.label}`);
    } finally {
      setLaunchingServiceId(null);
    }
  };

  const handlePaste = (e: React.ClipboardEvent<HTMLTextAreaElement>) => {
    const items = e.clipboardData?.items;
    if (!items) return;
    const files: File[] = [];
    for (let i = 0; i < items.length; i++) {
      const item = items[i];
      if (item.kind === 'file') {
        const f = item.getAsFile();
        if (f) {
          const ext = f.type.split('/')[1] || 'png';
          const named =
            f.name && f.name !== 'image.png'
              ? f
              : new File([f], `pasted_${Date.now()}_${i}.${ext}`, { type: f.type || 'image/png' });
          files.push(named);
        }
      }
    }
    if (files.length > 0) {
      e.preventDefault();
      void handleUploadFiles(files);
    }
  };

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
      className="relative px-4 sm:px-6 pb-3.5 pt-1"
    >
      {dragOver && (
        <div className="absolute inset-2 z-30 flex items-center justify-center gap-2 rounded-2xl border-2 border-dashed border-indigo-500 bg-indigo-500/10 text-xs font-medium text-indigo-600 dark:text-indigo-300">
          <UploadCloud className="h-5 w-5" />
          Drop files here to attach to session
        </div>
      )}

      <div className="relative mx-auto w-full max-w-3xl xl:max-w-4xl">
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

        {/* Attachment Chips (with image thumbnail preview) */}
        {attachments.length > 0 && (
          <div className="mb-2 flex flex-wrap gap-2">
            {attachments.map((att) => {
              const isImg = isImageAttachment(att);
              return (
                <span
                  key={att.id}
                  className="ml-card inline-flex items-center gap-2 rounded-xl border px-2 py-1.5 text-xs shadow-sm"
                >
                  {isImg ? (
                    <img
                      src={api.mediaPreviewUrl(att.path)}
                      alt={att.filename}
                      className="h-8 w-8 rounded-lg object-cover border"
                    />
                  ) : (
                    <Paperclip className="h-3.5 w-3.5 shrink-0" style={{ color: 'var(--ml-accent-fg)' }} />
                  )}
                  <span className="max-w-[180px] truncate font-mono text-[11px]">{att.filename}</span>
                  <button
                    type="button"
                    onClick={() => setAttachments((prev) => prev.filter((a) => a.id !== att.id))}
                    className="rounded p-0.5 opacity-55 hover:opacity-100 hover:text-rose-500"
                  >
                    <X className="h-3 w-3" />
                  </button>
                </span>
              );
            })}
          </div>
        )}

        {/* Unified Codex / Antigravity Composer Card */}
        <div
          className="ml-card rounded-2xl border shadow-sm transition-shadow focus-within:ring-2"
          style={{ ['--tw-ring-color' as string]: 'var(--ml-accent-ring)' }}
        >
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

          <div className="px-3.5 pt-2.5 pb-1.5">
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
              onPaste={handlePaste}
              onKeyDown={handleKeyDown}
              placeholder="Message Moonlight... (Cmd+V to paste images · / workflows · @ mentions)"
              className="max-h-44 w-full resize-none bg-transparent py-1 text-sm leading-relaxed outline-none placeholder:opacity-50"
            />
          </div>

          {/* Integrated Footer Control Strip */}
          <div className="flex flex-wrap items-center justify-between gap-2 border-t px-2.5 py-1.5">
            <div className="flex flex-wrap items-center gap-1.5 min-w-0">
              {/* Model Selector (opens upward) */}
              <div ref={modelMenuRef} className="relative">
                <button
                  type="button"
                  onClick={() => setModelMenuOpen((v) => !v)}
                  className="flex items-center gap-1.5 rounded-lg border px-2 py-1 text-[11px] font-medium ml-subtle hover:opacity-100 opacity-90 transition-opacity"
                >
                  <BrainCircuit className="h-3.5 w-3.5 shrink-0" style={{ color: 'var(--ml-accent-fg)' }} />
                  <span className="max-w-[140px] truncate">{activeModelDisplay}</span>
                  <ChevronDown className="h-3 w-3 opacity-55" />
                </button>

                {modelMenuOpen && (
                  <div
                    className="ml-popover absolute bottom-full left-0 mb-2 z-[60] w-72 overflow-hidden rounded-xl border"
                    style={{ backgroundColor: 'var(--ml-bg-card)' }}
                  >
                    <div className="border-b px-3 py-1.5 text-[10px] font-semibold uppercase tracking-wider opacity-55 ml-subtle">
                      Configured Models (.env)
                    </div>
                    <div className="p-1.5 space-y-0.5">
                      {envModelOptions.map((opt) => {
                        const selected = effectiveModel === opt.value;
                        return (
                          <button
                            key={opt.value}
                            type="button"
                            onClick={() => void handleSelectEnvModel(opt.value)}
                            className={`flex w-full items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors ${
                              selected ? 'ml-accent-soft font-semibold' : 'hover:bg-black/5 dark:hover:bg-white/5'
                            }`}
                          >
                            <div className="min-w-0">
                              <div className="truncate">{opt.label}</div>
                              <div className="truncate font-mono text-[10px] opacity-55">{opt.modelId}</div>
                            </div>
                            {selected && <Check className="h-3.5 w-3.5 shrink-0" />}
                          </button>
                        );
                      })}
                    </div>

                    <div className="border-y px-3 py-1.5 text-[10px] font-semibold uppercase tracking-wider opacity-55 ml-subtle">
                      Local Deployable (MLX :8103)
                    </div>
                    <div className="p-1.5 space-y-1">
                      {LOCAL_QWEN_OPTIONS.map((opt) => {
                        const svc = serviceById.get(opt.serviceId);
                        const isOnline = svc?.status === 'ready';
                        const isBusy =
                          launchingServiceId === opt.serviceId || svc?.status === 'starting';
                        const selected = effectiveModel === opt.value;
                        return (
                          <div
                            key={opt.value}
                            onClick={() => void handleSelectLocalQwen(opt)}
                            className={`flex items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-xs transition-colors ${
                              isOnline
                                ? selected
                                  ? 'ml-accent-soft cursor-pointer font-semibold'
                                  : 'cursor-pointer hover:bg-black/5 dark:hover:bg-white/5'
                                : 'opacity-70 cursor-not-allowed'
                            }`}
                          >
                            <div className="min-w-0">
                              <div className="flex items-center gap-1.5">
                                <span
                                  className={`h-1.5 w-1.5 rounded-full ${
                                    isOnline ? 'bg-emerald-500' : isBusy ? 'bg-amber-400 animate-pulse' : 'bg-slate-400'
                                  }`}
                                />
                                <span className="truncate">{opt.label}</span>
                                <span className="font-mono text-[10px] opacity-55">{opt.memHint}</span>
                              </div>
                            </div>
                            <div className="flex items-center gap-1 shrink-0">
                              {selected && isOnline && <Check className="h-3.5 w-3.5" />}
                              {isBusy ? (
                                <span className="inline-flex items-center gap-1 rounded-md bg-amber-500/15 px-2 py-0.5 text-[10px] text-amber-400">
                                  <Loader2 className="h-2.5 w-2.5 animate-spin" />
                                  Starting
                                </span>
                              ) : isOnline ? (
                                <button
                                  type="button"
                                  onClick={(e) => void handleStopLocalQwen(e, opt)}
                                  className="inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-[10px] opacity-80 hover:border-rose-500/40 hover:text-rose-400"
                                >
                                  <Square className="h-2.5 w-2.5" />
                                  Stop
                                </button>
                              ) : (
                                <button
                                  type="button"
                                  onClick={(e) => void handleLaunchLocalQwen(e, opt)}
                                  className="inline-flex items-center gap-1 rounded-md bg-emerald-600 px-2 py-0.5 text-[10px] font-medium text-white hover:bg-emerald-500"
                                >
                                  <Play className="h-2.5 w-2.5" />
                                  Start
                                </button>
                              )}
                            </div>
                          </div>
                        );
                      })}
                    </div>

                    <div className="border-t p-1">
                      <button
                        type="button"
                        onClick={() => {
                          setModelMenuOpen(false);
                          setPage('settings');
                        }}
                        className="flex w-full items-center justify-center gap-1.5 rounded-lg px-2 py-1.5 text-[11px] opacity-75 hover:opacity-100 hover:bg-black/5 dark:hover:bg-white/5"
                      >
                        <Settings className="h-3 w-3" />
                        Manage API Providers
                      </button>
                    </div>
                  </div>
                )}
              </div>

              {/* Permission Mode Segmented Toggle */}
              <div className="flex items-center rounded-lg border p-0.5 text-[11px] ml-subtle">
                <Shield className="mx-1 h-3 w-3 text-amber-500 shrink-0" />
                {(['plan', 'accept-edits', 'auto'] as PermissionMode[]).map((m) => (
                  <button
                    key={m}
                    type="button"
                    onClick={() => void updateActiveSession({ mode: m })}
                    className={`rounded-md px-1.5 py-0.5 font-medium transition-colors ${
                      currentMode === m
                        ? m === 'auto'
                          ? 'bg-amber-600 text-white'
                          : m === 'plan'
                            ? 'bg-sky-600 text-white'
                            : 'bg-emerald-600 text-white'
                        : 'opacity-65 hover:opacity-100'
                    }`}
                  >
                    {m}
                  </button>
                ))}
              </div>

              {/* Skills Mount Quick Pill */}
              <button
                type="button"
                onClick={() => setMountSkillModalOpen(true)}
                title={`Active skills: ${activeSkillsCount}. Click to mount skills from library.`}
                className="inline-flex items-center gap-1 rounded-lg border px-2 py-1 text-[11px] font-medium ml-subtle opacity-85 hover:opacity-100 transition-opacity"
              >
                <Sparkles className="h-3 w-3 text-emerald-500" />
                <span className="tabular-nums">{activeSkillsCount}</span>
              </button>

              {/* Attach File */}
              <button
                type="button"
                disabled={uploading}
                onClick={() => fileInputRef.current?.click()}
                title="Attach file (drag & drop or Cmd+V image)"
                className="rounded-lg p-1.5 opacity-70 hover:opacity-100 hover:bg-black/5 dark:hover:bg-white/10 disabled:opacity-40 transition-opacity"
              >
                <Paperclip className="h-3.5 w-3.5" />
              </button>

              {/* SenseVoice Voice Input */}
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
                      : 'Voice input via local SenseVoiceSmall'
                }
                className={`rounded-lg p-1.5 transition-colors disabled:opacity-40 ${
                  voiceState === 'recording'
                    ? 'bg-rose-600 text-white animate-pulse hover:bg-rose-500'
                    : 'opacity-70 hover:opacity-100 hover:bg-black/5 dark:hover:bg-white/10'
                }`}
              >
                {voiceState === 'transcribing' ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" style={{ color: 'var(--ml-accent-fg)' }} />
                ) : voiceState === 'recording' ? (
                  <Square className="h-3.5 w-3.5 fill-current" />
                ) : (
                  <Mic className="h-3.5 w-3.5" />
                )}
              </button>
            </div>

            <div className="flex items-center gap-1.5 shrink-0">
              {isGenerating ? (
                <button
                  type="button"
                  onClick={() => void cancelActiveTurn()}
                  title="Stop generation"
                  className="flex items-center gap-1.5 rounded-xl bg-rose-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-rose-500 transition-colors"
                >
                  <Square className="h-3 w-3 fill-current" />
                  Stop
                </button>
              ) : (
                <button
                  type="button"
                  disabled={!composerDraft.trim() && attachments.length === 0}
                  onClick={() => void handleSend()}
                  className="ml-accent-btn flex items-center gap-1.5 rounded-xl px-3.5 py-1.5 text-xs font-medium disabled:opacity-40 transition-colors"
                >
                  <Send className="h-3.5 w-3.5" />
                  Send
                </button>
              )}
            </div>
          </div>
        </div>

        <div className="mt-1.5 flex flex-wrap items-center justify-between gap-2 px-1 text-[10.5px] opacity-60">
          <div className="flex flex-wrap items-center gap-1">
            {SLASH_WORKFLOWS.map((wf) => {
              const active = activeWorkflowMatch?.workflow.name === wf.name;
              return (
                <button
                  key={wf.name}
                  type="button"
                  onClick={() => activateWorkflowChip(wf.command)}
                  title={`${wf.title}: ${wf.description}`}
                  className={`inline-flex items-center gap-1 rounded-md border px-1.5 py-0.5 font-mono text-[10.5px] transition-all ${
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
          <span className="hidden md:inline">Enter to send · Shift+Enter newline · Cmd+V paste image</span>
        </div>
      </div>
    </div>
  );
};
