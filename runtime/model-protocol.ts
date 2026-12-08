export const modelApis = ["openai-completions", "openai-responses", "anthropic-messages", "google-generative-ai"] as const;
export type ModelApi = typeof modelApis[number];

export type ModelChoice = { id: string; label: string; isDefault?: boolean };
export type ModelCatalog = { models: ModelChoice[]; diagnostic?: string };
export type LoungeModel = ModelChoice & { provider: string; model: string; api: string; baseUrl?: string };
export type LoungeModels = { models: LoungeModel[]; selected?: string; providers: string[]; presets: ModelChoice[] };
export type ModelPreset = { models: ModelChoice[]; keySaved: boolean; endpoint?: string };
export type ModelSetup = {
  provider: string; model: string; apiKey?: string;
  baseUrl?: string; api?: ModelApi;
  contextWindow?: number; maxTokens?: number; usePreset?: true;
};

export type ModelRequests = {
  "model.list": { params: { id?: string }; result: LoungeModels };
  "model.preset": { params: { provider: string }; result: ModelPreset };
  "model.save": { params: ModelSetup; result: LoungeModels };
  "model.remove": { params: { model: string }; result: LoungeModels };
  "model.select": { params: { id?: string; model: string }; result: LoungeModels };
  "model.catalog": { params: { harness: string; managed?: boolean }; result: ModelCatalog };
};
