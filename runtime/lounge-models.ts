import { randomUUID } from "node:crypto";
import { closeSync, constants, fsyncSync, fstatSync, openSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { createModels, InMemoryCredentialStore, type Api, type Model, type ModelsSimpleStreamOptions, type Context } from "@earendil-works/pi-ai";
import { builtinProviders } from "@earendil-works/pi-ai/providers/all";
import { ModelRuntime } from "@earendil-works/pi-coding-agent";
import { modelApis, type LoungeModel, type LoungeModels, type ModelApi, type ModelPreset } from "./model-protocol.ts";
import { TaskError } from "./task-protocol.ts";

type ModelEntry = { id: string; contextWindow?: number; maxTokens?: number };
type ProviderEntry = { id: string; apiKey: string; baseUrl?: string; api?: ModelApi; models: ModelEntry[] };
type Configuration = { version: 1; providers: ProviderEntry[]; defaultModel?: string };

const builtins = new Map(builtinProviders().map((provider) => [provider.id, provider]));
const minimaxPresets = new Map([
  ["minimax", { label: "MiniMax 国际站", endpoint: "https://api.minimax.io/anthropic" }],
  ["minimax-cn", { label: "MiniMax 中国站", endpoint: "https://api.minimax.cn/anthropic" }],
]);
const minimaxModels = ["MiniMax-M3.1-Flash", "MiniMax-M3"];
const apiProviders = [...builtins.values()].filter(({ auth }) => auth.apiKey).sort((a, b) => a.id.localeCompare(b.id));
// Presets require only a key. Some Pi providers additionally need an account,
// deployment URL, or environment configuration.
const presetIds = ["minimax", "minimax-cn", "openai", "anthropic", "google", "deepseek", "openrouter"];
const providerPresets = presetIds.flatMap((id) => {
  const provider = builtins.get(id);
  return provider?.auth.apiKey && provider.getModels().length
    ? [{ id, label: minimaxPresets.get(id)?.label ?? provider.name }]
    : [];
});
const providerName = /^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}$/;

export function modelSelection(value: unknown): string {
  if (typeof value !== "string" || !value.trim() || value !== value.trim()
      || Buffer.byteLength(value) > 512 || /[\u0000-\u001f\u007f-\u009f]/u.test(value)) {
    throw new TaskError(2, "请选择有效的模型 ID");
  }
  return value;
}

function positiveInteger(value: unknown, label: string): number | undefined {
  if (value === undefined) return undefined;
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 1) throw new TaskError(2, `${label}必须是正整数`);
  return value;
}

const reference = (provider: ProviderEntry, model: ModelEntry) => `${provider.id}/${model.id}`;

export class LoungeModelsStore {
  readonly #path: string;

  constructor(state: string) {
    this.#path = join(state, "lounge-models.json");
  }

  #read(): Configuration {
    let descriptor: number | undefined;
    try {
      descriptor = openSync(this.#path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
      const stat = fstatSync(descriptor);
      if (!stat.isFile() || stat.uid !== process.getuid?.() || stat.nlink !== 1 || (stat.mode & 0o077) || stat.size > 1_048_576) {
        throw new Error("Unsafe model settings file");
      }
      const config = JSON.parse(readFileSync(descriptor, "utf8")) as Configuration;
      if (config.version !== 1 || !Array.isArray(config.providers)) throw new Error("Unknown model settings schema");
      return config;
    } catch (error) {
      if (descriptor === undefined && (error as NodeJS.ErrnoException).code === "ENOENT") return { version: 1, providers: [] };
      throw new TaskError(3, "无法安全读取 Lounge 本机模型配置");
    } finally {
      if (descriptor !== undefined) closeSync(descriptor);
    }
  }

  #write(config: Configuration): void {
    const path = `${this.#path}.${randomUUID()}`;
    let descriptor: number | undefined;
    try {
      descriptor = openSync(path, "wx", 0o600);
      writeFileSync(descriptor, JSON.stringify(config));
      fsyncSync(descriptor);
      renameSync(path, this.#path);
    } catch {
      throw new TaskError(3, "无法保存 Lounge 本机模型配置");
    } finally {
      if (descriptor !== undefined) {
        closeSync(descriptor);
        rmSync(path, { force: true });
      }
    }
  }

