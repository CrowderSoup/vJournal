import { it, expect } from 'vitest';
import { buildTree } from './tree';
import type { Entry } from './types';
const file = (path: string): Entry => ({
  id: path,
  path,
  kind: 'note',
  role: 'owner',
  revision: 1,
  state: 'clean',
  local: true,
});
it('builds nested folders and retains portable path spellings', () => {
  const tree = buildTree([
    file('Shared/alex/Plans.md'),
    file('Notes/Été.md'),
    file('Top.md'),
  ]);
  expect(tree.files.map((file) => file.path)).toEqual(['Top.md']);
  expect(
    tree.children.find((folder) => folder.label === 'Shared')?.children[0]
      .files[0].path,
  ).toBe('Shared/alex/Plans.md');
  expect(
    tree.children.find((folder) => folder.label === 'Notes')?.files[0].path,
  ).toBe('Notes/Été.md');
});
it('does not mutate input file order', () => {
  const files = [file('Z.md'), file('A.md')];
  expect(buildTree(files).files.map((file) => file.path)).toEqual([
    'A.md',
    'Z.md',
  ]);
  expect(files.map((file) => file.path)).toEqual(['Z.md', 'A.md']);
});
