import { startTaskDaemon } from "./task-daemon.ts";
import type { CuckooNotice } from "./task-protocol.ts";

process.umask(0o077);

const [socketPath, state, cli, home, mode] = process.argv.slice(2);
if (!socketPath || !state || !cli || !home) throw new Error("Expected Lounge daemon socket, state, CLI and Home paths");

const desktop = (globalThis as typeof globalThis & { loungeDesktop?: (message: string) => void }).loungeDesktop;
const daemon = await startTaskDaemon({ socketPath, state, cli, home, source: mode === "source", onStop: stop,
  ...(desktop && { desktop: true, onNotice: (notice: CuckooNotice) => desktop(JSON.stringify({ notice })) }),
});
let stopping = false;
function stop() {
  if (stopping) return;
  stopping = true;
  void daemon.close().then(() => process.exit(0));
}
process.once("SIGTERM", stop);
process.once("SIGINT", stop);
desktop?.(JSON.stringify({ ready: process.pid }));
