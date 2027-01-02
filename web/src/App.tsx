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
          className={`flex items-center gap-2.5 rounded-xl border px-3.5 py-2.5 text-xs shadow-xl backdrop-blur ${
            t.kind === 'error'
              ? 'border-rose-500/40 bg-rose-950/90 text-rose-100'
              : t.kind === 'success'
                ? 'border-emerald-500/40 bg-emerald-950/90 text-emerald-100'
                : 'border-slate-700 bg-slate-900/95 text-slate-100'
          }`}
        >
          {t.kind === 'error' ? (
            <AlertCircle className="h-4 w-4 shrink-0 text-rose-400" />
          ) : t.kind === 'success' ? (
            <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-400" />
          ) : (
            <Info className="h-4 w-4 shrink-0 text-indigo-400" />
          )}
          <span className="flex-1">{t.message}</span>
          <button onClick={() => dismissToast(t.id)} className="text-slate-400 hover:text-white">
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      ))}
    </div>
  );
};

const Shell: React.FC = () => {
  const { page } = useApp();

  return (
    <div className="ml-shell flex h-screen w-screen gap-0 overflow-hidden">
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
