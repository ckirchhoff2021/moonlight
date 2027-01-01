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
      label: '技术问答',
      instruction: '用三句话解释 Apple Silicon 统一内存架构为什么适合本地大模型推理。',
    },
    {
      label: '代码生成',
      instruction: '用 Python 写一个简洁的 LRU Cache（仅用标准库 OrderedDict），附简短注释。',
    },
  ],
  'qwen35-4b': [
    {
      label: '快速问答',
      instruction: '列出 3 个使用本地离线 AI 模型的核心优势。',
    },
    {
      label: '文本摘要',
      instruction: '把下面这句话精简成 15 字以内：Moonlight 是一个面向 Apple Silicon 本地工作站的统一智能体平台，支持离线推理与外部 CLI 编排。',
    },
  ],
  'mflux-image': [
    {
      label: '快速草图 (8步)',
      instruction: '一只在雪地里奔跑的柴犬，温暖阳光，写实摄影风格',
      params: { preset: 'fast', aspect: '1:1', steps: '8' },
    },
    {
      label: '中文海报测试',
      instruction: '赛博朋克雨夜霓虹街道，发光中文招牌写着“月光工坊”，电影质感',
      params: { preset: 'fast', aspect: '16:9', steps: '12' },
    },
  ],
  tts: [
    {
      label: '中文播报',
      instruction: '你好，欢迎使用 Moonlight 本地离线语音合成测试，声音清晰自然。',
      params: { model: 'cosyvoice3', lang_code: 'zh', speed: '1.0' },
    },
    {
      label: '慢速温柔风格',
      instruction: '夜深了，记得保存好今天的研究笔记，早点休息。',
      params: { model: 'cosyvoice2', lang_code: 'zh', instruct: 'Speak slowly and calmly', speed: '0.95' },
    },
  ],
  stt: [
    {
      label: '自动语种转写',
      instruction: '',
      params: { language: 'auto' },
    },
  ],
  embedding: [
    {
      label: '语义检索排序',
      instruction: 'Apple Silicon 本地强化学习与推理优化',
      params: {
        documents:
          'Harness-RL 在 Apple Silicon 上使用 MLX 进行小批量 GRPO 训练\n今天下午的天气预报显示会有小雨\nQwen3.5 OptiQ 4-bit 量化与投机解码本地推理指南\n经典番茄炒蛋的家常做法与火候控制',
      },
    },
  ],
  timeseries: [
    {
      label: '线性上升趋势',
      instruction: '10, 12, 15, 14, 18, 21, 24, 23, 27, 30, 32, 35',
      params: { horizon: '8', model: 'timesfm3-mlx' },
    },
    {
      label: '周期波动序列',
      instruction: '100, 120, 140, 125, 105, 122, 145, 130, 108, 126, 148, 133',
      params: { horizon: '12', model: 'timesfm3-mlx' },
    },
  ],
};

