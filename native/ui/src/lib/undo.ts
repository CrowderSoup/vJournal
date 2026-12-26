/** Something done a moment from now, so it can be taken back (deleting a
 * note). One at a time: scheduling another does the first straight away. If
 * the app dies in between, it wasn't done, and nothing is lost. */
export function undoable<T>(delay: number, commit: (item: T) => Promise<void>) {
  let waiting: { item: T; timer: ReturnType<typeof setTimeout> } | null = null;
  let running: Promise<void> = Promise.resolve();
  /** Do it now, if it's waiting; settles once it, and any before it, are done. */
  function flush(): Promise<void> {
    if (waiting) {
      const { item, timer } = waiting;
      waiting = null;
      clearTimeout(timer);
      running = Promise.all([running, commit(item)]).then(() => {});
    }
    return running;
  }
  return {
    flush,
    schedule(item: T) {
      void flush();
      waiting = { item, timer: setTimeout(() => void flush(), delay) };
    },
    /** Take it back; null when it's too late. */
    undo(): T | null {
      if (!waiting) return null;
      const { item, timer } = waiting;
      clearTimeout(timer);
      waiting = null;
      return item;
    },
  };
}