  list(selection?: string): LoungeModels {
    const config = this.#read();
    const models: LoungeModel[] = config.providers.flatMap((provider) => provider.models.map((entry) => {
      const builtin = builtins.get(provider.id)?.getModels().find(({ id }) => id === entry.id);
      const id = reference(provider, entry);
      return { id, label: builtin?.name ?? entry.id, provider: provider.id, model: entry.id,
        api: provider.api ?? builtin?.api ?? "",
        ...(provider.baseUrl && { baseUrl: provider.baseUrl }),
        ...(id === config.defaultModel && { isDefault: true }) };
    }));
    return { models, selected: selection ?? config.defaultModel, providers: apiProviders.map(({ id }) => id),
      presets: providerPresets };
  }

  preset(id: unknown): ModelPreset {
    const provider = typeof id === "string" && presetIds.includes(id) ? builtins.get(id) : undefined;
    if (!provider?.auth.apiKey) throw new TaskError(2, "此供应商没有内置 API 预设");
    const saved = this.#read().providers.find((entry) => entry.id === provider.id);
    if (saved?.baseUrl) throw new TaskError(3, "此供应商 ID 已用于自定义 API。请先移除同名的自定义配置。");
    const preset = minimaxPresets.get(provider.id);
    const available = provider.getModels();
    const entries = preset ? minimaxModels.flatMap((id) => available.filter((model) => model.id === id)) : available;
    const endpoint = preset?.endpoint ?? (entries.every(({ baseUrl }) => baseUrl === provider.baseUrl) ? provider.baseUrl : undefined);
    return { models: entries.map(({ id, name }) => ({ id, label: name })), keySaved: Boolean(saved),
      ...(endpoint && { endpoint }) };
  }

  selected(selection?: string): string | undefined {
    return selection ?? this.#read().defaultModel;
  }

  save(input: Record<string, unknown>): LoungeModels {
    const { provider, api, apiKey } = input;
    if (typeof provider !== "string" || !providerName.test(provider)) throw new TaskError(2, "请输入有效的供应商 ID");
    const model = modelSelection(input.model);
    if (Buffer.byteLength(`${provider}/${model}`) > 512) throw new TaskError(2, "供应商和模型 ID 过长");
    const config = this.#read();
    const prior = config.providers.find(({ id }) => id === provider);
    const hasCustomInput = input.baseUrl !== undefined || api !== undefined;
    if (hasCustomInput && input.usePreset === true) {
      throw new TaskError(2, "内置预设不能与自定义端点参数混用");
    }
    let baseUrl = prior?.baseUrl;
    let customApi = prior?.api;
    if (hasCustomInput || prior?.baseUrl !== undefined) {
      if (prior && prior.baseUrl === undefined) {
        throw new TaskError(3, "此供应商 ID 已用于内置预设，自定义端点请使用新的供应商名称");
      }
      const nextUrl = input.baseUrl !== undefined ? input.baseUrl : prior?.baseUrl;
      if (typeof nextUrl !== "string" || !nextUrl.trim()) {
        throw new TaskError(2, "请输入自定义端点的 Base URL");
      }
      let parsed: URL;
      try {
        parsed = new URL(nextUrl.trim());
      } catch {
        throw new TaskError(2, "自定义端点 Base URL 格式无效");
      }
      if (!["http:", "https:"].includes(parsed.protocol) || parsed.username || parsed.password) {
        throw new TaskError(2, "自定义端点须为不含用户名密码的 HTTP 或 HTTPS 地址");
      }
      const nextApi = api !== undefined ? api : prior?.api ?? "openai-completions";
      if (typeof nextApi !== "string" || !(modelApis as readonly string[]).includes(nextApi)) {
        throw new TaskError(2, "请选择受支持的 API 协议（openai-completions / anthropic-messages 等）");
      }
      baseUrl = nextUrl.trim();
      customApi = nextApi as ModelApi;
    }
    const previous = prior?.models.find(({ id }) => id === model);
    if (!previous && baseUrl === undefined) {
      if (!presetIds.includes(provider) || (minimaxPresets.has(provider) && !minimaxModels.includes(model))) {
        throw new TaskError(2, "此模型不在供应商预设中");
      }
    }
    let nativeModel: Model<Api> | undefined;
    if (baseUrl === undefined) {
      const builtin = builtins.get(provider);
      nativeModel = builtin?.getModels().find(({ id }) => id === model);
      if (customApi || !builtin?.auth.apiKey || !nativeModel) {
        throw new TaskError(2, "Pi 内置目录中没有该 API 模型");
      }
    }
    if (apiKey !== undefined && (typeof apiKey !== "string" || apiKey.length > 8_192 || !apiKey || /[^!-~]/u.test(apiKey))) {
      throw new TaskError(2, "API Key 须为不含空白的可打印 ASCII 字符");
    }
    const key = typeof apiKey === "string" ? apiKey : prior?.apiKey;
    if (!key) throw new TaskError(2, "请输入此供应商的 API Key");
    const contextWindow = positiveInteger(input.contextWindow, "上下文长度") ?? previous?.contextWindow;
    const maxTokens = positiveInteger(input.maxTokens, "最大输出长度") ?? previous?.maxTokens;
    if ((maxTokens ?? nativeModel?.maxTokens ?? 4_096) > (contextWindow ?? nativeModel?.contextWindow ?? 32_768)) {
      throw new TaskError(2, "最大输出长度不能超过上下文长度");
    }
    const entry = { id: model, contextWindow, maxTokens };
    const models = prior?.models.map((item) => item.id === model ? entry : item) ?? [];
    if (!previous) models.push(entry);
    const updated: ProviderEntry = { id: provider, apiKey: key, baseUrl, api: customApi, models };
    config.providers = prior ? config.providers.map((item) => item.id === provider ? updated : item) : [...config.providers, updated];
    config.defaultModel ??= reference(updated, entry);
    if (Buffer.byteLength(JSON.stringify(config)) > 900_000) throw new TaskError(2, "Lounge 模型配置已达容量上限");
    this.#write(config);
    return this.list();
  }

