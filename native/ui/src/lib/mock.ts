import { extractNoteTagNames } from './collections';
import type {
  Call,
  Collection,
  CollectionShare,
  DaemonEvent,
  Entry,
  Note,
  Role,
  SearchHit,
  Status,
} from './types';
// tags: an attachment's stored tags (FileTags).
type Demo = Entry & {
  content: string;
  tags?: string[];
  shares?: CollectionShare[];
};
const seeds: Demo[] = [
  {
    id: '00000000-0000-4000-8000-000000000001',
    path: 'Notes/Welcome.md',
    kind: 'note',
    role: 'owner',
    revision: 1,
    state: 'clean',
    local: true,
    title: 'Welcome to vJournal',
    content:
      '---\ntitle: Welcome to vJournal\n---\n# A quieter place to think\n\nYour notes are ordinary files. The daemon handles sync; this window is just an editor.\n\nTry [[Notes/Field notes]] or press **Cmd-K** / **Ctrl-K** to switch.\n\n- Save explicitly with Cmd-S / Ctrl-S.\n- Open Lists/Weekend.list for a checkbox view.\n- Cloud-marked notes download on open.\n\n#journal #ideas\n',
  },
  {
    id: '00000000-0000-4000-8000-000000000002',
    path: 'Notes/Field notes.md',
    kind: 'note',
    role: 'owner',
    revision: 1,
    state: 'clean',
    local: true,
    title: 'Field notes',
    content:
      '---\ntitle: Field notes\n---\n# Small observations\n\nThe best tools leave room for thought. [[Notes/Welcome]]\n\n## Next\nExplore offline-first sync with disposable notes and backups.\n',
  },
  {
    id: '00000000-0000-4000-8000-000000000003',
    path: 'Lists/Weekend.list',
    kind: 'list',
    role: 'owner',
    revision: 1,
    state: 'clean',
    local: true,
    title: 'A good weekend',
    content:
      '---\ntype: list\ntitle: A good weekend\n---\n\n## Outside\n- [ ] Take the long way home ^walk01\n- [x] Find a quiet trail ^trail1\n\n## Create\n- [ ] Write something worth keeping [[Notes/Field notes]] ^write1\n',
  },
  {
    id: '00000000-0000-4000-8000-000000000004',
    path: 'Notes/Reading.md',
    kind: 'note',
    role: 'owner',
    revision: 1,
    state: 'metadata_only',
    local: false,
    title: 'Reading shelf',
    content:
      '---\ntitle: Reading shelf\n---\n# Downloaded on open\n\nThis body was not in the local search index until you opened it.\n',
  },
  {
    id: '00000000-0000-4000-8000-000000000005',
    path: 'Shared/alex/Plans.md',
    kind: 'note',
    role: 'read',
    revision: 1,
    state: 'clean',
    local: true,
    title: 'Shared plans',
    content:
      '# Shared plans\n\nThis demo note is read-only. Real ACL enforcement lives in the Rust daemon.\n',
  },
  {
    id: '00000000-0000-4000-8000-000000000006',
    path: 'Shared/you/Household/Chores.md',
    kind: 'note',
    role: 'owner',
    revision: 1,
    state: 'clean',
    local: true,
    title: 'Chores',
    content:
      '# Chores\n\nYour own shared folder: it lives under Shared/<you>/, like folders shared with you.\n',
  },
  {
    id: '00000000-0000-4000-8000-000000000009',
    path: 'Notes/Sunrise.png',
    kind: 'attachment',
    role: 'owner',
    revision: 1,
    state: 'clean',
    local: true,
    title: 'Sunrise.png',
    content: '',
    tags: ['photos'],
  },
];
/** What the daemon's index returns for a file: a snippet around the first
 * term (U+0002/U+0003 around the match), its #tags, a list's items. */
