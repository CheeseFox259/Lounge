import { execFile } from "node:child_process";
import { promisify } from "node:util";

const exec = promisify(execFile);

export type CliFactsResponse<T> = {
  facts: T;
  diagnostics: string[];
  unknowns?: string[];
};

/** Run a Lounge Python CLI subcommand with `--json` and unwrap `facts`. */
export async function runLoungeJson<T>(
  command: readonly string[],
  subcommand: readonly string[],
  timeout = 15_000,
): Promise<T> {
  const [program, ...prefix] = command;
  if (!program) throw new Error("缺少 CLI 启动路径");
  const { stdout } = await exec(program, [...prefix, ...subcommand, "--json"], {
    timeout,
    maxBuffer: 2 * 1024 * 1024,
    encoding: "utf8",
  }).catch((error: unknown) => {
    const out = typeof error === "object" && error !== null && "stdout" in error ? error.stdout : undefined;
    if (typeof out === "string" && out.trim()) return { stdout: out };
    throw error;
  });
  const parsed = JSON.parse(stdout) as CliFactsResponse<T>;
  if (parsed.diagnostics?.length) throw new Error(parsed.diagnostics.join("\n"));
  return parsed.facts;
}

/** Run `lounge task <action> ... --json` cleanly via the active homeCommand prefix. */
export function runLoungeTaskJson<T>(
  command: readonly string[],
  args: readonly string[],
  timeout = 15_000,
): Promise<T> {
  return runLoungeJson<T>(command, ["task", ...args], timeout);
}
