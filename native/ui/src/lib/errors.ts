/** Errors the app didn't handle, passed to `report` (the app process sends
 * them to GlitchTip; see src-tauri/src/telemetry.rs). The webview itself
 * never reaches the network. Returns a function that stops listening. */
export type Report = (message: string, stack: string | undefined) => void;

export function describe(reason: unknown): {
  message: string;
  stack: string | undefined;
} {
  if (reason instanceof Error)
    return {
      message: `${reason.name}: ${reason.message}`,
      stack: reason.stack,
    };
  return { message: String(reason), stack: undefined };
}

export function reportUnhandled(target: Window, report: Report): () => void {
  const onError = (event: ErrorEvent) => {
    const { message, stack } = describe(event.error ?? event.message);
    report(message, stack);
  };
  const onRejection = (event: PromiseRejectionEvent) => {
    const { message, stack } = describe(event.reason);
    report(`Unhandled rejection: ${message}`, stack);
  };
  target.addEventListener('error', onError);
  target.addEventListener('unhandledrejection', onRejection);
  return () => {
    target.removeEventListener('error', onError);
    target.removeEventListener('unhandledrejection', onRejection);
  };
}
