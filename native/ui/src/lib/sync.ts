/**
 * The engine's sync loop as this window sees it (vj-ipc `SyncState`):
 *
 *   idle, paused --a call that wakes sync--> queued
 *   idle, paused, queued --sync starts--> syncing --ok--> idle
 *   syncing --failed--> paused (the engine retries after a backoff)
 *   any --subscription ends--> disconnected
 *
 * Only the engine moves it, through `sync_status` events, with one local
 * exception: `requested` shows a woken sync before the engine says so.
 * `disconnected` is final for this connection: no event follows it, so nothing
 * here may leave it. Connecting again starts over at `idle`.
 */
export type SyncState =
  'idle' | 'queued' | 'syncing' | 'paused' | 'disconnected';

/** After a call that wakes sync (sync now, new folder picks) succeeded. */
export function requested(state: SyncState): SyncState {
  return state === 'syncing' || state === 'disconnected' ? state : 'queued';
}

const known: readonly string[] = [
  'idle',
  'queued',
  'syncing',
  'paused',
  'disconnected',
];

/** A `sync_status` event. A state from a newer engine changes nothing. */
export function reported(state: SyncState, next: string): SyncState {
  if (state === 'disconnected' || !known.includes(next)) return state;
  return next as SyncState;
}

/** `detail`, when there is one, says why: the engine's error over a pause. */
export type Badge = { text: string; dot: '' | 'busy' | 'off'; detail?: string };

/**
 * The sidebar's sync line. `waiting` counts local changes not yet pushed;
 * `why` is the embedded engine's last failed sync (`embedded_info.paused`),
 * shown only while paused, so a stale one never outlives the pause.
 */
export function badge(
  state: SyncState,
  waiting: number,
  demo: boolean,
  why: string | null = null,
): Badge {
  if (state === 'disconnected') return { text: 'Not syncing', dot: 'off' };
  if (state === 'syncing') return { text: 'Syncing…', dot: 'busy' };
  // A failed sync says so, changes waiting or not: "Waiting to sync" over a
  // sync that keeps failing reads as one about to happen.
  if (state === 'paused')
    return why?.trim()
      ? { text: 'Sync paused', dot: 'off', detail: why.trim() }
      : { text: 'Sync paused', dot: 'off' };
  if (state === 'queued' || waiting)
    return { text: 'Waiting to sync', dot: 'busy' };
  return { text: demo ? 'Demo vault' : 'Synced', dot: '' };
}

/**
 * The window's link to the engine:
 *
 *   offline --connect--> connecting --subscribed--> online
 *   connecting --failed, or superseded--> offline
 *   online --connect (another vault)--> connecting
 */
export type Connection = 'offline' | 'connecting' | 'online';
