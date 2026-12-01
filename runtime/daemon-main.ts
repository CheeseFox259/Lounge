import { startTaskDaemon } from "./task-daemon.ts";

process.umask(0o077);

const [socketPath, state, cli, home, mode] = process.argv.slice(2);
if (!socketPath || !state || !cli || !home) throw new Error("Expected Lounge daemon socket, state, CLI and Home paths");

const daemon = await startTaskDaemon({ socketPath, state, cli, home, source: mode === "source", onStop: stop });
function stop() {
  daemon.close();
  process.exit(0);
}
process.once("SIGTERM", stop);
process.once("SIGINT", stop);