  remove(id: string): LoungeModels {
    const config = this.#read();
    this.#find(config, id);
    config.providers = config.providers.map((provider) => ({ ...provider,
      models: provider.models.filter((model) => reference(provider, model) !== id) })).filter(({ models }) => models.length > 0);
    if (config.defaultModel === id) {
      const first = config.providers[0];
      config.defaultModel = first && reference(first, first.models[0]!);
    }
    this.#write(config);
    return this.list();
  }

  selectDefault(id: string): LoungeModels {
    const config = this.#read();
    this.#find(config, id);
    config.defaultModel = id;
    this.#write(config);
    return this.list();
  }

  #find(config: Configuration, id: string) {
    for (const provider of config.providers) {
      const model = provider.models.find((entry) => reference(provider, entry) === id);
      if (model) return { provider, model };
    }
    throw new TaskError(3, "此 Lounge 模型尚未配置，请从操作菜单重新选择");
  }

  async resolve(selection?: string) {
    const config = this.#read();
    const id = selection ?? config.defaultModel;
    if (!id) return;
    const { provider, model: entry } = this.#find(config, id);
    if (!provider.api || !provider.baseUrl) {
      const models = createModels();
      const builtin = builtins.get(provider.id);
      if (!builtin) throw new TaskError(3, "该 Lounge 供应商已不在 Pi 模型目录中");
      models.setProvider(builtin);
      const model = models.getModel(provider.id, entry.id);
      if (!model) throw new TaskError(3, "该 Lounge 模型已不在 Pi 模型目录中");
      const preset = minimaxPresets.get(provider.id);
      const configured = { ...model, ...(preset && minimaxModels.includes(model.id) && { baseUrl: preset.endpoint }),
        contextWindow: entry.contextWindow ?? model.contextWindow,
        maxTokens: entry.maxTokens ?? model.maxTokens };
      return { model: configured, streamFn: (value: Model<Api>, context: Context, options?: ModelsSimpleStreamOptions) =>
        models.streamSimple(value, context, { ...options, apiKey: provider.apiKey }) };
    }

    // Use Pi's protocol implementation with a provider private to this reply.
    const runtime = await ModelRuntime.create({ modelsPath: null, credentials: new InMemoryCredentialStore(),
      refreshOnCreate: false });
    const model: Model<Api> = { id: entry.id, name: entry.id, provider: provider.id, api: provider.api,
      baseUrl: provider.baseUrl, reasoning: false, input: ["text"],
      contextWindow: entry.contextWindow ?? 32_768, maxTokens: entry.maxTokens ?? 4_096,
      cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
      ...(provider.api === "openai-completions" && { compat: {
        supportsDeveloperRole: false, supportsStore: false, supportsUsageInStreaming: false,
      } }),
    };
    // A distinct runtime provider avoids inheriting headers or endpoints from an identically named built-in.
    const runtimeProvider = `lounge-custom-${provider.id}`;
    const isolated = { ...model, provider: runtimeProvider };
    runtime.registerProvider(runtimeProvider, { baseUrl: provider.baseUrl, api: provider.api, models: [isolated] });
    return { model: isolated, streamFn: (value: Model<Api>, context: Context, options?: ModelsSimpleStreamOptions) =>
      runtime.streamSimple(value, context, { ...options, apiKey: provider.apiKey }) };
  }
}
