import React, { useMemo, useState } from 'react';
import {
  AlertCircle,
  CheckCircle2,
  Cpu,
  ExternalLink,
  Loader2,
  Play,
  Upload,
  X,
} from 'lucide-react';
import { api } from '../lib/api';
import type { DirectExecutionMode, DirectInvokeResp, ServiceDTO } from '../lib/types';

interface DirectOfflineTestModalProps {
  service: ServiceDTO;
  onClose: () => void;
  onCompleted?: () => void;
}

interface PresetExample {
  label: string;
  instruction: string;
  params?: Record<string, string>;
}

const SERVICE_EXAMPLES: Record<string, PresetExample[]> = {
  'qwen35-9b': [
    {
      label: 'Technical Q&A',
      instruction: 'Explain in three concise sentences why Apple Silicon unified memory excels at local LLM inference.',
    },
    {
      label: 'Code Generation',
      instruction: 'Write a concise Python LRU Cache using only OrderedDict from collections, with brief comments.',
    },
  ],
  'qwen35-4b': [
    {
      label: 'Quick Q&A',
      instruction: 'List 3 key advantages of running local offline AI models on Apple Silicon.',
    },
    {
      label: 'Summarization',
      instruction: 'Summarize in under 15 words: Moonlight is a local AI workbench for Apple Silicon unifying offline MLX models and external CLIs.',
    },
  ],
  'mflux-image': [
    {
      label: 'Fast Draft (8 steps)',
      instruction: 'A Shiba Inu running in fresh snow, warm golden hour sunlight, photorealistic photography',
      params: { preset: 'fast', aspect: '1:1', steps: '8' },
    },
    {
      label: 'Cyberpunk Poster',
      instruction: 'Cyberpunk rainy neon street at night, glowing sign reading MOONLIGHT STUDIO, cinematic lighting',
      params: { preset: 'fast', aspect: '16:9', steps: '12' },
    },
  ],
  tts: [
    {
      label: 'Clear Narration',
      instruction: 'Hello, welcome to Moonlight local offline speech synthesis running on Apple Silicon.',
      params: { model: 'cosyvoice3', lang_code: 'en', speed: '1.0' },
    },
    {
      label: 'Calm Style',
      instruction: 'The evening is quiet. Remember to save your research notes before calling it a night.',
      params: { model: 'cosyvoice2', lang_code: 'en', instruct: 'Speak slowly and calmly', speed: '0.95' },
    },
  ],
  stt: [
    {
      label: 'Auto-Detect Language',
      instruction: '',
      params: { language: 'auto' },
    },
  ],
  embedding: [
    {
      label: 'Semantic Ranking',
      instruction: 'Apple Silicon local RL and MLX inference optimization',
      params: {
        documents:
          'Harness-RL runs small-batch GRPO reinforcement learning on Apple Silicon using MLX\nTomorrow afternoon weather forecast predicts light rain\nQwen3.5 OptiQ 4-bit quantization and speculative decoding local inference guide\nClassic homemade tomato scrambled eggs recipe',
      },
    },
  ],
  timeseries: [
    {
      label: 'Upward Trend',
      instruction: '10, 12, 15, 14, 18, 21, 24, 23, 27, 30, 32, 35',
      params: { horizon: '8', model: 'timesfm3-mlx' },
    },
    {
      label: 'Seasonal Wave',
      instruction: '100, 120, 140, 125, 105, 122, 145, 130, 108, 126, 148, 133',
      params: { horizon: '12', model: 'timesfm3-mlx' },
    },
  ],
};

