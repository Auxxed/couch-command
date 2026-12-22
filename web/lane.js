// Presses for the TV, sent one at a time and in the order they were made. On their own, two
// requests can overtake each other on a slow Wi-Fi moment ("down, OK" arriving as "OK, down"),
// and a held key can pile up presses that keep landing after the finger is gone.
function makeLane(send, { stale = 2500, now = () => Date.now() } = {}) {
  const waiting = [];
  let busy = false;

  async function run() {
    busy = true;
    while (waiting.length) {
      const { args, at } = waiting.shift();
      if (now() - at > stale) continue;  // too late to be what the person meant
      try {
        await send(...args);
      } catch {
        waiting.length = 0;  // the PC or the TV isn't answering: don't replay these when it's back
      }
    }
    busy = false;
  }

  // `held` marks a repeat of a key that's being held: it only goes out when nothing else is waiting.
  return function press(args, held = false) {
    if (held && busy) return false;
    waiting.push({ args, at: now() });
    if (!busy) run();
    return true;
  };
}

globalThis.makeLane = makeLane;
