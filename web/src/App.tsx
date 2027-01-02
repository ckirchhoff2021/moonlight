import React from 'react';
import { AlertCircle, CheckCircle2, Info, X } from 'lucide-react';
import { AppProvider, useApp } from './lib/store';
import { Sidebar } from './components/Sidebar';
import { ChatPage } from './pages/ChatPage';
import { AutomationsPage } from './pages/AutomationsPage';
import { CapabilitiesPage } from './pages/CapabilitiesPage';
import { KnowledgeMemoryPage } from './pages/KnowledgeMemoryPage';
import { EvolutionPage } from './pages/EvolutionPage';
import { TasksPage } from './pages/TasksPage';
import { SettingsPage } from './pages/SettingsPage';

const ToastStack: React.FC = () => {
  const { toasts, dismissToast } = useApp();
  if (toasts.length === 0) return null;

  return (
    <div className="fixed bottom-4 right-4 z-50 flex flex-col gap-2 max-w-sm">
      {toasts.map((t) => (
        <div
          key={t.id}
          className={`ml-card flex items-center gap-2.5 rounded-xl border px-3.5 py-2.5 text-xs shadow-xl backdrop-blur ${
            t.kind === 'error'
              ? 'border-rose-500/45 bg-rose-500/12 text-rose-500 dark:text-rose-200'
              : t.kind === 'success'
                ? 'border-emerald-500/45 bg-emerald-500/12 text-emerald-700 dark:text-emerald-200'
                : 'border-[var(--ml-border-strong)]'
          }`}
        >
          {t.kind === 'error' ? (
            <AlertCircle className="h-4 w-4 shrink-0 text-rose-500" />
          ) : t.kind === 'success' ? (
            <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-500" />
          ) : (
            <Info className="h-4 w-4 shrink-0" style={{ color: 'var(--ml-accent-fg)' }} />
          )}
          <span className="flex-1">{t.message}</span>
          <button onClick={() => dismissToast(t.id)} className="opacity-60 hover:opacity-100">
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      ))}
    </div>
  );
};

const Shell: React.FC = () => {
  const { page } = useApp();

  const handleDesktopTitlebarMouseDown = (e: React.MouseEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    const bridge = (
      window as unknown as {
        __moonlightDesktop?: {
          isDesktopApp?: boolean;
          startWindowDrag?: () => void;
          toggleZoom?: () => void;
        };
      }
    ).__moonlightDesktop;
    if (!bridge?.isDesktopApp) return;

    const target = e.target as HTMLElement | null;
    if (!target) return;

    // Never hijack clicks on interactive controls or explicit no-drag regions
    if (
      target.closest(
        'button, a, input, textarea, select, option, label, [role="button"], [contenteditable="true"], .ml-titlebar-nodrag',
      )
    ) {
      return;
    }

    const inDragRegion = Boolean(target.closest('.ml-titlebar-drag')) || e.clientY <= 36;
    if (!inDragRegion) return;

    if (e.detail >= 2) {
      bridge.toggleZoom?.();
    } else {
      bridge.startWindowDrag?.();
    }
  };

  return (
    <div
      onMouseDown={handleDesktopTitlebarMouseDown}
      className="ml-shell flex h-screen w-screen gap-0 overflow-hidden"
    >
      <Sidebar />
      <main className="flex flex-1 min-w-0 flex-col overflow-hidden">
        {page === 'chat' && <ChatPage />}
        {page === 'capabilities' && <CapabilitiesPage />}
        {page === 'knowledge' && <KnowledgeMemoryPage />}
        {page === 'evolution' && <EvolutionPage />}
        {page === 'automations' && <AutomationsPage />}
        {page === 'tasks' && <TasksPage />}
        {page === 'settings' && <SettingsPage />}
      </main>
      <ToastStack />
    </div>
  );
};

export const App: React.FC = () => (
  <AppProvider>
    <Shell />
  </AppProvider>
);

export default App;
