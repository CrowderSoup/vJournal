import { describe, it, expect } from 'vitest';
import { attachName } from './attach';

describe('attachName', () => {
  const now = new Date(2026, 10, 13, 9, 30);
  it('keeps a real name, without its folder', () => {
    expect(attachName('Beach day.JPEG', now)).toBe('Beach day.jpg');
    expect(attachName('C:\\Users\\a\\scan.pdf', now)).toBe('scan.pdf');
  });
  it('dates a name that says nothing', () => {
    expect(attachName('image.png', now)).toBe('Photo 2026-11-13 0930.png');
    expect(attachName('blob.pdf', now)).toBe('File 2026-11-13 0930.pdf');
  });
});
