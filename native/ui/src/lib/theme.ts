// Light, Dark, or Auto (the device's), from the account menu, kept in this
// app. The colours follow <html data-theme> (packages/theme/tokens.css):
// Light and Dark set it, Auto leaves it off. The web app does the same
// (server/static/web/scheme.js), under the same key.

export type ThemeChoice = 'system' | 'light' | 'dark';
export const THEME_KEY = 'vjournal-theme';
export const THEME_CHOICES: { id: ThemeChoice; label: string }[] = [
  { id: 'system', label: 'Auto' },
  { id: 'light', label: 'Light' },
  { id: 'dark', label: 'Dark' },
];

type Store = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>;

export function readTheme(store: Store | undefined): ThemeChoice {
  try {
    const kept = store?.getItem(THEME_KEY);
    return kept === 'light' || kept === 'dark' ? kept : 'system';
  } catch {
    return 'system';
  }
}

export function keepTheme(store: Store | undefined, choice: ThemeChoice) {
  try {
    if (choice === 'system') store?.removeItem(THEME_KEY);
    else store?.setItem(THEME_KEY, choice);
  } catch {
    // Storage refused (a private window): this session only.
  }
}

/** Put a choice on the page: data-theme on <html>, and the window's own
 * colour in its theme-color metas. */
export function applyTheme(
  root: { dataset: DOMStringMap },
  metas: Iterable<{ content: string }>,
  choice: ThemeChoice,
  deviceDark: boolean,
) {
  if (choice === 'system') delete root.dataset.theme;
  else root.dataset.theme = choice;
  const dark = choice === 'dark' || (choice === 'system' && deviceDark);
  for (const meta of metas) meta.content = dark ? '#11161D' : '#F2EDE6';
}
