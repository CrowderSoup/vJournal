import { describe as group, it, expect } from 'vitest';
import { describe, reportUnhandled } from './errors';

group('reportUnhandled', () => {
  it('passes on errors and rejections, and stops when asked', () => {
    const target = new EventTarget() as unknown as Window;
    const seen: string[] = [];
    const stop = reportUnhandled(target, (message) => seen.push(message));
    const error = Object.assign(new Event('error'), {
      error: new TypeError('x is undefined'),
    });
    target.dispatchEvent(error);
    const rejection = Object.assign(new Event('unhandledrejection'), {
      reason: 'sync gave up',
    });
    target.dispatchEvent(rejection);
    stop();
    target.dispatchEvent(error);
    expect(seen).toEqual([
      'TypeError: x is undefined',
      'Unhandled rejection: sync gave up',
    ]);
  });

  it('describes things that are not errors', () => {
    expect(describe(42)).toEqual({ message: '42', stack: undefined });
  });
});