function getInstructionMeta(serviceId: string): { label: string; placeholder: string; rows: number } {
  if (serviceId.startsWith('qwen35')) {
    return {
      label: 'Instruction / Prompt',
      placeholder: 'Enter any instruction directly for local Qwen3.5 inference (no cloud LLM)...',
      rows: 4,
    };
  }
  if (serviceId === 'mflux-image') {
    return {
      label: 'Image Prompt (English or Chinese)',
      placeholder: 'e.g., A serene bamboo forest at dawn, soft morning light, photorealistic...',
      rows: 3,
    };
  }
  if (serviceId === 'tts') {
    return {
      label: 'Text to Synthesize',
      placeholder: 'Enter text to synthesize into speech...',
      rows: 3,
    };
  }
  if (serviceId === 'stt') {
    return {
      label: 'Local Audio Path (or upload an audio file below)',
      placeholder: '/path/to/audio.wav or .mp3 / .m4a',
      rows: 2,
    };
  }
  if (serviceId === 'embedding') {
    return {
      label: 'Query Text (leave Documents empty to output raw embedding)',
      placeholder: 'Enter query or text to embed...',
      rows: 2,
    };
  }
  if (serviceId === 'timeseries') {
    return {
      label: 'Historical Numeric Series (comma or space separated)',
      placeholder: 'e.g., 10, 12, 15, 14, 18, 21, 24, 23, 27, 30',
      rows: 3,
    };
  }
  return {
    label: 'Instruction',
    placeholder: 'Enter offline test instruction...',
    rows: 3,
  };
}

const ForecastSparkline: React.FC<{ history: number[]; forecast: number[] }> = ({ history, forecast }) => {
  const all = [...history, ...forecast];
  if (all.length < 2) return null;
  const min = Math.min(...all);
  const max = Math.max(...all);
  const span = max - min || 1;
  const width = 460;
  const height = 110;
  const pad = 10;
  const xStep = (width - pad * 2) / (all.length - 1);
  const toPoint = (val: number, idx: number) => {
    const x = pad + idx * xStep;
    const y = height - pad - ((val - min) / span) * (height - pad * 2);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  };
  const histPoints = history.map((v, i) => toPoint(v, i)).join(' ');
  const fcStartIdx = Math.max(0, history.length - 1);
  const fcSeries = history.length > 0 ? [history[history.length - 1], ...forecast] : forecast;
  const fcPoints = fcSeries.map((v, i) => toPoint(v, fcStartIdx + i)).join(' ');

  return (
    <svg viewBox={`0 0 ${width} ${height}`} className="w-full h-28 rounded-lg bg-slate-950/90 border border-slate-800">
      <polyline fill="none" stroke="#6366f1" strokeWidth="2" points={histPoints} />
      <polyline fill="none" stroke="#10b981" strokeWidth="2" strokeDasharray="4 3" points={fcPoints} />
    </svg>
  );
};

