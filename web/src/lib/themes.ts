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
    name: 'Moonlight 午夜星月',
    subtitle: '深邃午夜蓝 · 星月紫光',
    mode: 'dark',
    swatches: ['#0a0d14', '#121624', '#6366f1'],
  },
  {
    id: 'aurora',
    name: 'Aurora 极光翡翠',
    subtitle: '北欧暗青 · 极光翠绿',
    mode: 'dark',
    swatches: ['#071113', '#0d1b1e', '#10b981'],
  },
  {
    id: 'amber',
    name: 'Warm Noir 琥珀黑金',
    subtitle: '暖黑胡桃 · 柔和琥珀',
    mode: 'dark',
    swatches: ['#110f0d', '#1a1714', '#f59e0b'],
  },
  {
    id: 'rose',
    name: 'Rose Velvet 玫瑰星云',
    subtitle: '暗夜莓紫 · 柔雾玫瑰',
    mode: 'dark',
    swatches: ['#120c15', '#1b1220', '#ec4899'],
  },
  {
    id: 'paper',
    name: 'Warm Paper 暖白纸墨',
    subtitle: '象牙纸感 · 静谧靛蓝',
    mode: 'light',
    swatches: ['#f8f6f2', '#ffffff', '#4f46e5'],
  },
  {
    id: 'frost',
    name: 'Glacier Mist 冰川浅蓝',
    subtitle: '清透瓷白 · 晴空天蓝',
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
