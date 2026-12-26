export type Kind = 'note' | 'list' | 'attachment';
export type Role = 'owner' | 'edit' | 'read' | 'revoked';
export type CollectionColour = 'teal' | 'copper' | 'plum' | 'moss' | 'slate';
export interface CollectionShare {
  username: string;
  display_name: string;
  role: Role;
}
/** Who a list is shared with; `people` counts its folders' too. */
export interface FileShares {
  shares: CollectionShare[];
  people: string[];
}
export interface Collection {
  id: string;
  tag: string;
  tag_key: string;
  name: string;
  colour: CollectionColour | string;
  description: string;
  overview_note_id: string | null;
  hide_prefix: string;
  is_archived: boolean;
  owner: string;
  role: Role;
  shares: CollectionShare[];
  updated_at: number;
}
export interface Entry {
  id: string;
  path: string;
  kind: Kind;
  role: Role;
  revision: number;
  state: string;
  local: boolean;
  title?: string | null;
  /** Unix milliseconds. Absent from a daemon that predates the sidebar cap. */
  modified_at?: number;
}
export interface Note {
  path: string;
  content: string;
  hash: string;
  readonly: boolean;
}
export interface Status {
  cursor: number;
  files: number;
  queued: number;
  conflicts: number;
  metadata_only: number;
}
export interface Conflict {
  path: string;
  original_id: string;
}
export interface SearchHit {
  id: string;
  title: string;
  /** Text around the matches, each between U+0002 and U+0003. Empty when
   * nothing was typed. Absent from a daemon older than the results view. */
  snippet?: string;
  tags?: string[];
  /** A list's items: [left to do, all]. */
  items?: [number, number];
  /** A note on a list item (frontmatter `list:`): never in the Inbox. */
  item_note?: boolean;
}
export type DaemonEvent =
  | { type: 'file_changed'; path: string }
  | { type: 'conflict'; path: string }
  | { type: 'sync_status'; state: string }
  | { type: 'lagged'; missed: number };
export type Call =
  | {
      method:
        | 'status'
        | 'sync_now'
        | 'files'
        | 'conflicts'
        | 'get_folders'
        | 'get_home_pins'
        | 'get_collections';
    }
  | { method: 'set_home_pins'; params: { pins: string[] } }
  | {
      method: 'create_collection';
      params: {
        tag: string;
        name?: string;
        colour?: string;
        description?: string;
        overview_note_id?: string | null;
        hide_prefix?: string;
      };
    }
  | {
      method: 'update_collection';
      params: {
        id: string;
        name?: string;
        colour?: string;
        description?: string;
        overview_note_id?: string | null;
        hide_prefix?: string;
        is_archived?: boolean;
      };
    }
  | { method: 'delete_collection'; params: { id: string } }
  | {
      method: 'share_collection';
      params: { id: string; username: string; role: string };
    }
  | {
      method: 'unshare_collection';
      params: { id: string; username: string };
    }
  | { method: 'search'; params: { query: string } }
  | { method: 'backlinks'; params: { target: string } }
  | { method: 'read_note' | 'download' | 'evict'; params: { path: string } }
  | {
      method: 'write_note';
      params: { path: string; content: string; if_hash: string | null };
    }
  | { method: 'delete_note'; params: { path: string; if_hash: string } }
  | { method: 'rename_note'; params: { path: string; name: string } }
  | { method: 'file_shares'; params: { path: string } }
  | {
      method: 'share_file';
      params: { path: string; username: string; role: string };
    }
  | { method: 'unshare_file'; params: { path: string; username: string } }
  | { method: 'set_folders'; params: { folders: string[] | null } }
  | { method: 'related'; params: { path: string } }
  | {
      method: 'file_tags';
      params: { path: string; add?: string[]; remove?: string[] };
    }
  | {
      method: 'retag_note';
      params: { path: string; add?: string[]; remove?: string[] };
    };
/** An attachment's tags: its own, and those from the notes that link it. */
export interface FileTags {
  tags: string[];
  from_notes: string[];
}
