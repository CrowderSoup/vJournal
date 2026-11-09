import { invoke, Channel } from '@tauri-apps/api/core';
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
