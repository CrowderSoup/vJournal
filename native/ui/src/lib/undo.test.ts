import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { undoable } from './undo';

describe('undoable', () => {
  beforeEach(() => void vi.useFakeTimers());
  afterEach(() => void vi.useRealTimers());
  const setup = () => {
    const done: string[] = [];
    const later = undoable<string>(1000, async (item) => void done.push(item));
    return { done, later };
  };
  it('waits, then does it once', async () => {
    const { done, later } = setup();
    later.schedule('a');
    vi.advanceTimersByTime(999);
    expect(done).toEqual([]);
    vi.advanceTimersByTime(1);
    await later.flush();
    expect(done).toEqual(['a']);
    expect(later.undo()).toBeNull();
  });
  it('never does what was taken back', async () => {
    const { done, later } = setup();
    later.schedule('a');
    expect(later.undo()).toBe('a');
    vi.advanceTimersByTime(5000);
    await later.flush();
    expect(done).toEqual([]);
  });
  it('does the first at once when another follows', () => {
    const { done, later } = setup();
    later.schedule('a');
    later.schedule('b');
    expect(done).toEqual(['a']);
    expect(later.undo()).toBe('b');
  });
});
