import { invoke, Channel } from '@tauri-apps/api/core';
import { listen } from '@tauri-apps/api/event';
import { createMock } from './mock';
import type { Call, DaemonEvent } from './types';
const demo = createMock();
export const native = () =>
  typeof window !== 'undefined' && '__TAURI_INTERNALS__' in window;
function failure(error: unknown): Error {
  if (typeof error === 'object' && error !== null && 'message' in error)
    return new Error(
      ('code' in error ? String(error.code) + ': ' : '') +
        String(error.message),
    );
  return error instanceof Error ? error : new Error(String(error));
}
export async function request<T>(vault: string, call: Call): Promise<T> {
  try {
    return native()
      ? await invoke<T>('rpc', { vault, call })
      : await demo.request<T>(call);
  } catch (error) {
    throw failure(error);
  }
}
export async function subscribe(
  vault: string,
  listener: (event: DaemonEvent) => void,
): Promise<() => void> {
  if (!native()) return demo.subscribe(listener);
  const channel = new Channel<DaemonEvent>();
  channel.onmessage = listener;
  let id: string;
  try {
    id = await invoke<string>('subscribe', { vault, channel });
  } catch (error) {
    throw failure(error);
  }
  return () => {
    void invoke('unsubscribe', { id }).catch(() => {});
  };
}
/** The sync engine built into the app (phones; computers signed in here). */
export type EmbeddedInfo = {
  vault: string;
  signed_in: boolean;
  server: string | null;
  running: boolean;
  problem: string | null;
  /** Why the last sync failed while the engine waits to retry; else null. */
  paused: string | null;
  mobile: boolean;
};
export type LoginStep =
  | { step: 'code'; user_code: string; verification_uri: string }
  | { step: 'done' }
  | { step: 'failed'; message: string };
export async function embeddedInfo(): Promise<EmbeddedInfo | null> {
  if (!native()) return null;
  try {
    return await invoke<EmbeddedInfo>('embedded_info');
  } catch {
    return null;
  }
}
export async function embeddedLogin(
  server: string,
  name: string,
  onStep: (step: LoginStep) => void,
): Promise<void> {
  const channel = new Channel<LoginStep>();
  channel.onmessage = onStep;
  try {
    await invoke('embedded_login', { server, name, channel });
  } catch (error) {
    throw failure(error);
  }
}
/** Computers: the folder to sync. Starts syncing if it is already signed in. */
export async function embeddedSetFolder(folder: string): Promise<EmbeddedInfo> {
  try {
    return await invoke<EmbeddedInfo>('embedded_set_folder', { folder });
  } catch (error) {
    throw failure(error);
  }
}
/** Computers: the tray asks the window before quitting over unsaved notes. */
export function setUnsaved(count: number) {
  if (native()) void invoke('set_unsaved', { count }).catch(() => {});
}
export async function onQuitRequested(
  listener: (unsaved: number) => void,
): Promise<() => void> {
  if (!native()) return () => {};
  return await listen<number>('quit-requested', (event) =>
    listener(event.payload),
  );
}
export function quitApp() {
  void invoke('quit_app').catch(() => {});
}

/** A web or mail link from a note, in the browser. */
export function openExternal(url: string) {
  if (native()) void invoke('open_link', { url }).catch(() => {});
  else window.open(url, '_blank', 'noopener');
}
/** Where the webview loads a vault image from (src-tauri/src/images.rs).
 * Windows and Android webviews reach custom schemes over http. */
export function vaultImageUrl(vault: string, path: string): string | null {
  if (!native() || !vault) return null;
  const base = /Windows|Android/.test(navigator.userAgent)
    ? 'http://vjfile.localhost/'
    : 'vjfile://localhost/';
  return `${base}?${new URLSearchParams({ vault, path })}`;
}

/** Attach a photo or a PDF: the app shell checks it, takes the location
 * out and puts it in the vault (src-tauri/src/attach.rs). Resolves to the
 * name to embed. In the browser demo it's kept in memory. */
export async function addAttachment(
  vault: string,
  name: string,
  file: Blob,
): Promise<string> {
  if (!native()) return demo.attach(name);
  const bytes = new Uint8Array(await file.arrayBuffer());
  try {
    return await invoke<string>('add_attachment', bytes, {
      headers: {
        'X-Name': encodeURIComponent(name),
        'X-Vault': encodeURIComponent(vault),
      },
    });
  } catch (error) {
    throw failure(error);
  }
}

/** An error the app didn't handle, for the app process to report
 * (src-tauri/src/telemetry.rs). Nothing happens outside the native app. */
export function reportError(message: string, stack: string | undefined) {
  if (native())
    void invoke('report_ui_error', { message, stack }).catch(() => {});
}
