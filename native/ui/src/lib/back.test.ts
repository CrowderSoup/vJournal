import { describe, expect, it } from 'vitest';
import { backStack } from './back';

/** A phone: history entries, and layers open in the app. */
function phone() {
  const app = { layers: [] as string[], at: 0, top: 0, left: false };
  const moves: (() => void)[] = [];
  const back = backStack({
    depth: () => app.layers.length,
    close: () => void app.layers.pop(),
    push: (n) => {
      app.at = app.top = n;
      moves.push(() => back.arrived(n));
    },
    go: (by) =>
      moves.push(() => {
        app.at += by;
        back.arrived(app.at);
      }),
  });
  const run = () => {
    while (moves.length) moves.shift()!();
  };
  return {
    app,
    open(...names: string[]) {
      app.layers.push(...names);
      back.settle();
    },
    close() {
      app.layers.pop();
      back.settle();
    },
    run,
    press(by = -1) {
      if (app.at + by < 0) app.left = true;
      else if (app.at + by <= app.top) back.arrived((app.at += by));
      run();
    },
  };
}

describe('Back', () => {
  it('closes one layer at a time, then leaves the app', () => {
    const p = phone();
    p.open('results');
    p.run();
    p.open('note');
    p.run();
    p.open('menu');
    p.run();
    p.press();
    expect(p.app.layers).toEqual(['results', 'note']);
    p.press();
    p.press();
    expect(p.app.layers).toEqual([]);
    expect(p.app.left).toBe(false);
    p.press();
    expect(p.app.left).toBe(true);
  });
  it('takes one press at home after a layer was closed in the app', () => {
    const p = phone();
    p.open('note', 'menu');
    p.run();
    expect(p.app.at).toBe(2);
    p.close();
    p.close();
    p.run();
    expect(p.app.at).toBe(0);
    p.press();
    expect(p.app.left).toBe(true);
  });
  it('keeps a note opened while the sheet before it was still closing', () => {
    const p = phone();
    p.open('switcher');
    p.run();
    p.close(); // history hasn't moved yet
    p.open('note');
    p.run();
    expect(p.app.layers).toEqual(['note']);
    expect(p.app.at).toBe(1);
  });
  it('does not go forward to a layer that is closed', () => {
    const p = phone();
    p.open('note');
    p.run();
    p.press();
    p.press(1);
    expect(p.app.at).toBe(0);
    expect(p.app.layers).toEqual([]);
  });
});
