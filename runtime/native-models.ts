import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { record } from "./codex/transport.ts";
import type { ModelCatalog, ModelChoice } from "./model-protocol.ts";

const exec = promisify(execFile);
const options = { timeout: 8_000, killSignal: "SIGKILL", maxBuffer: 2 * 1024 * 1024, encoding: "utf8" } as const;

async function piModels(): Promise<ModelChoice[]> {
  const { stdout } = await exec("pi", ["--list-models"], options);
  const lines = stdout.replace(/\x1b\[[0-?]*[ -/]*[@-~]/gu, "").split("\n");
  const start = lines.findIndex((line) => /^provider\s+model\s+context\s+max-out\s+thinking\s+images\s*$/iu.test(line));
  if (start < 0) return [];
  return lines.slice(start + 1).flatMap((line) => {
    const row = /^(\S+)\s+(\S+)\s+\S+\s+\S+\s+\S+\s+\S+\s*$/u.exec(line);
    return row ? [{ id: `${row[1]}/${row[2]}`, label: row[2]! }] : [];
  });
}

async function claudeModels(): Promise<ModelChoice[]> {
  return new Promise((resolve, reject) => {
    const child = execFile("claude", ["-p", "--safe-mode", "--verbose", "--no-session-persistence", "--input-format", "stream-json",
      "--output-format", "stream-json", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--disable-slash-commands"],
    options, (error, stdout) => {
      if (error) return reject(error);
      try {
        for (const line of stdout.trim().split("\n")) {
          const event = JSON.parse(line);
          if (event.type !== "control_response" || event.response?.request_id !== "lounge-models") continue;
          const advertised = event.response.response?.models;
          if (!Array.isArray(advertised)) break;
          return resolve(advertised.flatMap((value): ModelChoice[] => {
            const row = record(value);
            return typeof row?.value === "string" ? [{ id: row.value,
              label: typeof row.displayName === "string" ? row.displayName : row.value,
              ...(row.value === "default" && { isDefault: true }) }] : [];
          }));
        }
        reject(new Error("Claude Code did not report models"));
      } catch (error) {
        reject(error);
      }
    });
    child.stdin?.on("error", reject);
    child.stdin?.end(JSON.stringify({ type: "control_request", request_id: "lounge-models", request: { subtype: "initialize" } }) + "\n");
  });
}

async function kimiModels(): Promise<ModelChoice[]> {
  const { stdout } = await exec("kimi", ["provider", "list", "--json"], options);
  const config = record(JSON.parse(stdout));
  const models = Object.entries(record(config?.models) ?? {});
  return models.flatMap(([id, value]) => {
    const row = record(value);
    if (!row || typeof row.model !== "string") return [];
    return [{ id, label: row.model, ...(id === config?.default_model && { isDefault: true }) }];
  });
}

async function antigravityModels(): Promise<ModelChoice[]> {
  const { stdout } = await exec("agy", ["models"], { ...options, timeout: 20_000 });
  return stdout.split("\n").flatMap((line) => {
    const match = /^\s*([a-z0-9][a-z0-9_.:/-]*)(?:\t+| {2,})(\S.*?)\s*$/iu.exec(line);
    return match ? [{ id: match[1]!, label: match[2]! }] : [];
  });
}

const catalogs = { pi: piModels, claude: claudeModels, kimi: kimiModels, antigravity: antigravityModels };
const titles = { pi: "Pi", claude: "Claude Code", kimi: "Kimi Code", antigravity: "Antigravity" };

export async function nativeModelCatalog(harness: keyof typeof catalogs): Promise<ModelCatalog> {
  try {
    const models = await catalogs[harness]();
    return { models, ...(!models.length && { diagnostic: `${titles[harness]} 没有报告可用模型，请在原生 CLI 中检查。` }) };
  } catch {
    return { models: [], diagnostic: `无法读取 ${titles[harness]} 原生模型目录，请检查 CLI 版本、登录或网络后重试。` };
  }
}

export async function readNativeModelCatalog(harness: string): Promise<ModelCatalog> {
  if (harness === "codex") return (await import("./dispatch-codex.ts")).listCodexModels();
  if (harness === "pi" || harness === "claude" || harness === "kimi" || harness === "antigravity") {
    return nativeModelCatalog(harness);
  }
  return { models: [], diagnostic: "未知 CLI" };
}
