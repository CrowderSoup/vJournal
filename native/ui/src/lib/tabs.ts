// Where a file belongs in the sidebar (vSuite Frame Design): Recent holds
// your notes and lists together, Shared everything shared. Notes and Lists
// are also places, each the whole kind in the main pane (Show more). A tab
// comes from the file's kind and whose it is, never from its folder: folders
// only show under Shared. The web app has the same sections.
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

/** A note or list whose name starts with "_" isn't listed: no tab, Show
 * more or search shows it. Tools keep such files for themselves. It still
 * opens by its link and syncs. The web app has the same rule. */
export const isHidden = (entry: Entry) =>
  entry.path.split('/').at(-1)!.startsWith('_');

/** The tab a file belongs on. Your own shared folders are under
 * Shared/<you>/, so they're on Shared too. */
export function tabOf(entry: Entry): Tab {
  if (entry.role !== 'owner' || entry.path.startsWith(SHARED + '/'))
    return 'shared';
  return entry.kind === 'list' ? 'lists' : 'notes';
}

/** Recent notes and lists in the sidebar. Twelve rows fit a phone's Browse
 * sheet; the rest open from Show more. A filter shows every match instead
 * of the cap. */
export const SIDEBAR_CAP = 12;

const byName = (a: Entry, b: Entry) => label(a).localeCompare(label(b));

/** Newest edit first. `modified_at` is the file's mtime, in unix
 * milliseconds. Opening a note doesn't change it. */
const byRecent = (a: Entry, b: Entry) =>
  (b.modified_at ?? 0) - (a.modified_at ?? 0) || byName(a, b);

/** What a tab lists. Attachments stay on Notes only while a filter is
 * typed, so a photo doesn't take a recent-note row. */
function listed(entries: Entry[], tab: Tab, filter: string): Entry[] {
  const filtering = filter.trim().length > 0;
  return entries.filter((entry) => {
    if (isHidden(entry) || tabOf(entry) !== tab || !matches(entry, filter))
      return false;
    return tab !== 'notes' || filtering || entry.kind !== 'attachment';
  });
}

/** What a tab shows. Notes and Lists are flat. Shared is a tree whose top
 * level is the people sharing with you. */
export function tabTree(entries: Entry[], tab: Tab, filter = ''): Tree {
  const picked = listed(entries, tab, filter);
  if (tab === 'shared') {
    const shared = buildTree(picked).children.find(
      (node) => node.path === SHARED,
    );
    return shared ?? { label: SHARED, path: SHARED, children: [], files: [] };
  }
  const filtering = filter.trim().length > 0;
  picked.sort(filtering ? byName : byRecent);
  const files =
    filtering || picked.length <= SIDEBAR_CAP
      ? picked
      : picked.slice(0, SIDEBAR_CAP);
  return { label: '', path: '', children: [], files };
}

/** Whether Show more should open the rest of this tab. */
export function sidebarMore(entries: Entry[], tab: Tab, filter = ''): boolean {
  if (filter.trim() || tab === 'shared') return false;
  return listed(entries, tab, '').length > SIDEBAR_CAP;
}

/** Every note or list on a tab, newest edit first. Show more opens this. */
export function allRecent(entries: Entry[], tab: Tab): Entry[] {
  return listed(entries, tab, '').sort(byRecent);
}

/** The sidebar's Recent: your notes and lists together, newest edit first,
 * the twelve newest. A filter shows every match, by name. */
export function recentTree(entries: Entry[], filter = ''): Tree {
  const filtering = filter.trim().length > 0;
  const picked = [
    ...listed(entries, 'notes', filter),
    ...listed(entries, 'lists', filter),
  ];
  picked.sort(filtering ? byName : byRecent);
  const files =
    filtering || picked.length <= SIDEBAR_CAP
      ? picked
      : picked.slice(0, SIDEBAR_CAP);
  return { label: '', path: '', children: [], files };
}

/** Whether Recent has more than it shows. */
export function recentMore(entries: Entry[], filter = ''): boolean {
  if (filter.trim()) return false;
  return (
    listed(entries, 'notes', '').length + listed(entries, 'lists', '').length >
    SIDEBAR_CAP
  );
}
