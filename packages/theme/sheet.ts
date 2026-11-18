// Swipe a bottom sheet down to close it, as phones' own sheets do. Shared by
// the web app (server/assets/web/src/sheet.js) and the native app, which
// tell it which sheets they have and how each one closes.
//
// A drag starts only when it's downward and whatever you touched has nothing
// left to scroll up to, so scrolling a long sheet still scrolls it. It's for
// touch: a mouse never drags a sheet.

export interface Sheet {
  /** The element that moves: an open sheet, matched from the touched element. */
  find(target: Element): HTMLElement | null;
  /** Close it, the way its own close button or scrim would. */
  close(sheet: HTMLElement): void;
}

/** Past this, a release closes the sheet. */
export const CLOSE_DISTANCE = 96;
/** A flick this fast (px/ms) closes it from a shorter drag. */
export const CLOSE_SPEED = 0.6;
/** Movement before a touch counts as a drag, not a tap. */
const SLOP = 8;

/** Whether a drag of `distance` px over `ms` lets go of the sheet. */
export function shouldClose(distance: number, ms: number): boolean {
  if (distance >= CLOSE_DISTANCE) return true;
  return distance >= SLOP * 3 && distance / Math.max(ms, 1) >= CLOSE_SPEED;
}

/** Whether `el`, or anything between it and `sheet`, is scrolled down. */
function scrolledDown(el: Element | null, sheet: HTMLElement): boolean {
  for (let node = el; node; node = node.parentElement) {
    if (node.scrollTop > 0) return true;
    if (node === sheet) return false;
  }
  return false;
}

/** Start listening on `doc` for the given sheets. Returns a stop function. */
export function swipeSheetsClosed(sheets: Sheet[], doc: Document = document): () => void {
  let sheet: HTMLElement | null = null;
  let owner: Sheet | null = null;
  let startY = 0;
  let startX = 0;
  let startT = 0;
  let distance = 0;
  let dragging = false;

  const reset = () => {
    sheet = owner = null;
    dragging = false;
    distance = 0;
  };

  const start = (event: TouchEvent) => {
    reset();
    if (event.touches.length !== 1) return;
    const target = event.target as Element | null;
    if (!target?.closest) return;
    for (const candidate of sheets) {
      const found = candidate.find(target);
      if (found) {
        if (scrolledDown(target, found)) return;
        sheet = found;
        owner = candidate;
        break;
      }
    }
    if (!sheet) return;
    startY = event.touches[0].clientY;
    startX = event.touches[0].clientX;
    startT = event.timeStamp;
  };

  const move = (event: TouchEvent) => {
    if (!sheet) return;
    const dy = event.touches[0].clientY - startY;
    const dx = event.touches[0].clientX - startX;
    if (!dragging) {
      // Up, or sideways: not ours, leave it to the page.
      if (dy < -SLOP || Math.abs(dx) > Math.abs(dy) + SLOP) return reset();
      if (dy < SLOP) return;
      dragging = true;
      startY += SLOP;
    }
    event.preventDefault();
    distance = Math.max(0, event.touches[0].clientY - startY);
    sheet.style.transition = 'none';
    sheet.style.animation = 'none';
    sheet.style.transform = `translateY(${distance}px)`;
  };

  const end = (event: TouchEvent) => {
    if (!sheet || !owner) return;
    const moved = sheet;
    if (dragging) {
      // Let its own transition take it from here: off the screen, or back.
      moved.style.transition = '';
      if (shouldClose(distance, event.timeStamp - startT)) {
        owner.close(moved);
        moved.style.transform = '';
      } else {
        moved.style.transition = 'transform 0.2s ease';
        moved.style.transform = '';
        moved.addEventListener('transitionend', () => (moved.style.transition = ''), { once: true });
      }
      moved.style.animation = '';
    }
    reset();
  };

  const options = { passive: false } as const;
  doc.addEventListener('touchstart', start, { passive: true });
  doc.addEventListener('touchmove', move, options);
  doc.addEventListener('touchend', end);
  doc.addEventListener('touchcancel', end);
  return () => {
    doc.removeEventListener('touchstart', start);
    doc.removeEventListener('touchmove', move);
    doc.removeEventListener('touchend', end);
    doc.removeEventListener('touchcancel', end);
  };
}
