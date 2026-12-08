/** Runs `round` one at a time. Asked again while a round runs, it runs
 * another round after it, and the caller's promise settles only then: so
 * `await run()` always waits for what was asked before it, never returning
 * early because something else was already running (the note's saves). */
export function serialRunner(round: () => Promise<void>) {
  let inFlight: Promise<void> | null = null;
  let again = false;
  async function loop() {
    do {
      again = false;
      await round();
    } while (again);
  }
  return {
    run(): Promise<void> {
      if (inFlight) {
        again = true;
        return inFlight;
      }
      const running: Promise<void> = loop().finally(() => {
        if (inFlight === running) inFlight = null;
      });
      inFlight = running;
      return running;
    },
    get busy() {
      return inFlight !== null;
    },
    /** Forget a round left running by a session that's gone. */
    reset() {
      inFlight = null;
      again = false;
    },
  };
}
