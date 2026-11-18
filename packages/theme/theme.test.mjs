// The theme's promises that CSS can't check for itself.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

const read = (name) => readFileSync(new URL(name, import.meta.url), 'utf8');
const tokens = read('./tokens.css');
const frame = read('./frame.css');

// The custom properties declared in the first block that follows `opener`.
function declarations(css, opener) {
  const at = css.indexOf(opener);
  assert.notEqual(at, -1, `no block opening with ${opener}`);
  const start = css.indexOf('{', at + opener.length - 1);
  const end = css.indexOf('}', start);
  const body = css.slice(start + 1, end);
  return new Map(
    [...body.matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)].map((m) => [m[1], m[2].trim()]),
  );
}

const light = declarations(tokens, ':root {');
const darkByDevice = declarations(tokens, ':root:not([data-theme="light"]) {');
const darkByPage = declarations(tokens, ':root[data-theme="dark"] {');

test('dark looks the same whether the device or the page asks for it', () => {
  assert.deepEqual([...darkByPage], [...darkByDevice]);
});

test('every dark colour has a light one', () => {
  const missing = [...darkByDevice.keys()].filter((name) => !light.has(name));
  assert.deepEqual(missing, []);
});

test('frame.css only uses variables tokens.css defines', () => {
  const used = new Set([...frame.matchAll(/var\((--[\w-]+)/g)].map((m) => m[1]));
  const missing = [...used].filter((name) => !light.has(name));
  assert.deepEqual(missing, []);
});

test("frame.css only styles frame- classes, so it can't change what an app already draws", () => {
  const css = frame.replace(/\/\*[\s\S]*?\*\//g, '');
  const classes = new Set([...css.matchAll(/\.([a-z][\w-]*)/g)].map((m) => m[1]));
  // .bottombar is components.css's, hidden only inside .frame; .i is the
  // icon class, coloured only inside a .frame-link.
  const allowed = (name) => name.startsWith('frame') || name === 'bottombar' || name === 'i';
  assert.deepEqual([...classes].filter((name) => !allowed(name)), []);
});

test('a sheet lets go after a long drag or a quick flick, not a nudge', async () => {
  const { shouldClose, CLOSE_DISTANCE } = await import('./sheet.ts');
  assert.equal(shouldClose(CLOSE_DISTANCE, 2000), true); // a slow, long drag
  assert.equal(shouldClose(40, 40), true); // a flick
  assert.equal(shouldClose(40, 400), false); // a slow nudge springs back
  assert.equal(shouldClose(10, 5), false); // a twitch, however fast
});

test('the pinned sidebar sits above the page, so the home hills stay behind it', () => {
  const desktop = frame.slice(frame.indexOf('@media (min-width: 900px)'));
  assert.match(desktop.slice(0, desktop.indexOf('}', desktop.indexOf('.frame-sidebar {'))), /z-index:\s*1;/);
});
