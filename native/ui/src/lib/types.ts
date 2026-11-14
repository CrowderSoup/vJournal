export type Kind = 'note' | 'list' | 'attachment';
export type Role = 'owner' | 'edit' | 'read' | 'revoked';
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
        | 'get_home_pins';
    }
  | { method: 'set_home_pins'; params: { pins: string[] } }
  | { method: 'search'; params: { query: string } }
  | { method: 'backlinks'; params: { target: string } }
  | { method: 'read_note' | 'download' | 'evict'; params: { path: string } }
  | {
      method: 'write_note';
      params: { path: string; content: string; if_hash: string | null };
    }
  | { method: 'set_folders'; params: { folders: string[] | null } }
  | { method: 'related'; params: { path: string } }
  | {
      method: 'file_tags';
      params: { path: string; add?: string[]; remove?: string[] };
    };
/** An attachment's tags: its own, and those from the notes that link it. */
export interface FileTags {
  tags: string[];
  from_notes: string[];
}
