import type { Entry } from './types';
export interface Tree {
  label: string;
  path: string;
  children: Tree[];
  files: Entry[];
}
export function buildTree(entries: Entry[]): Tree {
  const root: Tree = { label: 'Vault', path: '', children: [], files: [] };
  for (const entry of [...entries].sort((a, b) =>
    a.path.localeCompare(b.path),
  )) {
    let parent = root;
    const parts = entry.path.split('/');
    parts.pop();
    for (const label of parts) {
      const path = parent.path ? parent.path + '/' + label : label;
      let child = parent.children.find((node) => node.path === path);
      if (!child) {
        child = { label, path, children: [], files: [] };
        parent.children.push(child);
      }
      parent = child;
    }
    parent.files.push(entry);
  }
  return root;
}