function mockHit(file: Demo, terms: string[]): SearchHit {
  const body = file.local ? file.content : '';
  const lower = body.toLowerCase();
  const at = terms.length ? lower.indexOf(terms[0]) : -1;
  let snippet = '';
  if (at >= 0) {
    const start = Math.max(0, at - 40);
    const end = at + terms[0].length;
    snippet =
      (start ? '…' : '') +
      body.slice(start, at) +
      '\u0002' +
      body.slice(at, end) +
      '\u0003' +
      body.slice(end, end + 60);
  }
  const tags =
    file.kind === 'note'
      ? extractNoteTagNames(file.content)
      : (file.tags ?? []);
  const hit: SearchHit = {
    id: file.id,
    title: file.title ?? file.path,
    snippet,
    tags,
  };
  if (file.kind === 'note' && /^---\n(?:[^\n]*\n)*?list\s*:/.test(file.content))
    hit.item_note = true;
  if (file.kind === 'list') {
    const items = [...body.matchAll(/^- \[( |x|X)\] /gm)];
    hit.items = [items.filter((m) => m[1] === ' ').length, items.length];
  }
  return hit;
}
export function createMock() {
  const files = new Map(seeds.map((seed) => [seed.path, { ...seed }]));
  const listeners = new Set<(event: DaemonEvent) => void>();
  let cursor = 1;
  let folders: string[] | null = ['Notes', 'Lists', 'Shared'];
  // The demo pins today's note and the weekend list.
  let homePins = ['today', '00000000-0000-4000-8000-000000000003'];
  let collections: Collection[] = [
    {
      id: '10000000-0000-4000-8000-000000000001',
      tag: 'journal',
      tag_key: 'journal',
      name: 'Journal',
      colour: 'teal',
      description: 'Everyday notes and ideas.',
      overview_note_id: '00000000-0000-4000-8000-000000000001',
      hide_prefix: '',
      is_archived: false,
      owner: 'you',
      role: 'owner',
      shares: [],
      updated_at: Date.now(),
    },
  ];
  const emit = (event: DaemonEvent) => {
    for (const listener of listeners) listener(event);
  };
  const hash = async (text: string) =>
    Array.from(
      new Uint8Array(
        await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text)),
      ),
    )
      .map((byte) => byte.toString(16).padStart(2, '0'))
      .join('');
  const status = (): Status => ({
    cursor,
    files: files.size,
    queued: 0,
    conflicts: 0,
    metadata_only: [...files.values()].filter((file) => !file.local).length,
  });
  const selected = (path: string) =>
    folders === null ||
    folders.some((folder) =>
      path.toLowerCase().startsWith(folder.toLowerCase() + '/'),
    );
  const get = (path: string) => {
    const file = files.get(path);
    if (!file) throw new Error('404: note not found');
    return file;
  };
  const open = async (path: string): Promise<Note> => {
    const file = get(path);
    if (!file.local) {
      file.local = true;
      file.state = 'clean';
      emit({ type: 'file_changed', path });
    }
    return {
      path,
      content: file.content,
      hash: await hash(file.content),
      readonly: file.role === 'read' || file.role === 'revoked',
    };
  };
  return {
    /** The demo's add_attachment: an empty image, numbered like the daemon. */
    attach(name: string): string {
      const dot = name.lastIndexOf('.');
      const stem = dot > 0 ? name.slice(0, dot) : name;
      const ext = dot > 0 ? name.slice(dot) : '';
      let path = `Notes/${name}`;
      for (let n = 2; files.has(path); n++) path = `Notes/${stem} ${n}${ext}`;
      files.set(path, {
        id: crypto.randomUUID(),
        path,
        kind: 'attachment',
        role: 'owner',
        revision: 0,
        state: 'dirty',
        local: true,
        title: path.split('/').at(-1)!,
        content: '',
      });
      emit({ type: 'file_changed', path });
      return path.split('/').at(-1)!;
    },
    subscribe(listener: (event: DaemonEvent) => void) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    async request<T>(call: Call): Promise<T> {
      let result: unknown;
      switch (call.method) {
        case 'status':
          result = status();
          break;
        case 'files':
          result = [...files.values()].map(
            ({ content: _, tags: __, shares: ___, ...entry }) => entry,
          );
          break;
        case 'conflicts':
          result = [];
          break;
        case 'get_folders':
          result = folders;
          break;
        case 'get_home_pins':
          result = homePins;
          break;
        case 'set_home_pins':
          homePins = [...new Set(call.params.pins)];
          emit({ type: 'sync_status', state: 'queued' });
          result = homePins;
          break;
        case 'get_collections':
          result = collections.map((c) => ({ ...c, shares: [...c.shares] }));
          break;
        case 'create_collection': {
          const tag = call.params.tag.trim().replace(/^#/, '');
          const tagKey = tag.toLowerCase();
          if (!tagKey || collections.some((c) => c.tag_key === tagKey))
            throw new Error('422: invalid or duplicate collection tag');
          const created: Collection = {
            id: crypto.randomUUID(),
            tag,
            tag_key: tagKey,
            name: (call.params.name ?? '').trim() || tag,
            colour: call.params.colour || 'teal',
            description: call.params.description ?? '',
            overview_note_id: call.params.overview_note_id ?? null,
            hide_prefix: call.params.hide_prefix ?? '',
            is_archived: false,
            owner: 'you',
            role: 'owner',
            shares: [],
            updated_at: Date.now(),
          };
          collections = [...collections, created];
          result = created;
          break;
        }
        case 'update_collection': {
          const existing = collections.find((c) => c.id === call.params.id);
          if (!existing) throw new Error('404: collection not found');
          const updated: Collection = {
            ...existing,
            name: call.params.name ?? existing.name,
            colour: call.params.colour ?? existing.colour,
            description: call.params.description ?? existing.description,
            overview_note_id:
              call.params.overview_note_id !== undefined
                ? call.params.overview_note_id
                : existing.overview_note_id,
            hide_prefix: call.params.hide_prefix ?? existing.hide_prefix,
            is_archived: call.params.is_archived ?? existing.is_archived,
            updated_at: Date.now(),
          };
          collections = collections.map((c) =>
            c.id === updated.id ? updated : c,
          );
          result = updated;
          break;
        }
        case 'delete_collection':
          collections = collections.filter((c) => c.id !== call.params.id);
          result = { deleted: true };
          break;
        case 'share_collection': {
          const existing = collections.find((c) => c.id === call.params.id);
          if (!existing) throw new Error('404: collection not found');
          const username = call.params.username.trim();
          const role = (call.params.role || 'edit') as Role;
          const rest = existing.shares.filter(
            (s) => s.username.toLowerCase() !== username.toLowerCase(),
          );
          const updated: Collection = {
            ...existing,
            shares: [...rest, { username, display_name: username, role }],
            updated_at: Date.now(),
          };
          collections = collections.map((c) =>
            c.id === updated.id ? updated : c,
          );
          result = updated;
          break;
        }
        case 'unshare_collection': {
          const existing = collections.find((c) => c.id === call.params.id);
          if (!existing) throw new Error('404: collection not found');
          const username = call.params.username.trim();
          const updated: Collection = {
            ...existing,
            shares: existing.shares.filter(
              (s) => s.username.toLowerCase() !== username.toLowerCase(),
            ),
            updated_at: Date.now(),
          };
          collections = collections.map((c) =>
            c.id === updated.id ? updated : c,
          );
          result = updated;
          break;
        }
        case 'set_folders':
          folders = call.params.folders;
          emit({ type: 'sync_status', state: 'queued' });
          result = folders;
          break;
        case 'sync_now':
          emit({ type: 'sync_status', state: 'syncing' });
          for (const file of files.values())
            if (selected(file.path) && !file.local) {
              file.local = true;
              file.state = 'clean';
              emit({ type: 'file_changed', path: file.path });
            }
          cursor++;
          emit({ type: 'sync_status', state: 'idle' });
          result = status();
          break;
        case 'read_note':
          result = await open(call.params.path);
          break;
        case 'download':
          await open(call.params.path);
          result = get(call.params.path);
          break;
        case 'evict': {
          const file = get(call.params.path);
          if (selected(file.path))
            throw new Error('Exclude this folder before eviction');
          file.local = false;
          file.state = 'metadata_only';
          emit({ type: 'file_changed', path: file.path });
          result = status();
          break;
        }
        case 'search': {
          const terms = call.params.query
            .replaceAll('"', '')
            .replaceAll('*', '')
            .split(/\s+AND\s+/i)
            .map((word) => word.toLowerCase())
            .filter(Boolean);
          result = [...files.values()]
            .filter((file) =>
              terms.every((term) =>
                (
                  file.title +
                  ' ' +
                  file.path +
                  ' ' +
                  (file.local ? file.content : '')
                )
                  .toLowerCase()
                  .includes(term),
              ),
            )
            .map((file) => mockHit(file, terms));
          break;
        }
        case 'related':
          // The demo has no embeddings: the other notes stand in.
          result = [...files.values()]
            .filter((f) => f.kind === 'note' && f.path !== call.params.path)
            .slice(0, 3)
            .map((f) => ({ id: f.id, path: f.path, title: f.title ?? f.path }));
          break;
        case 'file_tags': {
          const file = files.get(call.params.path);
          if (!file || (file.kind !== 'attachment' && file.kind !== 'list'))
            throw new Error("422: a note's tags are in its text");
          const key = (t: string) => t.replace(/^#/, '').toLowerCase();
          const own = (file.tags ?? []).filter(
            (t) => !(call.params.remove ?? []).some((r) => key(r) === key(t)),
          );
          for (const t of call.params.add ?? [])
            if (!own.some((o) => key(o) === key(t)))
              own.push(t.replace(/^#/, ''));
          file.tags = own.sort((a, b) => key(a).localeCompare(key(b)));
          // The demo's notes don't embed it, so it has no tags from them.
          result = { tags: file.tags, from_notes: [] };
          break;
        }
        case 'backlinks':
          result = [...files.values()]
            .filter(
              (file) =>
                file.local && file.content.includes('[[' + call.params.target),
            )
            .map((file) => file.id);
          break;
        case 'retag_note': {
          // The demo's stand-in for the daemon's retag (vj-model, held to
          // the server by fixtures): tags go in a frontmatter list, or out
          // of it and the body.
          const file = get(call.params.path);
          if (file.kind !== 'note')
            throw new Error("422: only a note's text holds its tags");
          if (file.role === 'read' || file.role === 'revoked')
            throw new Error('403: read-only');
          const key = (t: string) => t.replace(/^#/, '').toLowerCase();
          const gone = new Set((call.params.remove ?? []).map(key));
          let text = file.content;
          const fm = /^---\n([\s\S]*?)\n---\n/.exec(text);
          let listed: string[] = [];
          let body = text;
          let rest = '';
          if (fm) {
            body = text.slice(fm[0].length);
            const lines = fm[1].split('\n');
            const at = lines.findIndex((l) => /^tags?\s*:/i.test(l));
            if (at >= 0) {
              let end = at + 1;
              while (end < lines.length && /^\s*-/.test(lines[end])) end++;
              const inline = lines[at].replace(/^tags?\s*:/i, '').trim();
              listed = [
                ...inline.replace(/[[\]]/g, '').split(/[,\s]+/),
                ...lines
                  .slice(at + 1, end)
                  .map((l) => l.replace(/^\s*-\s*/, '')),
              ].filter(Boolean);
              lines.splice(at, end - at);
            }
            rest = lines.join('\n');
          }
          const have = new Set(extractNoteTagNames(file.content).map(key));
          listed = listed.filter((t) => !gone.has(key(t)));
          for (const t of call.params.add ?? [])
            if (!have.has(key(t)) && !gone.has(key(t))) listed.push(t);
          body = body.replace(/(^|\s)#([^\s#]+)/g, (m, pre, name) =>
            gone.has(key(name)) ? pre : m,
          );
          const block = [
            rest.trim() ? rest : '',
            listed.length
              ? 'tags:\n' + listed.map((t) => `  - ${t}`).join('\n')
              : '',
          ]
            .filter(Boolean)
            .join('\n');
          text = block ? `---\n${block}\n---\n${body}` : body;
          file.content = text;
          file.revision++;
          cursor++;
          emit({ type: 'file_changed', path: file.path });
          result = await open(file.path);
          break;
        }
        case 'delete_note': {
          const { path, if_hash } = call.params;
          const file = get(path);
          if (file.role !== 'owner')
            throw new Error('403: only its owner can delete it');
          if (!file.local || if_hash !== (await hash(file.content)))
            throw new Error('409: note changed; re-read before deleting');
          files.delete(path);
          cursor++;
          emit({ type: 'file_changed', path });
          result = { deleted: true };
          break;
        }
        case 'rename_note': {
          const file = get(call.params.path);
          if (file.role !== 'owner')
            throw new Error('403: only its owner can rename it');
          const stem = call.params.name.trim().replace(/\.md$/i, '');
          if (!stem || /[/\\:*?"<>|]/.test(stem) || stem.startsWith('.'))
            throw new Error("422: that name can't be used");
          const folder = file.path.split('/').slice(0, -1).join('/');
          let path = `${folder}/${stem}.md`;
          for (let n = 2; files.has(path) && path !== file.path; n++)
            path = `${folder}/${stem} ${n}.md`;
          const old = file.path;
          files.delete(old);
          file.path = path;
          if (!/^title:/m.test(file.content)) file.title = stem;
          files.set(path, file);
          cursor++;
          emit({ type: 'file_changed', path: old });
          result = await open(path);
          break;
        }
        case 'file_shares':
        case 'share_file':
        case 'unshare_file': {
          const file = get(call.params.path);
          if (file.kind !== 'list' || file.role !== 'owner')
            throw new Error('403: only its owner can share it');
          let shares = file.shares ?? [];
          if (call.method !== 'file_shares') {
            const username = call.params.username.trim();
            shares = shares.filter((s) => s.username !== username);
            if (call.method === 'share_file')
              shares = [
                ...shares,
                {
                  username,
                  display_name: username,
                  role: call.params.role as Role,
                },
              ];
          }
          file.shares = shares;
          result = { shares, people: shares.map((s) => s.username) };
          break;
        }
        case 'write_note': {
          const { path, content, if_hash } = call.params;
          let file = files.get(path);
          if (file?.role === 'read' || file?.role === 'revoked')
            throw new Error('403: read-only');
          if (new TextEncoder().encode(content).length > 2_000_000)
            throw new Error('413: app editing size limit');
          if (file && (!file.local || if_hash !== (await hash(file.content))))
            throw new Error('409: note changed; editor buffer retained');
          if (!file && if_hash !== null)
            throw new Error('409: note disappeared');
          if (!file) {
            file = {
              id: crypto.randomUUID(),
              path,
              kind: path.endsWith('.list') ? 'list' : 'note',
              role: 'owner',
              revision: 0,
              state: 'clean',
              local: true,
              content: '',
            };
            files.set(path, file);
          }
          file.content = content;
          file.revision++;
          cursor++;
          emit({ type: 'file_changed', path });
          result = await open(path);
          break;
        }
      }
      return result as T;
    },
  };
}
