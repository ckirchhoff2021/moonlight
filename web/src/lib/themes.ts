export type ThemeId = 'moonlight' | 'aurora' | 'amber' | 'rose' | 'paper' | 'frost';

export interface ThemeMeta {
  id: ThemeId;
  name: string;
  subtitle: string;
  mode: 'dark' | 'light';
  swatches: [string, string, string]; // [canvas, panel, accent]
}

export const THEMES: ThemeMeta[] = [
  {
    id: 'moonlight',
    name: 'Moonlight',
    subtitle: 'Midnight Navy · Lunar Indigo',
    mode: 'dark',
    swatches: ['#0a0d14', '#121624', '#6366f1'],
  },
  {
    id: 'aurora',
    name: 'Aurora Emerald',
    subtitle: 'Nordic Teal · Vibrant Emerald',
    mode: 'dark',
    swatches: ['#071113', '#0d1b1e', '#10b981'],
  },
  {
    id: 'amber',
    name: 'Warm Noir',
    subtitle: 'Espresso Charcoal · Soft Amber',
    mode: 'dark',
    swatches: ['#110f0d', '#1a1714', '#f59e0b'],
  },
  {
    id: 'rose',
    name: 'Rose Velvet',
    subtitle: 'Deep Plum · Soft Rose Glow',
    mode: 'dark',
    swatches: ['#120c15', '#1b1220', '#ec4899'],
  },
  {
    id: 'paper',
    name: 'Warm Paper',
    subtitle: 'Ivory Alabaster · Ink Indigo',
    mode: 'light',
    swatches: ['#f8f6f2', '#ffffff', '#4f46e5'],
  },
  {
    id: 'frost',
    name: 'Glacier Mist',
    subtitle: 'Cool Porcelain · Sky Blue',
    mode: 'light',
    swatches: ['#f2f6fc', '#ffffff', '#0284c7'],
  },
];

export function isValidThemeId(val: string | null): val is ThemeId {
  return Boolean(val && THEMES.some((t) => t.id === val));
}

export function getThemeMeta(id: ThemeId): ThemeMeta {
  return THEMES.find((t) => t.id === id) || THEMES[0];
}
