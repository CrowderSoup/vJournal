// How an open note's page behaves (page.css is how it looks), the same in the
// web app (server/assets/web/src/sheet.js) and the native app.

/** How long the Undo after a delete stays. */
export const UNDO_MS = 7000;

/** Scrolled this far, the bar gets its line; this far, its title, as the
 * page's own title has gone under it. */
export const LINE_AT = 8;
export const TITLE_AT = 76;

/** Keep every .notebar in step with the scroll. Returns a stop function. */
export function followScroll(win: Window = window): () => void {
  const update = () => {
    for (const bar of win.document.querySelectorAll('.notebar')) {
      bar.classList.toggle('scrolled', win.scrollY > LINE_AT);
      bar.classList.toggle('titled', win.scrollY > TITLE_AT);
    }
  };
  update();
  win.addEventListener('scroll', update, { passive: true });
  return () => win.removeEventListener('scroll', update);
}

/** Open the menu under its button, their right edges in line. On a phone
 * it's a sheet, and page.css ignores this. */
export function placeMenu(menu: HTMLElement, button: Element): void {
  const box = button.getBoundingClientRect();
  const right = document.documentElement.clientWidth - box.right;
  menu.style.setProperty('--menu-top', `${box.bottom + 6}px`);
  menu.style.setProperty('--menu-right', `${right}px`);
}

/** Up and Down move through a menu's items, round the ends. */
export function menuKeys(event: KeyboardEvent): void {
  const by = { ArrowDown: 1, ArrowUp: -1 }[event.key];
  if (!by) return;
  event.preventDefault();
  const menu = event.currentTarget as HTMLElement;
  const items = [...menu.querySelectorAll<HTMLElement>('.frame-popover-item')];
  const at = items.indexOf(document.activeElement as HTMLElement);
  const next = at < 0 ? (by > 0 ? 0 : items.length - 1) : at + by;
  items[(next + items.length) % items.length]?.focus();
}

/** Keep a list's add box above the on-screen keyboard, and --add-h at its
 * height. Android shrinks the page for the keyboard; iOS only shrinks what's
 * visible of it and leaves fixed boxes behind the keyboard, so there it's
 * lifted by however much is covered. Returns a stop function. */
export function pinAddBar(bar: HTMLElement): () => void {
  const root = document.documentElement;
  const sized = new ResizeObserver(() =>
    root.style.setProperty('--add-h', `${bar.offsetHeight}px`),
  );
  sized.observe(bar);
  const seen = window.visualViewport;
  const place = () => {
    if (!seen) return;
    const covered = Math.max(0, window.innerHeight - seen.height - seen.offsetTop);
    bar.style.transform = covered ? `translateY(-${covered}px)` : '';
    bar.classList.toggle('keyboard', covered > 0);
  };
  seen?.addEventListener('resize', place);
  seen?.addEventListener('scroll', place);
  place();
  return () => {
    sized.disconnect();
    seen?.removeEventListener('resize', place);
    seen?.removeEventListener('scroll', place);
  };
}