function getInstructionMeta(serviceId: string): { label: string; placeholder: string; rows: number } {
  if (serviceId.startsWith('qwen35')) {
    return {
      label: 'Instruction / 提示词',
      placeholder: '直接输入任意指令或问题，直连本地 Qwen3.5 推理，不经过云端大模型...',
      rows: 4,
    };
  }
  if (serviceId === 'mflux-image') {
    return {
      label: 'Prompt / 生图指令（支持中英文）',
      placeholder: '例如：一只在雪地里奔跑的柴犬，写实摄影，自然光...',
      rows: 3,
    };
  }
  if (serviceId === 'tts') {
    return {
      label: '合成文案（Text）',
      placeholder: '输入要合成为语音的中文或英文文本...',
      rows: 3,
    };
  }
  if (serviceId === 'stt') {
    return {
      label: '本地音频路径（或点击下方上传音频文件）',
      placeholder: '/path/to/audio.wav 或 .mp3 / .m4a',
      rows: 2,
    };
  }
  if (serviceId === 'embedding') {
    return {
      label: 'Query / 查询文本（留空文档栏则直接输出单句向量）',
      placeholder: '输入待向量化文本或检索 Query...',
      rows: 2,
    };
  }
  if (serviceId === 'timeseries') {
    return {
      label: '历史数值序列（逗号或空格分隔）',
      placeholder: '例如：10, 12, 15, 14, 18, 21, 24, 23, 27, 30',
      rows: 3,
    };
  }
  return {
    label: 'Instruction',
    placeholder: '输入离线测试指令...',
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
  const [ttsLang, setTtsLang] = useState(defaultExample?.params?.lang_code || 'zh');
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
      setError(err instanceof Error ? err.message : '文件上传失败');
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
      setError(err instanceof Error ? err.message : '离线调用失败');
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
      <div className="flex max-h-[90vh] w-full max-w-2xl flex-col overflow-hidden rounded-2xl border bg-white shadow-2xl dark:bg-[#10141e]">
        {/* Header */}
        <div className="flex items-start justify-between gap-3 border-b px-5 py-3.5">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <Cpu className="h-4 w-4 text-indigo-500" />
              <h3 className="text-sm font-semibold">{service.name} — 离线直接推理</h3>
              <span className="rounded-full bg-emerald-500/10 px-2 py-0.5 text-[10px] font-semibold text-emerald-600 dark:text-emerald-300">
                {executionMode === 'code'
                  ? `直接代码推理 (${service.venv}) · 免部署`
                  : executionMode === 'auto'
                    ? '智能复用 · 未部署则代码直跑'
                    : `常驻 HTTP 服务 (:${service.port})`}
              </span>
            </div>
            <p className="mt-1 text-[11px] text-slate-500 dark:text-slate-400">
              {executionMode === 'code'
                ? '无需部署或占用端口，直接运行本机隔离环境 Python 推理代码，出结果后立刻释放全部统一内存'
                : executionMode === 'auto'
                  ? '若常驻服务已就绪则直接复用免冷启动；否则走一次性 Python 代码直跑，不强行部署服务'
                  : '通过本地 HTTP 端口推理（适合连续高频调用，未启动将自动 Lazy Start）'}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700 dark:hover:bg-slate-800"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Form + Output */}
        <div className="flex-1 overflow-y-auto p-5 space-y-4">
          {/* Execution Mode Selector */}
          <div className="flex flex-wrap items-center gap-1.5 rounded-xl border bg-slate-50 p-1.5 dark:bg-slate-900/60">
            {[
              { id: 'code' as DirectExecutionMode, label: '直接代码推理（免部署）' },
              { id: 'auto' as DirectExecutionMode, label: '智能模式（热服务优先）' },
              { id: 'service' as DirectExecutionMode, label: `常驻服务 (:${service.port})` },
            ].map((opt) => (
              <button
                key={opt.id}
                type="button"
                onClick={() => setExecutionMode(opt.id)}
                className={`flex-1 rounded-lg px-2.5 py-1.5 text-[11px] font-medium transition-colors ${
                  executionMode === opt.id
                    ? 'bg-indigo-600 text-white shadow-sm'
                    : 'text-slate-600 hover:bg-white dark:text-slate-300 dark:hover:bg-slate-800'
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>

          {/* Quick Presets */}
          {examples.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-[11px] font-medium text-slate-400">快速样例：</span>
              {examples.map((ex) => (
                <button
                  key={ex.label}
                  type="button"
                  onClick={() => applyExample(ex)}
                  className="rounded-lg border bg-slate-50 px-2.5 py-1 text-[11px] hover:border-indigo-500/50 hover:text-indigo-600 dark:bg-slate-900/60 dark:text-slate-300"
                >
                  {ex.label}
                </button>
              ))}
            </div>
          )}

          <form onSubmit={(e) => void handleRun(e)} className="space-y-3.5">
            {/* Primary Instruction Input */}
            <div>
              <label className="mb-1 block text-xs font-medium text-slate-600 dark:text-slate-300">
                {meta.label}
              </label>
              <textarea
                rows={meta.rows}
                value={instruction}
                onChange={(e) => setInstruction(e.target.value)}
                placeholder={meta.placeholder}
                className="w-full rounded-xl border bg-slate-50 p-2.5 text-xs outline-none focus:border-indigo-500 dark:bg-slate-900"
              />
            </div>

            {/* Service-Specific Parameters */}
            {service.id.startsWith('qwen35') && (
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                <div className="sm:col-span-3">
                  <label className="mb-1 block text-[11px] text-slate-500">System Prompt（可选）</label>
                  <input
                    value={systemPrompt}
                    onChange={(e) => setSystemPrompt(e.target.value)}
                    placeholder="例如：你是一个严谨的科研助手，回答简洁。"
                    className="w-full rounded-xl border bg-slate-50 px-3 py-1.5 text-xs outline-none focus:border-indigo-500 dark:bg-slate-900"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[11px] text-slate-500">Max Tokens</label>
                  <input
                    type="number"
                    min={16}
                    max={4096}
                    value={maxTokens}
                    onChange={(e) => setMaxTokens(e.target.value)}
                    className="w-full rounded-xl border bg-slate-50 px-3 py-1.5 text-xs outline-none dark:bg-slate-900"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[11px] text-slate-500">Temperature</label>
                  <input
                    type="number"
                    step="0.1"
                    min={0}
                    max={2}
                    value={temperature}
                    onChange={(e) => setTemperature(e.target.value)}
                    className="w-full rounded-xl border bg-slate-50 px-3 py-1.5 text-xs outline-none dark:bg-slate-900"
                  />
                </div>
              </div>
            )}

            {service.id === 'mflux-image' && (
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                <div>
                  <label className="mb-1 block text-[11px] text-slate-500">画质档位</label>
                  <select
                    value={preset}
                    onChange={(e) => setPreset(e.target.value)}
                    className="w-full rounded-xl border bg-slate-50 px-2.5 py-1.5 text-xs outline-none dark:bg-slate-900"
                  >
                    <option value="fast">fast (512px)</option>
                    <option value="balanced">balanced (768px)</option>
                    <option value="hq">hq (1024px)</option>
                    <option value="ultra">ultra (1024px)</option>
                  </select>
                </div>
                <div>
                  <label className="mb-1 block text-[11px] text-slate-500">画幅比例</label>
                  <select
                    value={aspect}
                    onChange={(e) => setAspect(e.target.value)}
                    className="w-full rounded-xl border bg-slate-50 px-2.5 py-1.5 text-xs outline-none dark:bg-slate-900"
                  >
                    {['1:1', '16:9', '9:16', '4:3', '3:4', '3:2', '2:3'].map((r) => (
                      <option key={r} value={r}>
                        {r}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className="mb-1 block text-[11px] text-slate-500">步数 Steps</label>
                  <input
                    type="number"
                    min={1}
                    max={50}
                    value={steps}
                    onChange={(e) => setSteps(e.target.value)}
                    placeholder="默认按档位"
                    className="w-full rounded-xl border bg-slate-50 px-2.5 py-1.5 text-xs outline-none dark:bg-slate-900"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[11px] text-slate-500">图生图强度</label>
                  <input
                    type="number"
                    step="0.05"
                    min={0}
                    max={1}
                    value={imageStrength}
                    onChange={(e) => setImageStrength(e.target.value)}
                    className="w-full rounded-xl border bg-slate-50 px-2.5 py-1.5 text-xs outline-none dark:bg-slate-900"
                  />
                </div>
                <div className="col-span-2 sm:col-span-4">
                  <label className="mb-1 block text-[11px] text-slate-500">负向提示词（可选，留空更快）</label>
                  <input
                    value={negativePrompt}
                    onChange={(e) => setNegativePrompt(e.target.value)}
                    placeholder="blurry, low quality..."
                    className="w-full rounded-xl border bg-slate-50 px-3 py-1.5 text-xs outline-none dark:bg-slate-900"
                  />
                </div>
                <div className="col-span-2 sm:col-span-4 flex items-center gap-2">
                  <input
                    value={refImagePath}
                    onChange={(e) => setRefImagePath(e.target.value)}
                    placeholder="图生图参考图路径（可选，留空则纯文生图）"
                    className="flex-1 rounded-xl border bg-slate-50 px-3 py-1.5 font-mono text-[11px] outline-none dark:bg-slate-900"
                  />
                  <label className="flex cursor-pointer items-center gap-1 rounded-xl border px-3 py-1.5 text-xs hover:bg-slate-100 dark:hover:bg-slate-800">
                    <Upload className="h-3.5 w-3.5" />
                    上传参考图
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
              <div className="space-y-2.5">
                <div className="flex flex-wrap items-center gap-2">
                  <label className="flex cursor-pointer items-center gap-1.5 rounded-xl border border-indigo-500/40 bg-indigo-500/10 px-3 py-1.5 text-xs font-medium text-indigo-600 hover:bg-indigo-500/20 dark:text-indigo-300">
                    {uploading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Upload className="h-3.5 w-3.5" />}
                    选择本地音频文件 (.wav/.mp3/.m4a)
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
                    className="rounded-xl border bg-slate-50 px-2.5 py-1.5 text-xs outline-none dark:bg-slate-900"
                  >
                    <option value="auto">语种: 自动检测</option>
                    <option value="zh">中文 (zh)</option>
                    <option value="en">英文 (en)</option>
                    <option value="ja">日语 (ja)</option>
                    <option value="yue">粤语 (yue)</option>
                  </select>
                  <label className="flex items-center gap-1.5 text-xs text-slate-600 dark:text-slate-300">
                    <input type="checkbox" checked={sttUseItn} onChange={(e) => setSttUseItn(e.target.checked)} />
                    启用逆文本规范化 (ITN)
                  </label>
                </div>
              </div>
            )}

            {service.id === 'tts' && (
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                <div>
                  <label className="mb-1 block text-[11px] text-slate-500">语音模型</label>
                  <select
                    value={ttsModel}
                    onChange={(e) => setTtsModel(e.target.value)}
                    className="w-full rounded-xl border bg-slate-50 px-2.5 py-1.5 text-xs outline-none dark:bg-slate-900"
                  >
                    <option value="cosyvoice3">CosyVoice3-0.5B</option>
                    <option value="cosyvoice2">CosyVoice2-0.5B</option>
                  </select>
                </div>
                <div>
                  <label className="mb-1 block text-[11px] text-slate-500">语种</label>
                  <select
                    value={ttsLang}
                    onChange={(e) => setTtsLang(e.target.value)}
                    className="w-full rounded-xl border bg-slate-50 px-2.5 py-1.5 text-xs outline-none dark:bg-slate-900"
                  >
                    <option value="zh">中文 (zh)</option>
                    <option value="en">英文 (en)</option>
                    <option value="ja">日语 (ja)</option>
                  </select>
                </div>
                <div>
                  <label className="mb-1 block text-[11px] text-slate-500">语速 Speed</label>
                  <input
                    type="number"
                    step="0.05"
                    min={0.5}
                    max={2.0}
                    value={ttsSpeed}
                    onChange={(e) => setTtsSpeed(e.target.value)}
                    className="w-full rounded-xl border bg-slate-50 px-2.5 py-1.5 text-xs outline-none dark:bg-slate-900"
                  />
                </div>
                <div className="sm:col-span-3">
                  <label className="mb-1 block text-[11px] text-slate-500">风格控制指令 Instruct（可选，CosyVoice2 支持）</label>
                  <input
                    value={ttsInstruct}
                    onChange={(e) => setTtsInstruct(e.target.value)}
                    placeholder="例如：Speak slowly and calmly / 用开心活泼的语气说"
                    className="w-full rounded-xl border bg-slate-50 px-3 py-1.5 text-xs outline-none dark:bg-slate-900"
                  />
                </div>
                <div className="sm:col-span-3 flex items-center gap-2">
                  <input
                    value={refAudioPath}
                    onChange={(e) => setRefAudioPath(e.target.value)}
                    placeholder="参考音色音频路径（留空则读取 ~/.moonlight/voices/default.wav）"
                    className="flex-1 rounded-xl border bg-slate-50 px-3 py-1.5 font-mono text-[11px] outline-none dark:bg-slate-900"
                  />
                  <label className="flex cursor-pointer items-center gap-1 rounded-xl border px-3 py-1.5 text-xs hover:bg-slate-100 dark:hover:bg-slate-800">
                    <Upload className="h-3.5 w-3.5" />
                    上传参考音色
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
                    placeholder="参考音频对应的原话文本（留空则自动调用 SenseVoice STT 识别）"
                    className="w-full rounded-xl border bg-slate-50 px-3 py-1.5 text-xs outline-none dark:bg-slate-900"
                  />
                </div>
              </div>
            )}

            {service.id === 'embedding' && (
              <div className="space-y-2.5">
                <div>
                  <label className="mb-1 block text-[11px] text-slate-500">
                    候选文档列表（每行一条，用于与上方 Query 计算余弦相似度排序；留空则仅输出向量）
                  </label>
                  <textarea
                    rows={4}
                    value={embedDocuments}
                    onChange={(e) => setEmbedDocuments(e.target.value)}
                    className="w-full rounded-xl border bg-slate-50 p-2.5 text-xs outline-none focus:border-indigo-500 dark:bg-slate-900"
                  />
                </div>
                <div className="w-48">
                  <label className="mb-1 block text-[11px] text-slate-500">向量截断维度（可选）</label>
                  <input
                    type="number"
                    min={32}
                    max={1024}
                    value={embedDims}
                    onChange={(e) => setEmbedDims(e.target.value)}
                    placeholder="默认 1024"
                    className="w-full rounded-xl border bg-slate-50 px-2.5 py-1.5 text-xs outline-none dark:bg-slate-900"
                  />
                </div>
              </div>
            )}

            {service.id === 'timeseries' && (
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="mb-1 block text-[11px] text-slate-500">预测步长 Horizon</label>
                  <input
                    type="number"
                    min={1}
                    max={256}
                    value={horizon}
                    onChange={(e) => setHorizon(e.target.value)}
                    className="w-full rounded-xl border bg-slate-50 px-2.5 py-1.5 text-xs outline-none dark:bg-slate-900"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[11px] text-slate-500">时序基础模型</label>
                  <select
                    value={tsModel}
                    onChange={(e) => setTsModel(e.target.value)}
                    className="w-full rounded-xl border bg-slate-50 px-2.5 py-1.5 text-xs outline-none dark:bg-slate-900"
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
                className="rounded-xl border px-3.5 py-1.5 text-xs hover:bg-slate-100 dark:hover:bg-slate-800"
              >
                关闭
              </button>
              <button
                type="submit"
                disabled={running || uploading}
                className="flex items-center gap-1.5 rounded-xl bg-indigo-600 px-4 py-1.5 text-xs font-semibold text-white hover:bg-indigo-500 disabled:opacity-50"
              >
                {running ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5 fill-current" />}
                {running ? '本地推理中...' : '运行离线测试'}
              </button>
            </div>
          </form>

          {/* Error Banner */}
          {error && (
            <div className="flex items-start gap-2 rounded-xl border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-700 dark:text-rose-300">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              <div className="whitespace-pre-wrap break-all">{error}</div>
            </div>
          )}

          {/* Result Panel */}
          {result && result.ok && (
            <div className="rounded-xl border border-emerald-500/30 bg-emerald-500/5 p-3.5 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                <div className="flex items-center gap-1.5 font-semibold text-emerald-700 dark:text-emerald-300">
                  <CheckCircle2 className="h-4 w-4" />
                  离线执行成功
                </div>
                <div className="flex flex-wrap gap-2 font-mono text-[11px] text-slate-500">
                  <span>{result.latency_ms.toFixed(0)} ms</span>
                  {Object.entries(result.metrics || {}).map(([k, v]) =>
                    v !== null && v !== undefined ? (
                      <span key={k} className="rounded bg-white/80 px-1.5 py-0.5 dark:bg-slate-900/80">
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
                  <div className="flex items-center justify-between gap-2 text-[11px] text-slate-500">
                    <span className="truncate font-mono">{result.output_path}</span>
                    <a
                      href={result.media_url}
                      target="_blank"
                      rel="noreferrer"
                      className="flex shrink-0 items-center gap-1 text-indigo-600 hover:underline dark:text-indigo-400"
                    >
                      <ExternalLink className="h-3 w-3" /> 打开原图
                    </a>
                  </div>
                </div>
              )}

              {/* Audio Preview */}
              {result.kind === 'audio' && result.media_url && (
                <div className="space-y-2">
                  <audio controls src={result.media_url} className="w-full" />
                  {result.output_path && (
                    <div className="truncate font-mono text-[11px] text-slate-500">{result.output_path}</div>
                  )}
                </div>
              )}

              {/* Embedding Similarity Ranking */}
              {result.kind === 'embedding' && embeddingMatches.length > 0 && (
                <div className="space-y-1.5">
                  {embeddingMatches.map((m, i) => (
                    <div key={i} className="rounded-lg border bg-white p-2 text-xs dark:bg-slate-900/80">
                      <div className="flex items-center justify-between gap-2">
                        <span className="truncate">{m.text}</span>
                        <span className="font-mono font-semibold text-indigo-600 dark:text-indigo-400">
                          {m.score.toFixed(4)}
                        </span>
                      </div>
                      <div className="mt-1 h-1.5 w-full overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800">
                        <div
                          className="h-full rounded-full bg-indigo-500"
                          style={{ width: `${Math.max(0, Math.min(100, m.score * 100))}%` }}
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
                  <div className="rounded-lg border bg-white p-2.5 font-mono text-[11px] text-slate-700 dark:bg-slate-900/80 dark:text-slate-200">
                    Forecast ({forecastData.forecast.length}): {forecastData.forecast.join(', ')}
                  </div>
                </div>
              )}

              {/* Text / Reasoning Output */}
              {(result.kind === 'text' ||
                (result.kind === 'embedding' && embeddingMatches.length === 0)) && (
                <div className="space-y-2">
                  {typeof result.data?.reasoning === 'string' && result.data.reasoning.trim() && (
                    <details className="rounded-lg border bg-slate-50 p-2 text-[11px] text-slate-500 dark:bg-slate-900/60">
                      <summary className="cursor-pointer font-medium">思考过程 (Reasoning)</summary>
                      <pre className="mt-1.5 whitespace-pre-wrap font-mono">{result.data.reasoning}</pre>
                    </details>
                  )}
                  <pre className="max-h-72 overflow-auto rounded-lg border bg-white p-3 text-xs leading-relaxed whitespace-pre-wrap dark:bg-slate-900/80">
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
