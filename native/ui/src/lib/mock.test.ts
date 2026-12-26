import { describe, it, expect } from 'vitest';
import { createMock } from './mock';
import type { Entry, Note, Status, DaemonEvent, SearchHit } from './types';
describe('memory-only browser backend', () => {
  it('keeps each demo instance isolated and uses exact hash CAS', async () => {
    const a = createMock(),
      b = createMock();
    const before = await a.request<Note>({
      method: 'read_note',
      params: { path: 'Notes/Welcome.md' },
    });
    const saved = await a.request<Note>({
      method: 'write_note',
      params: {
        path: before.path,
        content: 'new draft\r\n',
        if_hash: before.hash,
      },
    });
    expect(saved.hash).not.toBe(before.hash);
    expect(saved.content).toBe('new draft\r\n');
    await expect(
      a.request({
        method: 'write_note',
        params: { path: before.path, content: 'stale', if_hash: before.hash },
      }),
    ).rejects.toThrow('409');
    expect(
      (
        await b.request<Note>({
          method: 'read_note',
          params: { path: before.path },
        })
      ).content,
    ).toBe(before.content);
  });
  it('never permits blind overwrite or read-only edits', async () => {
    const mock = createMock();
    const note = await mock.request<Note>({
      method: 'read_note',
      params: { path: 'Shared/alex/Plans.md' },
    });
    expect(note.readonly).toBe(true);
    await expect(
      mock.request({
        method: 'write_note',
        params: { path: note.path, content: 'no', if_hash: note.hash },
      }),
    ).rejects.toThrow('403');
    await expect(
      mock.request({
        method: 'write_note',
        params: { path: 'Notes/Welcome.md', content: 'no', if_hash: null },
      }),
    ).rejects.toThrow('409');
  });
  it('deletes only the version that was read, and only your own', async () => {
    const mock = createMock();
    const read = (path: string) =>
      mock.request<Note>({ method: 'read_note', params: { path } });
    const drop = (path: string, if_hash: string) =>
      mock.request({ method: 'delete_note', params: { path, if_hash } });
    const theirs = await read('Shared/alex/Plans.md');
    await expect(drop(theirs.path, theirs.hash)).rejects.toThrow('403');
    const mine = await read('Notes/Welcome.md');
    await expect(drop(mine.path, theirs.hash)).rejects.toThrow('409');
    await drop(mine.path, mine.hash);
    const left = await mock.request<Entry[]>({ method: 'files' });
    expect(left.some((file) => file.path === mine.path)).toBe(false);
  });
  it('renames only your own note, numbering a name that is taken', async () => {
    const mock = createMock();
    const rename = (path: string, name: string) =>
      mock.request<Note>({ method: 'rename_note', params: { path, name } });
    await expect(rename('Shared/alex/Plans.md', 'Mine')).rejects.toThrow('403');
    await expect(rename('Notes/Welcome.md', 'a/b')).rejects.toThrow('422');
    expect((await rename('Notes/Welcome.md', 'Field notes')).path).toBe(
      'Notes/Field notes 2.md',
    );
    const files = await mock.request<Entry[]>({ method: 'files' });
    expect(files.some((file) => file.path === 'Notes/Welcome.md')).toBe(false);
  });
  it('searches remote metadata title but not unmaterialized body, then opens lazily', async () => {
    const mock = createMock();
    expect(
      (
        await mock.request<SearchHit[]>({
          method: 'search',
          params: { query: '"shelf"*' },
        })
      ).map((hit) => hit.id),
    ).toContain('00000000-0000-4000-8000-000000000004');
    expect(
      await mock.request<SearchHit[]>({
        method: 'search',
        params: { query: '"body"*' },
      }),
    ).toHaveLength(0);
    await mock.request({
      method: 'read_note',
      params: { path: 'Notes/Reading.md' },
    });
    expect(
      await mock.request<SearchHit[]>({
        method: 'search',
        params: { query: '"body"*' },
      }),
    ).toHaveLength(1);
    expect(
      (await mock.request<Status>({ method: 'status' })).metadata_only,
    ).toBe(0);
  });
  it('emits change/status hints and lets callers unsubscribe', async () => {
    const mock = createMock();
    const events: DaemonEvent[] = [];
    const stop = mock.subscribe((event) => events.push(event));
    await mock.request({
      method: 'read_note',
      params: { path: 'Notes/Reading.md' },
    });
    expect(events).toContainEqual({
      type: 'file_changed',
      path: 'Notes/Reading.md',
    });
    await mock.request({ method: 'sync_now' });
    expect(events).toContainEqual({ type: 'sync_status', state: 'idle' });
    stop();
    const count = events.length;
    await mock.request({ method: 'sync_now' });
    expect(events).toHaveLength(count);
  });
  it('changing folder policy does not implicitly evict cached notes', async () => {
    const mock = createMock();
    await mock.request({ method: 'set_folders', params: { folders: [] } });
    expect(await mock.request({ method: 'get_folders' })).toEqual([]);
    const before = await mock.request<Entry[]>({ method: 'files' });
    expect(before.find((file) => file.path === 'Notes/Welcome.md')?.local).toBe(
      true,
    );
    await mock.request({
      method: 'evict',
      params: { path: 'Notes/Welcome.md' },
    });
    expect(
      (await mock.request<Entry[]>({ method: 'files' })).find(
        (file) => file.path === 'Notes/Welcome.md',
      )?.local,
    ).toBe(false);
    await mock.request({ method: 'set_folders', params: { folders: null } });
    await mock.request({ method: 'sync_now' });
    expect(
      (await mock.request<Status>({ method: 'status' })).metadata_only,
    ).toBe(0);
  });
  it('refuses eviction from selected folders and exposes backlinks', async () => {
    const mock = createMock();
    await expect(
      mock.request({ method: 'evict', params: { path: 'Notes/Welcome.md' } }),
    ).rejects.toThrow('Exclude');
    expect(
      await mock.request<string[]>({
        method: 'backlinks',
        params: { target: 'Notes/Welcome' },
      }),
    ).toContain('00000000-0000-4000-8000-000000000002');
  });
  it('caps editable UTF-8 bytes, not UTF-16 string length', async () => {
    const mock = createMock();
    await expect(
      mock.request({
        method: 'write_note',
        params: {
          path: 'New.md',
          content: 'é'.repeat(1_000_001),
          if_hash: null,
        },
      }),
    ).rejects.toThrow('413');
  });
});
