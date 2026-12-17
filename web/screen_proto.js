// Decides what to do with one live-screen frame before any JPEG decode.
// The server only keeps a couple of frames in flight, so the ack has to go
// out on arrival. Waiting for decode stalls the stream; queueing keeps the
// newest frame when a decode is already running.
function planBinaryFrame(state, frame) {
  if (!frame || frame.byteLength <= 8) {
    return { ack: false, use: false, queue: false, gen: 0, seq: 0 };
  }
  const view = new DataView(frame);
  const gen = view.getUint32(0);
  const seq = view.getUint32(4);
  const use = !!(state && state.active && gen === state.watchGen);
  return {
    ack: true,
    use: use,
    queue: use && !!(state && state.decoding),
    gen: gen,
    seq: seq,
  };
}

globalThis.planBinaryFrame = planBinaryFrame;
