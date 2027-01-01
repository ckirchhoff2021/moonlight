import React, { useEffect, useState } from 'react';
import {
  Activity,
  BookOpen,
  Check,
  CheckCircle2,
  Cpu,
  Download,
  KeyRound,
  Palette,
  Plus,
  RefreshCw,
  Save,
  Settings,
  Trash2,
  X,
  XCircle,
} from 'lucide-react';
import { api } from '../lib/api';
import { useApp } from '../lib/store';
import { THEMES } from '../lib/themes';
import type {
  EngineKind,
  KBMountDTO,
  MoonlightConfigDTO,
  PermissionMode,
  ProviderDTO,
  ProviderTestResp,
  ProviderWriteReq,
  RoleName,
  RoutingDTO,
} from '../lib/types';

const ROLES: RoleName[] = [
  'brain',
  'lite',
  'optimizer',
  'vision',
  'embedding',
  'image',
  'video',
  'speech',
  'search',
];

export const SettingsPage: React.FC = () => {
  const { themeId, setThemeId, providers, routing, refreshAll, pushToast } = useApp();

  const [localProviders, setLocalProviders] = useState<ProviderDTO[]>(providers);
  const [routingDraft, setRoutingDraft] = useState<RoutingDTO | null>(routing);
  const [config, setConfig] = useState<MoonlightConfigDTO | null>(null);
  const [mounts, setMounts] = useState<KBMountDTO[]>([]);

  const [testResults, setTestResults] = useState<Record<string, ProviderTestResp>>({});
  const [testingId, setTestingId] = useState<string | null>(null);
  const [importingEnv, setImportingEnv] = useState(false);
  const [savingRouting, setSavingRouting] = useState(false);
  const [savingConfig, setSavingConfig] = useState(false);

  // Provider Modal
  const [editingProvider, setEditingProvider] = useState<ProviderWriteReq | null>(null);
  const [isNewProvider, setIsNewProvider] = useState(false);
  const [modelsInput, setModelsInput] = useState('');

  // New KB Mount Modal
  const [newMountOpen, setNewMountOpen] = useState(false);
  const [mountForm, setMountForm] = useState<KBMountDTO>({
    name: '',
    path: '',
    vault_id: '',
    index_file: 'research/索引.md',
    daily_dir: 'daily',
    is_default: false,
  });

  useEffect(() => {
    setLocalProviders(providers);
  }, [providers]);

  useEffect(() => {
    if (routing) setRoutingDraft(routing);
  }, [routing]);

  const loadConfigAndMounts = async () => {
    const [cfgRes, mntRes] = await Promise.allSettled([api.getConfig(), api.listKBMounts()]);
    if (cfgRes.status === 'fulfilled') setConfig(cfgRes.value);
    if (mntRes.status === 'fulfilled') setMounts(mntRes.value);
  };

  useEffect(() => {
    void loadConfigAndMounts();
  }, []);

  const handleTestProvider = async (id: string) => {
    setTestingId(id);
    try {
      const res = await api.testProvider(id);
      setTestResults((prev) => ({ ...prev, [id]: res }));
      if (res.ok) {
        pushToast('success', `${id} OK (${res.latency_ms ?? '?'} ms)`);
      } else {
        pushToast('error', `${id}: ${res.error || 'Connection failed'}`);
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Test failed';
      setTestResults((prev) => ({ ...prev, [id]: { ok: false, latency_ms: null, models: [], error: msg } }));
      pushToast('error', msg);
    } finally {
      setTestingId(null);
    }
  };

  const handleImportEnv = async () => {
    setImportingEnv(true);
    try {
      const res = await api.importEnvProviders();
      await refreshAll();
      pushToast('success', `Imported ${res.imported?.length ?? 0} keys/providers from research-cli/.env`);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Import failed');
    } finally {
      setImportingEnv(false);
    }
  };

  const openEditProvider = (p?: ProviderDTO) => {
    if (p) {
      setIsNewProvider(false);
      setEditingProvider({
        id: p.id,
        kind: p.kind,
        display_name: p.display_name,
        base_url: p.base_url,
        api_key_env: p.api_key_env,
        default_model: p.default_model,
        models: p.models,
        enabled: p.enabled,
        api_key: '',
      });
      setModelsInput(p.models.join(', '));
    } else {
      setIsNewProvider(true);
      setEditingProvider({
        id: `custom_${Date.now().toString(36)}`,
        kind: 'openai_compat',
        display_name: 'Custom Provider',
        base_url: 'https://api.openai.com/v1',
        api_key_env: 'CUSTOM_API_KEY',
        default_model: '',
        models: [],
        enabled: true,
        api_key: '',
      });
      setModelsInput('');
    }
  };

  const handleSaveProvider = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editingProvider) return;
    const payload: ProviderWriteReq = {
      ...editingProvider,
      models: modelsInput
        .split(',')
        .map((m) => m.trim())
        .filter(Boolean),
    };
    if (!payload.api_key) delete payload.api_key;
    try {
      await api.saveProvider(payload);
      setEditingProvider(null);
      await refreshAll();
      pushToast('success', `Saved provider ${payload.display_name}`);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Failed to save provider');
    }
  };

  const handleDeleteProvider = async (id: string) => {
    try {
      await api.deleteProvider(id);
      await refreshAll();
      pushToast('info', `Removed provider ${id}`);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Delete provider failed');
    }
  };

  const handleSaveRouting = async () => {
    if (!routingDraft) return;
    setSavingRouting(true);
    try {
      await api.updateRouting(routingDraft);
      await refreshAll();
      pushToast('success', 'Role routing & fallback chains saved');
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Failed to save routing');
    } finally {
      setSavingRouting(false);
    }
  };

  const handleSaveConfig = async () => {
    if (!config) return;
    setSavingConfig(true);
    try {
      const updated = await api.updateConfig({
        runtime: config.runtime,
        memory_budget: config.memory_budget,
        outputs_root: config.outputs_root,
      });
      setConfig(updated);
      await refreshAll();
      pushToast('success', 'Runtime & 32GB memory budget settings saved');
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Failed to save config');
    } finally {
      setSavingConfig(false);
    }
  };

  const handleAddMount = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!mountForm.name.trim() || !mountForm.path.trim()) return;
    try {
      await api.addKBMount(mountForm);
      setNewMountOpen(false);
      await loadConfigAndMounts();
      pushToast('success', `Added KB mount ${mountForm.name}`);
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : 'Failed to add KB mount');
    }
  };

  const allModelCandidates: string[] = [];
  for (const p of localProviders) {
    const models = p.models.length > 0 ? p.models : p.default_model ? [p.default_model] : [];
    for (const m of models) {
      allModelCandidates.push(`${p.id}/${m}`);
    }
  }

  return (
    <div className="flex-1 overflow-y-auto p-5 md:p-7 space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <Settings className="h-5 w-5 text-indigo-500" />
          <div>
            <h1 className="text-lg font-semibold">Models, API Providers & System Settings</h1>
            <p className="text-xs text-slate-500 dark:text-slate-400">
              Multi-provider keys (~/.moonlight/.env, masked), per-role routing & fallback chains, 32GB memory budget & KB mounts
            </p>
          </div>
        </div>
        <button
          onClick={() => void refreshAll().then(loadConfigAndMounts)}
          className="flex items-center gap-1.5 rounded-xl border px-3 py-1.5 text-xs hover:bg-slate-100 dark:hover:bg-slate-800"
        >
          <RefreshCw className="h-3.5 w-3.5" />
          Reload
        </button>
      </div>

      {/* 0. Appearance & Color Themes */}
      <section className="ml-card rounded-2xl border p-4 space-y-3">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Palette className="h-4 w-4 text-indigo-500" />
            <h2 className="text-sm font-semibold">Appearance & Color Themes ({THEMES.length})</h2>
          </div>
          <span className="text-[11px] opacity-60">Instant switch, saved automatically</span>
        </div>
        <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
          {THEMES.map((t) => {
            const active = t.id === themeId;
            return (
              <button
                key={t.id}
                type="button"
                onClick={() => setThemeId(t.id)}
                className={`group relative flex flex-col gap-2 rounded-xl border p-3 text-left transition-all ${
                  active ? 'ring-2' : 'hover:opacity-95'
                }`}
                style={{
                  borderColor: active ? t.swatches[2] : undefined,
                  ['--tw-ring-color' as string]: active ? t.swatches[2] : undefined,
                }}
              >
                <div
                  className="flex h-12 w-full items-end justify-between rounded-lg p-2 ring-1 ring-black/10 dark:ring-white/10"
                  style={{ backgroundColor: t.swatches[0] }}
                >
                  <div
                    className="h-7 w-7 rounded-md shadow-sm"
                    style={{ backgroundColor: t.swatches[1] }}
                  />
                  <div
                    className="h-4 w-8 rounded-full shadow-sm"
                    style={{ backgroundColor: t.swatches[2] }}
                  />
                </div>
                <div className="flex items-center justify-between gap-1">
                  <div className="min-w-0">
                    <div className="truncate text-xs font-semibold">{t.name}</div>
                    <div className="truncate text-[10px] opacity-60">{t.subtitle}</div>
                  </div>
                  {active && (
                    <span
                      className="flex h-4 w-4 shrink-0 items-center justify-center rounded-full text-white"
                      style={{ backgroundColor: t.swatches[2] }}
                    >
                      <Check className="h-2.5 w-2.5" />
                    </span>
                  )}
                </div>
              </button>
            );
          })}
        </div>
      </section>

      {/* 1. Providers Section */}
      <section className="rounded-2xl border bg-white p-5 space-y-4 dark:bg-[#10141e]">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <KeyRound className="h-4 w-4 text-amber-500" />
            <h2 className="text-sm font-semibold">API Providers (Cloud & Local MLX)</h2>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              disabled={importingEnv}
              onClick={() => void handleImportEnv()}
              className="flex items-center gap-1.5 rounded-xl border px-3 py-1.5 text-xs font-medium hover:bg-slate-100 dark:hover:bg-slate-800"
            >
              <Download className="h-3.5 w-3.5" />
              {importingEnv ? 'Importing...' : 'Import from research-cli/.env'}
            </button>
            <button
              onClick={() => openEditProvider()}
              className="flex items-center gap-1.5 rounded-xl bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500"
            >
              <Plus className="h-3.5 w-3.5" />
              Add Provider
            </button>
          </div>
        </div>

        <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
          {localProviders.map((p) => {
            const tr = testResults[p.id];
            return (
              <div key={p.id} className="flex flex-col justify-between rounded-xl border bg-slate-50/70 p-3.5 dark:bg-slate-900/50">
                <div>
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <div className="flex items-center gap-2">
                        <span
                          className={`h-2 w-2 rounded-full ${
                            p.enabled ? (p.has_key || p.kind === 'local_mlx' ? 'bg-emerald-500' : 'bg-amber-500') : 'bg-slate-400'
                          }`}
                        />
                        <span className="text-sm font-semibold">{p.display_name}</span>
                      </div>
                      <div className="mt-0.5 font-mono text-[10px] text-slate-400">
                        {p.id} • {p.kind}
                      </div>
                    </div>
                    <span
                      className={`rounded-full px-2 py-0.5 font-mono text-[10px] ${
                        p.has_key
                          ? 'bg-emerald-500/10 text-emerald-600 dark:text-emerald-300'
                          : 'bg-slate-200 text-slate-500 dark:bg-slate-800'
                      }`}
                    >
                      {p.has_key ? p.api_key_preview || 'configured' : p.kind === 'local_mlx' ? 'local' : 'no key'}
                    </span>
                  </div>

                  <div className="mt-2 space-y-1 text-[11px] text-slate-500 dark:text-slate-400">
                    <div className="truncate font-mono" title={p.base_url}>
                      URL: {p.base_url || 'default'}
                    </div>
                    <div className="truncate font-mono">
                      Default: {p.default_model || '—'}
                    </div>
                  </div>

                  {tr && (
                    <div
                      className={`mt-2 flex items-center gap-1.5 rounded-lg px-2 py-1 text-[11px] ${
                        tr.ok ? 'bg-emerald-500/10 text-emerald-600 dark:text-emerald-300' : 'bg-rose-500/10 text-rose-500'
                      }`}
                    >
                      {tr.ok ? <CheckCircle2 className="h-3.5 w-3.5 shrink-0" /> : <XCircle className="h-3.5 w-3.5 shrink-0" />}
                      <span className="truncate">
                        {tr.ok ? `OK (${tr.latency_ms?.toFixed(0) ?? '?'} ms)` : tr.error || 'Failed'}
                      </span>
                    </div>
                  )}
                </div>

                <div className="mt-3 flex items-center gap-1.5 border-t pt-2.5">
                  <button
                    disabled={testingId === p.id}
                    onClick={() => void handleTestProvider(p.id)}
                    className="flex items-center gap-1 rounded-lg border bg-white px-2.5 py-1 text-[11px] font-medium hover:bg-slate-100 dark:bg-slate-900 dark:hover:bg-slate-800"
                  >
                    <Activity className="h-3 w-3 text-indigo-500" />
                    {testingId === p.id ? 'Testing...' : 'Test'}
                  </button>
                  <button
                    onClick={() => openEditProvider(p)}
                    className="rounded-lg border bg-white px-2.5 py-1 text-[11px] hover:bg-slate-100 dark:bg-slate-900 dark:hover:bg-slate-800"
                  >
                    Edit
                  </button>
                  <button
                    onClick={() => void handleDeleteProvider(p.id)}
                    className="ml-auto rounded-lg p-1.5 text-slate-400 hover:bg-rose-500/10 hover:text-rose-500"
                    title="Delete provider"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      </section>

      {/* 2. Role-Based Routing & Fallback Chains */}
      <section className="rounded-2xl border bg-white p-5 space-y-4 dark:bg-[#10141e]">
        <div className="flex items-center justify-between">
          <div>
            <h2 className="text-sm font-semibold">Per-Role Model Routing & Fallback Chains</h2>
            <p className="text-xs text-slate-500 dark:text-slate-400">
              Format: <code className="font-mono">provider_id/model_name</code>. Automatically falls back on 429 / 5xx / timeout.
            </p>
          </div>
          <button
            disabled={savingRouting || !routingDraft}
            onClick={() => void handleSaveRouting()}
            className="flex items-center gap-1.5 rounded-xl bg-indigo-600 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
          >
            <Save className="h-3.5 w-3.5" />
            {savingRouting ? 'Saving...' : 'Save Routing'}
          </button>
        </div>

        {routingDraft && (
          <div className="space-y-2.5">
            <datalist id="moonlight-model-candidates">
              {allModelCandidates.map((c) => (
                <option key={c} value={c} />
              ))}
            </datalist>
            {ROLES.map((role) => {
              const entry = routingDraft[role] || { primary: '', fallbacks: [] };
              return (
                <div
                  key={role}
                  className="grid grid-cols-1 items-center gap-2 rounded-xl border bg-slate-50/70 p-3 md:grid-cols-12 dark:bg-slate-900/50"
                >
                  <div className="md:col-span-2 font-mono text-xs font-bold uppercase text-indigo-600 dark:text-indigo-300">
                    {role}
                  </div>
                  <div className="md:col-span-4">
                    <label className="block text-[10px] text-slate-400 mb-0.5">Primary</label>
                    <input
                      list="moonlight-model-candidates"
                      value={entry.primary}
                      onChange={(e) =>
                        setRoutingDraft((prev) =>
                          prev
                            ? { ...prev, [role]: { ...entry, primary: e.target.value } }
                            : prev,
                        )
                      }
                      placeholder="provider/model"
                      className="w-full rounded-lg border bg-white px-2.5 py-1 font-mono text-xs dark:bg-slate-900"
                    />
                  </div>
                  <div className="md:col-span-6">
                    <label className="block text-[10px] text-slate-400 mb-0.5">Fallbacks (comma-separated)</label>
                    <input
                      value={entry.fallbacks.join(', ')}
                      onChange={(e) =>
                        setRoutingDraft((prev) =>
                          prev
                            ? {
                                ...prev,
                                [role]: {
                                  ...entry,
                                  fallbacks: e.target.value
                                    .split(',')
                                    .map((s) => s.trim())
                                    .filter(Boolean),
                                },
                              }
                            : prev,
                        )
                      }
                      placeholder="openai/gpt-4o-mini, local_qwen/qwen35-9b"
                      className="w-full rounded-lg border bg-white px-2.5 py-1 font-mono text-xs dark:bg-slate-900"
                    />
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>

      {/* 3. 32GB Memory Budget, Runtime Defaults & KB Mounts */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <section className="rounded-2xl border bg-white p-5 space-y-4 dark:bg-[#10141e]">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <Cpu className="h-4 w-4 text-emerald-500" />
              <h2 className="text-sm font-semibold">Runtime & 32GB Memory Budget</h2>
            </div>
            <button
              disabled={savingConfig || !config}
              onClick={() => void handleSaveConfig()}
              className="flex items-center gap-1.5 rounded-xl bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
            >
              <Save className="h-3.5 w-3.5" />
              Save
            </button>
          </div>

          {config ? (
            <div className="space-y-3 text-xs">
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="block text-[11px] text-slate-500 mb-1">Default Engine</label>
                  <select
                    value={config.runtime.default_engine}
                    onChange={(e) =>
                      setConfig({
                        ...config,
                        runtime: { ...config.runtime, default_engine: e.target.value as EngineKind },
                      })
                    }
                    className="w-full rounded-lg border bg-slate-50 px-2.5 py-1.5 dark:bg-slate-900"
                  >
                    <option value="deepagents">deepagents</option>
                    <option value="native">native</option>
                  </select>
                </div>
                <div>
                  <label className="block text-[11px] text-slate-500 mb-1">Default Mode</label>
                  <select
                    value={config.runtime.default_mode}
                    onChange={(e) =>
                      setConfig({
                        ...config,
                        runtime: { ...config.runtime, default_mode: e.target.value as PermissionMode },
                      })
                    }
                    className="w-full rounded-lg border bg-slate-50 px-2.5 py-1.5 dark:bg-slate-900"
                  >
                    <option value="plan">plan</option>
                    <option value="accept-edits">accept-edits</option>
                    <option value="auto">auto</option>
                  </select>
                </div>
              </div>

              <div>
                <div className="flex justify-between mb-1">
                  <label className="text-[11px] text-slate-500">Local Models Memory Budget (GB of 32GB)</label>
                  <span className="font-mono font-semibold">{config.memory_budget.local_models_memory_budget_gb} GB</span>
                </div>
                <input
                  type="range"
                  min={4}
                  max={28}
                  step={0.5}
                  value={config.memory_budget.local_models_memory_budget_gb}
                  onChange={(e) =>
                    setConfig({
                      ...config,
                      memory_budget: {
                        ...config.memory_budget,
                        local_models_memory_budget_gb: Number(e.target.value),
                      },
                    })
                  }
                  className="w-full"
                />
              </div>

              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="block text-[11px] text-slate-500 mb-1">Max Turns / Request</label>
                  <input
                    type="number"
                    value={config.runtime.max_turns}
                    onChange={(e) =>
                      setConfig({
                        ...config,
                        runtime: { ...config.runtime, max_turns: Number(e.target.value) },
                      })
                    }
                    className="w-full rounded-lg border bg-slate-50 px-2.5 py-1.5 font-mono dark:bg-slate-900"
                  />
                </div>
                <div>
                  <label className="block text-[11px] text-slate-500 mb-1">Compact Threshold (tokens)</label>
                  <input
                    type="number"
                    value={config.runtime.compact_token_threshold}
                    onChange={(e) =>
                      setConfig({
                        ...config,
                        runtime: { ...config.runtime, compact_token_threshold: Number(e.target.value) },
                      })
                    }
                    className="w-full rounded-lg border bg-slate-50 px-2.5 py-1.5 font-mono dark:bg-slate-900"
                  />
                </div>
              </div>

              <div>
                <label className="block text-[11px] text-slate-500 mb-1">Outputs Archive Root</label>
                <input
                  value={config.outputs_root}
                  onChange={(e) => setConfig({ ...config, outputs_root: e.target.value })}
                  className="w-full rounded-lg border bg-slate-50 px-2.5 py-1.5 font-mono text-[11px] dark:bg-slate-900"
                />
              </div>
            </div>
          ) : (
            <div className="text-xs text-slate-400">Loading config...</div>
          )}
        </section>

        <section className="rounded-2xl border bg-white p-5 space-y-4 dark:bg-[#10141e]">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <BookOpen className="h-4 w-4 text-indigo-500" />
              <h2 className="text-sm font-semibold">Knowledge Base Mounts (Obsidian)</h2>
            </div>
            <button
              onClick={() => setNewMountOpen(true)}
              className="flex items-center gap-1 rounded-xl border px-3 py-1.5 text-xs hover:bg-slate-100 dark:hover:bg-slate-800"
            >
              <Plus className="h-3.5 w-3.5" />
              Add Mount
            </button>
          </div>

          <div className="space-y-2.5">
            {mounts.length === 0 ? (
              <div className="text-xs text-slate-400">No KB mounts returned yet.</div>
            ) : (
              mounts.map((m) => (
                <div key={m.name} className="rounded-xl border bg-slate-50/70 p-3 text-xs dark:bg-slate-900/50 space-y-1">
                  <div className="flex items-center justify-between">
                    <span className="font-semibold">{m.name}</span>
                    {m.is_default && (
                      <span className="rounded-full bg-indigo-500/15 px-2 py-0.5 text-[10px] font-medium text-indigo-600 dark:text-indigo-300">
                        default
                      </span>
                    )}
                  </div>
                  <div className="font-mono text-[11px] text-slate-500 truncate">{m.path}</div>
                  <div className="font-mono text-[10px] text-slate-400">
                    vault: {m.vault_id || '—'} • index: {m.index_file || 'research/索引.md'}
                  </div>
                </div>
              ))
            )}
          </div>
        </section>
      </div>

      {/* Edit/Add Provider Modal */}
      {editingProvider && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 backdrop-blur-sm">
          <form
            onSubmit={(e) => void handleSaveProvider(e)}
            className="w-full max-w-lg rounded-2xl border bg-white p-5 shadow-2xl dark:bg-[#10141e] space-y-3 text-xs"
          >
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold">
                {isNewProvider ? 'Add API Provider' : `Edit Provider: ${editingProvider.id}`}
              </h3>
              <button type="button" onClick={() => setEditingProvider(null)} className="text-slate-400">
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="grid grid-cols-2 gap-2.5">
              <div>
                <label className="block text-[11px] text-slate-500 mb-1">Provider ID</label>
                <input
                  required
                  disabled={!isNewProvider}
                  value={editingProvider.id}
                  onChange={(e) => setEditingProvider({ ...editingProvider, id: e.target.value })}
                  className="w-full rounded-lg border bg-slate-50 px-2.5 py-1.5 font-mono dark:bg-slate-900 disabled:opacity-60"
                />
              </div>
              <div>
                <label className="block text-[11px] text-slate-500 mb-1">Kind</label>
                <select
                  value={editingProvider.kind}
                  onChange={(e) => setEditingProvider({ ...editingProvider, kind: e.target.value })}
                  className="w-full rounded-lg border bg-slate-50 px-2.5 py-1.5 dark:bg-slate-900"
                >
                  <option value="openai_compat">openai_compat</option>
                  <option value="anthropic">anthropic</option>
                  <option value="gemini">gemini</option>
                  <option value="local_mlx">local_mlx</option>
                </select>
              </div>
            </div>
            <div>
              <label className="block text-[11px] text-slate-500 mb-1">Display Name</label>
              <input
                required
                value={editingProvider.display_name}
                onChange={(e) => setEditingProvider({ ...editingProvider, display_name: e.target.value })}
                className="w-full rounded-lg border bg-slate-50 px-2.5 py-1.5 dark:bg-slate-900"
              />
            </div>
            <div>
              <label className="block text-[11px] text-slate-500 mb-1">Base URL</label>
              <input
                value={editingProvider.base_url}
                onChange={(e) => setEditingProvider({ ...editingProvider, base_url: e.target.value })}
                className="w-full rounded-lg border bg-slate-50 px-2.5 py-1.5 font-mono dark:bg-slate-900"
              />
            </div>
            <div className="grid grid-cols-2 gap-2.5">
              <div>
                <label className="block text-[11px] text-slate-500 mb-1">API Key Env Var</label>
                <input
                  value={editingProvider.api_key_env}
                  onChange={(e) => setEditingProvider({ ...editingProvider, api_key_env: e.target.value })}
                  className="w-full rounded-lg border bg-slate-50 px-2.5 py-1.5 font-mono dark:bg-slate-900"
                />
              </div>
              <div>
                <label className="block text-[11px] text-slate-500 mb-1">Set / Replace API Key (0600 .env)</label>
                <input
                  type="password"
                  value={editingProvider.api_key || ''}
                  onChange={(e) => setEditingProvider({ ...editingProvider, api_key: e.target.value })}
                  placeholder="Leave blank to keep existing"
                  className="w-full rounded-lg border bg-slate-50 px-2.5 py-1.5 font-mono dark:bg-slate-900"
                />
              </div>
            </div>
            <div>
              <label className="block text-[11px] text-slate-500 mb-1">Default Model</label>
              <input
                value={editingProvider.default_model}
                onChange={(e) => setEditingProvider({ ...editingProvider, default_model: e.target.value })}
                className="w-full rounded-lg border bg-slate-50 px-2.5 py-1.5 font-mono dark:bg-slate-900"
              />
            </div>
            <div>
              <label className="block text-[11px] text-slate-500 mb-1">Models (comma-separated)</label>
              <input
                value={modelsInput}
                onChange={(e) => setModelsInput(e.target.value)}
                className="w-full rounded-lg border bg-slate-50 px-2.5 py-1.5 font-mono dark:bg-slate-900"
              />
            </div>
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={editingProvider.enabled}
                onChange={(e) => setEditingProvider({ ...editingProvider, enabled: e.target.checked })}
              />
              Enabled
            </label>
            <div className="flex justify-end gap-2 pt-2">
              <button type="button" onClick={() => setEditingProvider(null)} className="rounded-xl border px-3 py-1.5">
                Cancel
              </button>
              <button type="submit" className="rounded-xl bg-indigo-600 px-4 py-1.5 font-medium text-white">
                Save Provider
              </button>
            </div>
          </form>
        </div>
      )}

      {/* Add KB Mount Modal */}
      {newMountOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 backdrop-blur-sm">
          <form
            onSubmit={(e) => void handleAddMount(e)}
            className="w-full max-w-md rounded-2xl border bg-white p-5 shadow-2xl dark:bg-[#10141e] space-y-3 text-xs"
          >
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold">Mount Markdown / Obsidian Vault</h3>
              <button type="button" onClick={() => setNewMountOpen(false)} className="text-slate-400">
                <X className="h-4 w-4" />
              </button>
            </div>
            <input
              required
              value={mountForm.name}
              onChange={(e) => setMountForm({ ...mountForm, name: e.target.value })}
              placeholder="Mount name (e.g. work-docs)"
              className="w-full rounded-lg border bg-slate-50 px-2.5 py-1.5 dark:bg-slate-900"
            />
            <input
              required
              value={mountForm.path}
              onChange={(e) => setMountForm({ ...mountForm, path: e.target.value })}
              placeholder="/absolute/path/to/vault"
              className="w-full rounded-lg border bg-slate-50 px-2.5 py-1.5 font-mono dark:bg-slate-900"
            />
            <input
              value={mountForm.vault_id || ''}
              onChange={(e) => setMountForm({ ...mountForm, vault_id: e.target.value })}
              placeholder="Obsidian Vault ID (optional)"
              className="w-full rounded-lg border bg-slate-50 px-2.5 py-1.5 font-mono dark:bg-slate-900"
            />
            <div className="flex justify-end gap-2">
              <button type="button" onClick={() => setNewMountOpen(false)} className="rounded-xl border px-3 py-1.5">
                Cancel
              </button>
              <button type="submit" className="rounded-xl bg-indigo-600 px-4 py-1.5 font-medium text-white">
                Add Mount
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
};