export const DirectOfflineTestModal: React.FC<DirectOfflineTestModalProps> = ({
  service,
  onClose,
  onCompleted,
}) => {
  const examples = SERVICE_EXAMPLES[service.id] || [];
  const defaultExample = examples[0];
  const meta = getInstructionMeta(service.id);

  const [instruction, setInstruction] = useState(defaultExample?.instruction || '');
  const [executionMode, setExecutionMode] = useState<DirectExecutionMode>('code');
  const [running, setRunning] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [result, setResult] = useState<DirectInvokeResp | null>(null);
  const [error, setError] = useState<string | null>(null);

  // LLM params
  const [systemPrompt, setSystemPrompt] = useState('');
  const [maxTokens, setMaxTokens] = useState('512');
  const [temperature, setTemperature] = useState('0.7');

  // mflux params
  const [preset, setPreset] = useState(defaultExample?.params?.preset || 'fast');
  const [aspect, setAspect] = useState(defaultExample?.params?.aspect || '1:1');
  const [steps, setSteps] = useState(defaultExample?.params?.steps || '8');
  const [negativePrompt, setNegativePrompt] = useState('');
  const [refImagePath, setRefImagePath] = useState('');
  const [imageStrength, setImageStrength] = useState('0.6');

  // TTS params
  const [ttsModel, setTtsModel] = useState(defaultExample?.params?.model || 'cosyvoice3');
  const [ttsInstruct, setTtsInstruct] = useState(defaultExample?.params?.instruct || '');
  const [ttsLang, setTtsLang] = useState(defaultExample?.params?.lang_code || 'en');
  const [ttsSpeed, setTtsSpeed] = useState(defaultExample?.params?.speed || '1.0');
  const [refAudioPath, setRefAudioPath] = useState('');
  const [refAudioText, setRefAudioText] = useState('');

  // STT params
  const [sttLanguage, setSttLanguage] = useState('auto');
  const [sttUseItn, setSttUseItn] = useState(true);

  // Embedding params
  const [embedDocuments, setEmbedDocuments] = useState(defaultExample?.params?.documents || '');
  const [embedDims, setEmbedDims] = useState('');

  // Time series params
  const [horizon, setHorizon] = useState(defaultExample?.params?.horizon || '8');
  const [tsModel, setTsModel] = useState(defaultExample?.params?.model || 'timesfm3-mlx');

  const applyExample = (ex: PresetExample) => {
    setInstruction(ex.instruction);
    if (!ex.params) return;
    if (ex.params.preset) setPreset(ex.params.preset);
    if (ex.params.aspect) setAspect(ex.params.aspect);
    if (ex.params.steps) setSteps(ex.params.steps);
    if (ex.params.model && service.id === 'tts') setTtsModel(ex.params.model);
    if (ex.params.model && service.id === 'timeseries') setTsModel(ex.params.model);
    if (ex.params.lang_code) setTtsLang(ex.params.lang_code);
    if (ex.params.speed) setTtsSpeed(ex.params.speed);
    if (ex.params.instruct !== undefined) setTtsInstruct(ex.params.instruct);
    if (ex.params.documents !== undefined) setEmbedDocuments(ex.params.documents);
    if (ex.params.horizon) setHorizon(ex.params.horizon);
    if (ex.params.language) setSttLanguage(ex.params.language);
  };

  const handleFileUpload = async (
    file: File | undefined,
    onPath: (savedPath: string) => void,
  ) => {
    if (!file) return;
    setUploading(true);
    setError(null);
    try {
      const resp = await api.uploadOfflineInput(file);
      onPath(resp.path);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Upload failed');
    } finally {
      setUploading(false);
    }
  };

  const buildParams = (): Record<string, unknown> => {
    if (service.id.startsWith('qwen35')) {
      return {
        system_prompt: systemPrompt.trim() || undefined,
        max_tokens: Number(maxTokens) || 512,
        temperature: Number(temperature),
      };
    }
    if (service.id === 'mflux-image') {
      return {
        preset,
        aspect,
        steps: steps.trim() ? Number(steps) : undefined,
        negative_prompt: negativePrompt.trim(),
        image_path: refImagePath.trim() || undefined,
        image_strength: refImagePath.trim() ? Number(imageStrength) || 0.6 : undefined,
      };
    }
    if (service.id === 'tts') {
      return {
        model: ttsModel,
        instruct: ttsInstruct.trim() || undefined,
        lang_code: ttsLang,
        speed: Number(ttsSpeed) || 1.0,
        ref_audio: refAudioPath.trim() || undefined,
        ref_text: refAudioText.trim() || undefined,
      };
    }
    if (service.id === 'stt') {
      return {
        audio_path: instruction.trim(),
        language: sttLanguage,
        use_itn: sttUseItn,
      };
    }
    if (service.id === 'embedding') {
      return {
        documents: embedDocuments.trim() || undefined,
        dimensions: embedDims.trim() ? Number(embedDims) : undefined,
      };
    }
    if (service.id === 'timeseries') {
      return {
        horizon: Number(horizon) || 8,
        model: tsModel,
        return_quantiles: true,
      };
    }
    return {};
  };

  const handleRun = async (e: React.FormEvent) => {
    e.preventDefault();
    setRunning(true);
    setError(null);
    setResult(null);
    try {
      const resp = await api.invokeServiceDirect(service.id, {
        instruction,
        params: buildParams(),
        execution_mode: executionMode,
      });
      setResult(resp);
      if (!resp.ok && resp.error) {
        setError(resp.error);
      }
      onCompleted?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Offline inference failed');
    } finally {
      setRunning(false);
    }
  };

  const embeddingMatches = useMemo(() => {
    if (!result || result.kind !== 'embedding') return [];
    const raw = result.data?.matches;
    return Array.isArray(raw) ? (raw as Array<{ text: string; score: number }>) : [];
  }, [result]);

  const forecastData = useMemo(() => {
    if (!result || result.kind !== 'forecast') return null;
    const hist = Array.isArray(result.data?.input_series) ? (result.data.input_series as number[]) : [];
    const fc = Array.isArray(result.data?.forecast) ? (result.data.forecast as number[]) : [];
    return { history: hist, forecast: fc };
  }, [result]);

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 backdrop-blur-sm">
      <div className="ml-card flex max-h-[90vh] w-full max-w-2xl flex-col overflow-hidden rounded-2xl border shadow-2xl">
        {/* Header */}
        <div className="flex items-start justify-between gap-3 border-b px-5 py-3.5">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <Cpu className="h-4 w-4 text-indigo-500" />
              <h3 className="text-sm font-semibold">{service.name} — Direct Offline Test</h3>
              <span className="rounded-full bg-emerald-500/10 px-2 py-0.5 text-[10px] font-semibold text-emerald-600 dark:text-emerald-300">
                {executionMode === 'code'
                  ? `Direct Code (${service.venv}) · Zero Deploy`
                  : executionMode === 'auto'
                    ? 'Auto · Warm Service or Direct Code'
                    : `Resident HTTP Service (:${service.port})`}
              </span>
            </div>
            <p className="mt-1 text-[11px] opacity-65">
              {executionMode === 'code'
                ? 'Runs one-shot Python inference directly in the isolated venv without deploying a server, releasing all memory immediately after completion.'
                : executionMode === 'auto'
                  ? 'Reuses the running local server if already warm; otherwise runs zero-deploy direct Python inference.'
                  : 'Invokes via local HTTP port (auto-starts if stopped; best for repeated low-latency calls).'}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg p-1 opacity-60 hover:opacity-100 ml-subtle"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Form + Output */}
        <div className="flex-1 overflow-y-auto p-5 space-y-4">
          {/* Execution Mode Selector */}
          <div className="ml-subtle flex flex-wrap items-center gap-1 rounded-xl border p-1">
            {[
              { id: 'code' as DirectExecutionMode, label: 'Direct Code (Zero Deploy)' },
              { id: 'auto' as DirectExecutionMode, label: 'Auto (Warm First)' },
              { id: 'service' as DirectExecutionMode, label: `Resident Service (:${service.port})` },
            ].map((opt) => (
              <button
                key={opt.id}
                type="button"
                onClick={() => setExecutionMode(opt.id)}
                className={`flex-1 rounded-lg px-2.5 py-1.5 text-[11px] font-medium transition-colors ${
                  executionMode === opt.id
                    ? 'ml-accent-btn shadow-sm'
                    : 'opacity-70 hover:opacity-100'
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>

          {/* Quick Presets */}
          {examples.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-[11px] font-medium opacity-55">Presets:</span>
              {examples.map((ex) => (
                <button
                  key={ex.label}
                  type="button"
                  onClick={() => applyExample(ex)}
                  className="ml-subtle rounded-lg border px-2.5 py-1 text-[11px] hover:border-indigo-500/50"
                >
                  {ex.label}
                </button>
              ))}
            </div>
          )}

          <form onSubmit={(e) => void handleRun(e)} className="space-y-3.5">
            {/* Primary Instruction Input */}
            <div>
              <label className="mb-1 block text-xs font-medium opacity-80">{meta.label}</label>
              <textarea
                rows={meta.rows}
                value={instruction}
                onChange={(e) => setInstruction(e.target.value)}
                placeholder={meta.placeholder}
                className="ml-subtle w-full rounded-xl border p-2.5 text-xs outline-none focus:border-indigo-500"
              />
            </div>

            {/* Service-Specific Parameters */}
            {service.id.startsWith('qwen35') && (
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                <div className="sm:col-span-3">
                  <label className="mb-1 block text-[11px] opacity-65">System Prompt (optional)</label>
                  <input
                    value={systemPrompt}
                    onChange={(e) => setSystemPrompt(e.target.value)}
                    placeholder="e.g., You are a concise research assistant."
                    className="ml-subtle w-full rounded-xl border px-3 py-1.5 text-xs outline-none focus:border-indigo-500"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[11px] opacity-65">Max Tokens</label>
                  <input
                    type="number"
                    min={16}
                    max={4096}
                    value={maxTokens}
                    onChange={(e) => setMaxTokens(e.target.value)}
                    className="ml-subtle w-full rounded-xl border px-3 py-1.5 text-xs outline-none"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[11px] opacity-65">Temperature</label>
                  <input
                    type="number"
                    step="0.1"
                    min={0}
                    max={2}
                    value={temperature}
                    onChange={(e) => setTemperature(e.target.value)}
                    className="ml-subtle w-full rounded-xl border px-3 py-1.5 text-xs outline-none"
                  />
                </div>
              </div>
            )}

            {service.id === 'mflux-image' && (
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                <div>
                  <label className="mb-1 block text-[11px] opacity-65">Preset</label>
                  <select
                    value={preset}
                    onChange={(e) => setPreset(e.target.value)}
                    className="ml-subtle w-full rounded-xl border px-2.5 py-1.5 text-xs outline-none"
                  >
                    <option value="fast">fast (512px)</option>
                    <option value="balanced">balanced (768px)</option>
                    <option value="hq">hq (1024px)</option>
                    <option value="ultra">ultra (1024px)</option>
                  </select>
                </div>
                <div>
                  <label className="mb-1 block text-[11px] opacity-65">Aspect Ratio</label>
                  <select
                    value={aspect}
                    onChange={(e) => setAspect(e.target.value)}
                    className="ml-subtle w-full rounded-xl border px-2.5 py-1.5 text-xs outline-none"
                  >
                    {['1:1', '16:9', '9:16', '4:3', '3:4', '3:2', '2:3'].map((r) => (
                      <option key={r} value={r}>
                        {r}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className="mb-1 block text-[11px] opacity-65">Steps</label>
                  <input
                    type="number"
                    min={1}
                    max={50}
                    value={steps}
                    onChange={(e) => setSteps(e.target.value)}
                    placeholder="Preset default"
                    className="ml-subtle w-full rounded-xl border px-2.5 py-1.5 text-xs outline-none"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[11px] opacity-65">Img2Img Strength</label>
                  <input
                    type="number"
                    step="0.05"
                    min={0}
                    max={1}
                    value={imageStrength}
                    onChange={(e) => setImageStrength(e.target.value)}
                    className="ml-subtle w-full rounded-xl border px-2.5 py-1.5 text-xs outline-none"
                  />
                </div>
                <div className="col-span-2 sm:col-span-4">
                  <label className="mb-1 block text-[11px] opacity-65">Negative Prompt (optional)</label>
                  <input
                    value={negativePrompt}
                    onChange={(e) => setNegativePrompt(e.target.value)}
                    placeholder="blurry, low quality..."
                    className="ml-subtle w-full rounded-xl border px-3 py-1.5 text-xs outline-none"
                  />
                </div>
                <div className="col-span-2 sm:col-span-4 flex items-center gap-2">
                  <input
                    value={refImagePath}
                    onChange={(e) => setRefImagePath(e.target.value)}
                    placeholder="Reference image path for img2img (leave empty for txt2img)"
                    className="ml-subtle flex-1 rounded-xl border px-3 py-1.5 font-mono text-[11px] outline-none"
                  />
                  <label className="flex cursor-pointer items-center gap-1 rounded-xl border px-3 py-1.5 text-xs ml-subtle">
                    <Upload className="h-3.5 w-3.5" />
                    Upload Image
                    <input
                      type="file"
                      accept="image/*"
                      className="hidden"
                      onChange={(e) => void handleFileUpload(e.target.files?.[0], setRefImagePath)}
                    />
                  </label>
                </div>
              </div>
            )}

            {service.id === 'stt' && (
              <div className="flex flex-wrap items-center gap-2">
                <label className="ml-accent-soft flex cursor-pointer items-center gap-1.5 rounded-xl border border-indigo-500/40 px-3 py-1.5 text-xs font-medium">
                  {uploading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Upload className="h-3.5 w-3.5" />}
                  Choose Audio File (.wav/.mp3/.m4a)
                  <input
                    type="file"
                    accept="audio/*"
                    className="hidden"
                    onChange={(e) => void handleFileUpload(e.target.files?.[0], setInstruction)}
                  />
                </label>
                <select
                  value={sttLanguage}
                  onChange={(e) => setSttLanguage(e.target.value)}
                  className="ml-subtle rounded-xl border px-2.5 py-1.5 text-xs outline-none"
                >
                  <option value="auto">Language: Auto</option>
                  <option value="zh">Chinese (zh)</option>
                  <option value="en">English (en)</option>
                  <option value="ja">Japanese (ja)</option>
                  <option value="yue">Cantonese (yue)</option>
                </select>
                <label className="flex items-center gap-1.5 text-xs opacity-80">
                  <input type="checkbox" checked={sttUseItn} onChange={(e) => setSttUseItn(e.target.checked)} />
                  Enable ITN
                </label>
              </div>
            )}

            {service.id === 'tts' && (
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                <div>
                  <label className="mb-1 block text-[11px] opacity-65">Voice Model</label>
                  <select
                    value={ttsModel}
                    onChange={(e) => setTtsModel(e.target.value)}
                    className="ml-subtle w-full rounded-xl border px-2.5 py-1.5 text-xs outline-none"
                  >
                    <option value="cosyvoice3">CosyVoice3-0.5B</option>
                    <option value="cosyvoice2">CosyVoice2-0.5B</option>
                  </select>
                </div>
                <div>
                  <label className="mb-1 block text-[11px] opacity-65">Language</label>
                  <select
                    value={ttsLang}
                    onChange={(e) => setTtsLang(e.target.value)}
                    className="ml-subtle w-full rounded-xl border px-2.5 py-1.5 text-xs outline-none"
                  >
                    <option value="en">English (en)</option>
                    <option value="zh">Chinese (zh)</option>
                    <option value="ja">Japanese (ja)</option>
                  </select>
                </div>
                <div>
                  <label className="mb-1 block text-[11px] opacity-65">Speed</label>
                  <input
                    type="number"
                    step="0.05"
                    min={0.5}
                    max={2.0}
                    value={ttsSpeed}
                    onChange={(e) => setTtsSpeed(e.target.value)}
                    className="ml-subtle w-full rounded-xl border px-2.5 py-1.5 text-xs outline-none"
                  />
                </div>
                <div className="sm:col-span-3">
                  <label className="mb-1 block text-[11px] opacity-65">Style Instruction (optional, CosyVoice2)</label>
                  <input
                    value={ttsInstruct}
                    onChange={(e) => setTtsInstruct(e.target.value)}
                    placeholder="e.g., Speak slowly and calmly"
                    className="ml-subtle w-full rounded-xl border px-3 py-1.5 text-xs outline-none"
                  />
                </div>
                <div className="sm:col-span-3 flex items-center gap-2">
                  <input
                    value={refAudioPath}
                    onChange={(e) => setRefAudioPath(e.target.value)}
                    placeholder="Reference voice audio path (default: ~/.moonlight/voices/default.wav)"
                    className="ml-subtle flex-1 rounded-xl border px-3 py-1.5 font-mono text-[11px] outline-none"
                  />
                  <label className="flex cursor-pointer items-center gap-1 rounded-xl border px-3 py-1.5 text-xs ml-subtle">
                    <Upload className="h-3.5 w-3.5" />
                    Upload Voice
                    <input
                      type="file"
                      accept="audio/*"
                      className="hidden"
                      onChange={(e) => void handleFileUpload(e.target.files?.[0], setRefAudioPath)}
                    />
                  </label>
                </div>
                <div className="sm:col-span-3">
                  <input
                    value={refAudioText}
                    onChange={(e) => setRefAudioText(e.target.value)}
                    placeholder="Reference audio transcript (leave empty for automatic SenseVoice STT)"
                    className="ml-subtle w-full rounded-xl border px-3 py-1.5 text-xs outline-none"
                  />
                </div>
              </div>
            )}

            {service.id === 'embedding' && (
              <div className="space-y-2.5">
                <div>
                  <label className="mb-1 block text-[11px] opacity-65">
                    Candidate Documents (one per line for cosine similarity ranking; leave empty for raw vector)
                  </label>
                  <textarea
                    rows={4}
                    value={embedDocuments}
                    onChange={(e) => setEmbedDocuments(e.target.value)}
                    className="ml-subtle w-full rounded-xl border p-2.5 text-xs outline-none focus:border-indigo-500"
                  />
                </div>
                <div className="w-48">
                  <label className="mb-1 block text-[11px] opacity-65">Dimensions (optional)</label>
                  <input
                    type="number"
                    min={32}
                    max={1024}
                    value={embedDims}
                    onChange={(e) => setEmbedDims(e.target.value)}
                    placeholder="Default 1024"
                    className="ml-subtle w-full rounded-xl border px-2.5 py-1.5 text-xs outline-none"
                  />
                </div>
              </div>
            )}

            {service.id === 'timeseries' && (
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="mb-1 block text-[11px] opacity-65">Forecast Horizon</label>
                  <input
                    type="number"
                    min={1}
                    max={256}
                    value={horizon}
                    onChange={(e) => setHorizon(e.target.value)}
                    className="ml-subtle w-full rounded-xl border px-2.5 py-1.5 text-xs outline-none"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[11px] opacity-65">Forecasting Model</label>
                  <select
                    value={tsModel}
                    onChange={(e) => setTsModel(e.target.value)}
                    className="ml-subtle w-full rounded-xl border px-2.5 py-1.5 text-xs outline-none"
                  >
                    <option value="timesfm3-mlx">TimesFM 3.0 (MLX GPU)</option>
                    <option value="tsfm25">TimesFM 2.5 (200M)</option>
                    <option value="chronos2">Chronos-2 (120M)</option>
                  </select>
                </div>
              </div>
            )}

            {/* Submit Bar */}
            <div className="flex items-center justify-end gap-2 pt-1">
              <button
                type="button"
                onClick={onClose}
                className="rounded-xl border px-3.5 py-1.5 text-xs ml-subtle"
              >
                Close
              </button>
              <button
                type="submit"
                disabled={running || uploading}
                className="ml-accent-btn flex items-center gap-1.5 rounded-xl px-4 py-1.5 text-xs font-semibold disabled:opacity-50"
              >
                {running ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5 fill-current" />}
                {running ? 'Running Inference...' : 'Run Offline Test'}
              </button>
            </div>
          </form>

          {/* Error Banner */}
          {error && (
            <div className="flex items-start gap-2 rounded-xl border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-500">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              <div className="whitespace-pre-wrap break-all">{error}</div>
            </div>
          )}

          {/* Result Panel */}
          {result && result.ok && (
            <div className="rounded-xl border border-emerald-500/30 bg-emerald-500/5 p-3.5 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                <div className="flex items-center gap-1.5 font-semibold text-emerald-500">
                  <CheckCircle2 className="h-4 w-4" />
                  Completed Offline
                </div>
                <div className="flex flex-wrap gap-2 font-mono text-[11px] opacity-75">
                  <span>{result.latency_ms.toFixed(0)} ms</span>
                  {Object.entries(result.metrics || {}).map(([k, v]) =>
                    v !== null && v !== undefined ? (
                      <span key={k} className="ml-subtle rounded px-1.5 py-0.5">
                        {k}: {String(v)}
                      </span>
                    ) : null,
                  )}
                </div>
              </div>

              {/* Image Preview */}
              {result.kind === 'image' && result.media_url && (
                <div className="space-y-2">
                  <img
                    src={result.media_url}
                    alt="Offline generated output"
                    className="max-h-96 w-auto rounded-xl border bg-slate-950 object-contain"
                  />
                  <div className="flex items-center justify-between gap-2 text-[11px] opacity-70">
                    <span className="truncate font-mono">{result.output_path}</span>
                    <a
                      href={result.media_url}
                      target="_blank"
                      rel="noreferrer"
                      className="flex shrink-0 items-center gap-1 text-indigo-500 hover:underline"
                    >
                      <ExternalLink className="h-3 w-3" /> Open Full Size
                    </a>
                  </div>
                </div>
              )}

              {/* Audio Preview */}
              {result.kind === 'audio' && result.media_url && (
                <div className="space-y-2">
                  <audio controls src={result.media_url} className="w-full" />
                  {result.output_path && (
                    <div className="truncate font-mono text-[11px] opacity-70">{result.output_path}</div>
                  )}
                </div>
              )}

              {/* Embedding Similarity Ranking */}
              {result.kind === 'embedding' && embeddingMatches.length > 0 && (
                <div className="space-y-1.5">
                  {embeddingMatches.map((m, i) => (
                    <div key={i} className="ml-card rounded-lg border p-2 text-xs">
                      <div className="flex items-center justify-between gap-2">
                        <span className="truncate">{m.text}</span>
                        <span className="font-mono font-semibold text-indigo-500">
                          {m.score.toFixed(4)}
                        </span>
                      </div>
                      <div className="mt-1 h-1.5 w-full overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800">
                        <div
                          className="h-full rounded-full"
                          style={{
                            width: `${Math.max(0, Math.min(100, m.score * 100))}%`,
                            backgroundColor: 'var(--ml-accent)',
                          }}
                        />
                      </div>
                    </div>
                  ))}
                </div>
              )}

              {/* Forecast Sparkline + Values */}
              {result.kind === 'forecast' && forecastData && (
                <div className="space-y-2">
                  <ForecastSparkline history={forecastData.history} forecast={forecastData.forecast} />
                  <div className="ml-card rounded-lg border p-2.5 font-mono text-[11px]">
                    Forecast ({forecastData.forecast.length}): {forecastData.forecast.join(', ')}
                  </div>
                </div>
              )}

              {/* Text / Reasoning Output */}
              {(result.kind === 'text' ||
                (result.kind === 'embedding' && embeddingMatches.length === 0)) && (
                <div className="space-y-2">
                  {typeof result.data?.reasoning === 'string' && result.data.reasoning.trim() && (
                    <details className="ml-subtle rounded-lg border p-2 text-[11px] opacity-75">
                      <summary className="cursor-pointer font-medium">Reasoning</summary>
                      <pre className="mt-1.5 whitespace-pre-wrap font-mono">{result.data.reasoning}</pre>
                    </details>
                  )}
                  <pre className="ml-card max-h-72 overflow-auto rounded-lg border p-3 text-xs leading-relaxed whitespace-pre-wrap">
                    {result.output_text || '(empty response)'}
                  </pre>
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
