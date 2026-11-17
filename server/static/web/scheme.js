// Light, Dark, or Auto (the device's), chosen in the account menu and kept
// in this browser. Loaded before the page draws so it never flashes the
// wrong one. The colours follow <html data-theme> (packages/theme/tokens.css);
// Auto is no attribute. Not built from the packages: the web app's own.
(() => {
  const KEY = "vjournal-theme";
  const choice = () => {
    try { return localStorage.getItem(KEY) || "system"; } catch (_) { return "system"; }
  };
  const apply = () => {
    const root = document.documentElement;
    const chosen = choice();
    if (chosen === "light" || chosen === "dark") root.dataset.theme = chosen;
    else delete root.dataset.theme;
    // The browser's own colour (a phone's status bar). Two metas follow the
    // device; a choice sets both.
    const dark = chosen === "dark" || (chosen !== "light" && matchMedia("(prefers-color-scheme: dark)").matches);
    for (const meta of document.querySelectorAll('meta[name="theme-color"]')) {
      meta.content = dark ? "#11161D" : "#F2EDE6";
    }
  };
  window.vjournalTheme = {
    choice,
    set(next) {
      try {
        if (next === "light" || next === "dark") localStorage.setItem(KEY, next);
        else localStorage.removeItem(KEY);
      } catch (_) { /* private mode: this page only */ }
      apply();
    },
  };
  apply();
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", apply);
})();
