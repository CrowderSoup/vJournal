// What the editor asks of the app (packages/editor/src/host.ts), answered
// from this computer's vault: links resolve the way the server resolves
// them (links.ts), and images load from the local copy, never the network.

import { isImageName, type NoteHost } from '@vjournal/editor';
import { LinkResolver } from './links';

export interface HostDeps {
  // The note the editor has open.
  source: string;
  // Every file's path, as the drawer shows them.
  paths: () => string[];
  // A URL for a vault image, or null where there's none (the browser demo).
  imageSrc: (path: string) => string | null;
  openPath: (path: string) => void;
  search: (text: string) => void;
  showTag: (tag: string) => void;
  openExternal: (url: string) => void;
}

export function noteHost(deps: HostDeps): NoteHost {
  const resolve = (target: string) =>
    new LinkResolver(deps.paths()).resolve(target.split('#')[0], deps.source);
  return {
    imageUrl(target) {
      const path = resolve(target);
      return path && isImageName(path) ? deps.imageSrc(path) : null;
    },
    openLink(link) {
      if (link.kind === 'url') return deps.openExternal(link.target);
      if (link.kind === 'tag') return deps.showTag(link.target);
      const name = link.target.split('#')[0];
      // [[#Heading]] is this note: nothing to open.
      if (!name.trim()) return;
      const path = resolve(link.target);
      if (path) deps.openPath(path);
      else deps.search(name);
    },
  };
}
