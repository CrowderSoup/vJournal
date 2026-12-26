/** Back, as a phone does it: Android's Back button and swipe follow the
 * webview's history, and with none they leave the app. So each layer that's
 * open (a page, a note on it, a sheet over that) keeps one history entry, and
 * going back a step closes the top layer.
 *
 * `depth` is how many layers are open. The page calls `settle` when that
 * changes and `arrived` when history lands on entry n (0 is home). History
 * moves later, not at once, so one move is made at a time. */
export function backStack(host: {
  depth(): number;
  /** Close the top layer. */
  close(): void;
  /** Add history entry n; `arrived(n)` follows. */
  push(n: number): void;
  /** Move back by -n entries; `arrived` follows. */
  go(by: number): void;
}) {
  let entries = 0;
  let moving = false;
  function settle() {
    if (moving) return;
    const want = host.depth();
    if (want > entries) {
      moving = true;
      host.push(++entries);
    } else if (want < entries) {
      const by = want - entries;
      entries = want;
      moving = true;
      host.go(by);
    }
  }
  return {
    settle,
    arrived(at: number) {
      if (at > entries) {
        // Forward, to a layer that was closed: there's nothing there now.
        moving = true;
        host.go(entries - at);
        return;
      }
      moving = false;
      const steps = entries - at;
      entries = at;
      for (let i = 0; i < steps && host.depth() > at; i++) host.close();
      settle();
    },
  };
}
