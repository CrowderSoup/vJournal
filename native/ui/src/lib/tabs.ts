// The drawer's three tabs, the same views the web app has. A tab comes from
// the file's kind and whose it is, never from its folder: folders only show
// under Shared.
import { buildTree, type Tree } from './tree';
import type { Entry } from './types';

export type Tab = 'notes' | 'lists' | 'shared';
export const TABS: { id: Tab; label: string; icon: string }[] = [
  { id: 'notes', label: 'Notes', icon: 'note' },
  { id: 'lists', label: 'Lists', icon: 'list' },
  { id: 'shared', label: 'Shared', icon: 'people' },
];

const SHARED = 'Shared';

const label = (entry: Entry) =>
  entry.title ||
  entry.path
    .split('/')
    .at(-1)!
    .replace(/\.(md|list)$/, '');

const matches = (entry: Entry, filter: string) =>
  !filter ||
  (label(entry) + ' ' + entry.path)
    .toLowerCase()
    .includes(filter.toLowerCase());

/** The tab a file belongs on. Your own shared folders are under
 * Shared/<you>/, so they're on Shared too. */
export function tabOf(entry: Entry): Tab {
  if (entry.role !== 'owner' || entry.path.startsWith(SHARED + '/'))
    return 'shared';
  return entry.kind === 'list' ? 'lists' : 'notes';
}

/** What a tab shows. Notes and Lists are flat, by name; Shared is a tree
 * whose top level is the people sharing with you. */
export function tabTree(entries: Entry[], tab: Tab, filter = ''): Tree {
  const picked = entries.filter(
    (entry) => tabOf(entry) === tab && matches(entry, filter),
  );
  if (tab === 'shared') {
    const shared = buildTree(picked).children.find(
      (node) => node.path === SHARED,
    );
    return shared ?? { label: SHARED, path: SHARED, children: [], files: [] };
  }
  picked.sort((a, b) => label(a).localeCompare(label(b)));
  return { label: '', path: '', children: [], files: picked };
}
