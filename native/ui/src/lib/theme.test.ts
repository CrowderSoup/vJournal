import { describe, expect, it } from 'vitest';
import { applyTheme, keepTheme, readTheme, THEME_KEY } from './theme';

const store = () => {
  const kept = new Map<string, string>();
  return {
    getItem: (key: string) => kept.get(key) ?? null,
    setItem: (key: string, value: string) => void kept.set(key, value),
    removeItem: (key: string) => void kept.delete(key),
    kept,
  };
};

describe('theme', () => {
  it('is Auto until Light or Dark is chosen, and Auto again clears it', () => {
    const s = store();
    expect(readTheme(s)).toBe('system');
    keepTheme(s, 'dark');
    expect(s.kept.get(THEME_KEY)).toBe('dark');
    expect(readTheme(s)).toBe('dark');
    keepTheme(s, 'system');
    expect(s.kept.has(THEME_KEY)).toBe(false);
    expect(readTheme(s)).toBe('system');
  });

  it('reads anything else, or a store that throws, as Auto', () => {
    const s = store();
    s.setItem(THEME_KEY, 'purple');
    expect(readTheme(s)).toBe('system');
    const broken = {
      getItem: () => {
        throw new Error('denied');
      },
      setItem: () => {},
      removeItem: () => {},
    };
    expect(readTheme(broken)).toBe('system');
    expect(() => keepTheme(broken, 'light')).not.toThrow();
  });

  it('sets data-theme for Light and Dark, and leaves it off for Auto', () => {
    const root = { dataset: {} as DOMStringMap };
    const metas = [{ content: '#F2EDE6' }, { content: '#11161D' }];
    const colours = () => metas.map((m) => m.content);
    applyTheme(root, metas, 'light', true);
    expect(root.dataset.theme).toBe('light');
    expect(colours()).toEqual(['#F2EDE6', '#F2EDE6']);
    applyTheme(root, metas, 'system', true);
    expect(root.dataset.theme).toBeUndefined();
    expect(colours()).toEqual(['#11161D', '#11161D']);
    applyTheme(root, metas, 'dark', false);
    expect(root.dataset.theme).toBe('dark');
    expect(colours()).toEqual(['#11161D', '#11161D']);
  });
});
