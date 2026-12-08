import { createHash } from "node:crypto";
import { existsSync } from "node:fs";
import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { type Api, type CredentialStore, type Model, type ModelsStoreEntry } from "@earendil-works/pi-ai";
import { getAgentDir, ModelRuntime, readStoredCredential } from "@earendil-works/pi-coding-agent";
import type { Dispatch } from "./dispatch-protocol.ts";
import type { ModelCatalog } from "./model-protocol.ts";
import { configuredModel } from "./task-model.ts";
import { TaskError } from "./task-protocol.ts";

const modelRef = (model: Model<Api>) => `${model.provider}/${model.id}`;

export function piModelRevision(model: Model<Api>): string {
  const headers = Object.entries(model.headers ?? {}).sort(([a], [b]) => a.localeCompare(b));
  return createHash("sha256").update(JSON.stringify([model.provider, model.id, model.api, model.baseUrl, headers])).digest("hex");
}

async function readNative<T>(path: string): Promise<T | undefined> {
  try {
    return JSON.parse((await readFile(path, "utf8")).replace(/^\uFEFF/u, "")) as T;
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return;
    throw new TaskError(3, "无法读取 Pi 原生模型设置，请在 Pi 中检查配置");
  }
}

async function nativePiRuntime(readOnly: boolean) {
  const root = getAgentDir();
  const authPath = join(root, "auth.json");
  const modelsPath = join(root, "models.json");
  const readOnlyCredentials: CredentialStore = {
    async read(id) { return readStoredCredential(id, authPath); },
    async list() { return []; },
    async modify() { throw new Error("Pi catalog cannot write credentials"); },
    async delete() { throw new Error("Pi catalog cannot write credentials"); },
  };
  // Reuse native offline catalogs without creating or replacing Pi configuration files.
  const cache = await readNative<Record<string, ModelsStoreEntry>>(join(root, "models-store.json"));
  const modelRuntime = await ModelRuntime.create({
    authPath, modelsPath, allowModelNetwork: false, signal: AbortSignal.timeout(6_000),
    ...(readOnly || !existsSync(authPath) ? { credentials: readOnlyCredentials } : {}),
    modelsStore: {
      async read(id) { return cache && Object.hasOwn(cache, id) ? cache[id] : undefined; },
      async write() {},
      async delete() {},
    },
  });
  if (modelRuntime.getError() && !modelRuntime.getAvailableSnapshot().length) {
    throw new TaskError(3, "Pi 未能载入模型目录，请在 Pi 中检查认证和模型配置");
  }
  const settings = await readNative<{ defaultProvider?: string; defaultModel?: string }>(join(root, "settings.json"));
  const available = modelRuntime.getAvailableSnapshot();
  const preferred = available.find(({ provider, id }) => provider === settings?.defaultProvider && id === settings?.defaultModel);
  return { modelRuntime, available, preferred };
}

export async function listPiModels(): Promise<ModelCatalog> {
  const { available, preferred } = await nativePiRuntime(true);
  return {
    models: available.map((model) => ({ id: modelRef(model), label: model.name, ...(model === preferred && { isDefault: true }) })),
    ...(!available.length && { diagnostic: "Pi 没有报告可用模型。请先在 Pi 中配置供应商或登录。" }),
  };
}

export async function resolvePiModel(selection: string | undefined, readOnly: boolean) {
  const { modelRuntime, available, preferred } = await nativePiRuntime(readOnly);
  const model = selection === undefined ? preferred ?? available[0] : available.find((item) => modelRef(item) === selection);
  if (!model) throw new TaskError(3, "Pi 原生目录中没有所选可用模型，请在 Pi 中检查配置");
  return { modelRuntime, model };
}

export async function resolvePiRunModel(dispatch: Dispatch, directory: string, readOnly: boolean) {
  if (!dispatch.model && dispatch.pi?.provider === "lounge-endpoint") {
    // An existing run may still be bound to the old environment-based endpoint.
    const { model, provider } = configuredModel();
    const modelRuntime = await ModelRuntime.create({ authPath: join(directory, "auth.json"), modelsPath: null, refreshOnCreate: false });
    if (provider) modelRuntime.registerNativeProvider(provider);
    return { model, modelRuntime };
  }
  const original = dispatch.pi && `${dispatch.pi.provider}/${dispatch.pi.model}`;
  const { model, modelRuntime } = await resolvePiModel(dispatch.model ?? original, readOnly);
  if (dispatch.modelRevision && piModelRevision(model) !== dispatch.modelRevision) {
    throw new TaskError(4, "所选 Pi 模型的 API 或地址已变更，请重新审批派遣");
  }
  return { model, modelRuntime };
}
