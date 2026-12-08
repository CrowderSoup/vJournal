import { describe, expect, it } from 'vitest';
import { serialRunner } from './serial';

describe('serialRunner', () => {
  it('waits for a running round and the one after it', async () => {
    const log: string[] = [];
    let release!: () => void;
    let rounds = 0;
    const runner = serialRunner(async () => {
      const n = ++rounds;
      log.push(`start ${n}`);
      if (n === 1) await new Promise<void>((r) => (release = r));
      log.push(`end ${n}`);
    });
    const first = runner.run();
    // The save already running when filing asks: this must not return early.
    let secondDone = false;
    const second = runner.run().then(() => {
      secondDone = true;
    });
    await Promise.resolve();
    expect(secondDone).toBe(false);
    release();
    await Promise.all([first, second]);
    expect(log).toEqual(['start 1', 'end 1', 'start 2', 'end 2']);
    expect(runner.busy).toBe(false);
  });

  it('starts fresh once idle, and after a failed round', async () => {
    let calls = 0;
    const runner = serialRunner(async () => {
      calls++;
      if (calls === 1) throw new Error('boom');
    });
    await expect(runner.run()).rejects.toThrow('boom');
    expect(runner.busy).toBe(false);
    await runner.run();
    expect(calls).toBe(2);
  });
});
