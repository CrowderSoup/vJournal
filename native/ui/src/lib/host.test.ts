import { describe, it, expect } from 'vitest';
import { noteHost } from './host';

function setup() {
  const calls: string[] = [];
  const host = noteHost({
    source: 'Projects/Plan.md',
    paths: () => [
      'Home.md',
      'Projects/Plan.md',
      'Projects/pic.png',
      'report.pdf',
    ],
    imageSrc: (path) => `img:${path}`,
    openPath: (path) => calls.push(`open ${path}`),
    search: (text) => calls.push(`search ${text}`),
    showTag: (tag) => calls.push(`tag ${tag}`),
    openExternal: (url) => calls.push(`url ${url}`),
  });
  return { host, calls };
}
const link = (kind: 'wiki' | 'url' | 'tag', target: string) => ({
  kind,
  target,
  embed: false,
  newTab: false,
});

describe('the app answers the editor from the local vault', () => {
  it('finds images by the name a note uses', () => {
    const { host } = setup();
    expect(host.imageUrl!('pic.png')).toBe('img:Projects/pic.png');
    expect(host.imageUrl!('report.pdf')).toBeNull();
    expect(host.imageUrl!('missing.png')).toBeNull();
  });
  it('opens notes, searches for missing ones, and hands off the rest', () => {
    const { host, calls } = setup();
    host.openLink!(link('wiki', 'Home#Intro'));
    host.openLink!(link('wiki', 'Someday'));
    host.openLink!(link('wiki', '#Intro'));
    host.openLink!(link('tag', 'project/vj'));
    host.openLink!(link('url', 'https://example.com'));
    expect(calls).toEqual([
      'open Home.md',
      'search Someday',
      'tag project/vj',
      'url https://example.com',
    ]);
  });
});

describe('attaching from the editor', () => {
  it('names files, embeds what was kept, and reports the rest', async () => {
    const problems: string[] = [];
    const host = noteHost({
      source: 'Notes/Plan.md',
      paths: () => [],
      imageSrc: () => null,
      openPath: () => {},
      search: () => {},
      showTag: () => {},
      openExternal: () => {},
      attach: async (name) => {
        if (name.endsWith('.txt')) throw new Error('422: not a photo');
        return name === 'beach.jpg' ? 'beach 2.jpg' : name;
      },
      problem: (m) => problems.push(m),
    });
    const embeds = await host.upload!([
      new File(['x'], 'beach.jpg'),
      new File(['y'], 'notes.txt'),
    ]);
    expect(embeds).toEqual(['![[beach 2.jpg]]']);
    expect(problems).toEqual(['notes.txt: not a photo']);
  });
});
