import { it, expect } from 'vitest';
import { badge, reported, requested } from './sync';

it('shows a requested sync as queued unless it is already running', () => {
  expect(requested('idle')).toBe('queued');
  expect(requested('paused')).toBe('queued');
  expect(requested('syncing')).toBe('syncing');
});

it('never leaves disconnected on its own', () => {
  // The subscription is gone: a later successful call must not suggest the
  // engine will report back.
  expect(requested('disconnected')).toBe('disconnected');
  expect(reported('disconnected', 'idle')).toBe('disconnected');
});

it('follows the engine and ignores states it does not know', () => {
  expect(reported('queued', 'syncing')).toBe('syncing');
  expect(reported('syncing', 'paused')).toBe('paused');
  expect(reported('idle', 'disconnected')).toBe('disconnected');
  expect(reported('idle', 'indexing')).toBe('idle');
});

it('puts the badge in order of what matters most', () => {
  expect(badge('disconnected', 3, false)).toEqual({
    text: 'Not syncing',
    dot: 'off',
  });
  expect(badge('syncing', 3, false).text).toBe('Syncing…');
  expect(badge('paused', 2, false).text).toBe('Sync paused');
  expect(badge('idle', 2, false).text).toBe('Waiting to sync');
  expect(badge('paused', 0, false)).toEqual({
    text: 'Sync paused',
    dot: 'off',
  });
  expect(badge('idle', 0, false)).toEqual({ text: 'Synced', dot: '' });
  expect(badge('idle', 0, true).text).toBe('Demo vault');
});

it('says why a sync paused, but only while it is paused', () => {
  const why = 'Daily/2026-11-18.md: a local file is in the way';
  expect(badge('paused', 1, false, why)).toEqual({
    text: 'Sync paused',
    dot: 'off',
    detail: why,
  });
  expect(badge('paused', 0, false, '  ')).toEqual({
    text: 'Sync paused',
    dot: 'off',
  });
  expect(badge('idle', 0, false, why).detail).toBeUndefined();
  expect(badge('syncing', 0, false, why).detail).toBeUndefined();
  expect(badge('disconnected', 0, false, why).detail).toBeUndefined();
});
