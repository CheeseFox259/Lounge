import { Input, matchesKey, truncateToWidth } from "@earendil-works/pi-tui";
import type { LoungeModel, LoungeModels, ModelCatalog, ModelChoice, ModelPreset, ModelSetup } from "./model-protocol.ts";
import { call } from "./task-rpc.ts";
import {
  renderCard, renderFormFields, renderNoticeBanner, renderSectionHeading, renderSelectableList,
} from "./ui-components.ts";
import { ui } from "./ui-theme.ts";

export const modelHarnesses = { pi: "Pi", codex: "Codex", claude: "Claude Code", kimi: "Kimi Code", antigravity: "Antigravity" };
type Harness = keyof typeof modelHarnesses;

const HARNESS_LIST: readonly { id: Harness; label: string }[] = (Object.entries(modelHarnesses) as [Harness, string][])
  .map(([id, label]) => ({ id, label }));

export class ModelPicker<T extends ModelChoice = ModelChoice> {
  readonly #options: readonly T[];
  #query = "";
  #index: number;
  #search?: Input;

  constructor(options: readonly T[], selection?: string) {
    this.#options = options;
    this.#index = Math.max(0, options.findIndex(({ id }) => id === selection));
  }

  get #matches(): readonly T[] {
    return this.#query ? this.#options.filter(({ id, label }) => `${id} ${label}`.toLowerCase().includes(this.#query)) : this.#options;
  }

  get selected(): T | undefined { return this.#matches[this.#index]; }
  get searching(): boolean { return this.#search !== undefined; }
  get query(): string { return this.#query; }
  get totalCount(): number { return this.#matches.length; }
  get index(): number { return this.#index; }

  input(data: string): "select" | "close" | undefined {
    if (this.#search) {
      if (matchesKey(data, "enter") || matchesKey(data, "escape")) this.#search = undefined;
      else {
        this.#search.handleInput(data);
        this.#query = this.#search.getValue().trim().toLowerCase();
        this.#index = 0;
      }
    } else if (data === "/") {
      this.#search = new Input({ prompt: "筛选模型 › " });
      this.#search.focused = true;
      this.#search.setValue(this.#query);
    } else if (matchesKey(data, "up") || matchesKey(data, "down")) {
      const offset = matchesKey(data, "up") ? -1 : 1;
      this.#index = Math.max(0, Math.min(this.#matches.length - 1, this.#index + offset));
    } else if (matchesKey(data, "enter") && this.selected) return "select";
    else if (matchesKey(data, "escape")) return "close";
    return undefined;
  }

  renderLines(
    width: number,
    format: (choice: T) => { title: string; subtitle?: string; badge?: string } = ({ id, label, isDefault }) => ({
      title: id || "使用 CLI 原生默认模型",
      subtitle: label && label !== id ? label : undefined,
      badge: isDefault ? "默认" : undefined,
    }),
    empty = "没有匹配的模型",
  ): string[] {
    const matches = this.#matches;
    if (!matches.length) return [`  ${ui.muted(empty)}`];
    const maxRows = Math.max(4, Math.min(9, (process.stdout.rows || 28) - 14));
    return renderSelectableList(
      matches.map((choice) => {
        const { title, subtitle, badge } = format(choice);
        return {
          title,
          subtitle,
          badge,
          badgeTone: badge ? "ok" : "muted",
          active: choice.isDefault,
        };
      }),
      this.#index,
      width,
      maxRows,
    );
  }

  body(label: (choice: T) => string = ({ id, label }) => `${id || "使用 CLI 原生默认模型"}${label !== id && id ? ` · ${label}` : ""}`,
    empty = "没有匹配的模型"): string {
    const matches = this.#matches;
    if (!matches.length) return empty;
    const rows = Math.max(2, Math.min(9, (process.stdout.rows || 24) - 10));
    const first = Math.max(0, Math.min(matches.length - rows, this.#index - Math.floor(rows / 2)));
    return [`${this.#index + 1}/${matches.length}${this.#query ? ` · 筛选 ${this.#query}` : ""}`,
      ...matches.slice(first, first + rows).map((choice, index) =>
        `${first + index === this.#index ? "›" : " "} ${label(choice)}${choice.isDefault ? " · 默认" : ""}`),
    ].join("\n");
  }

  editor(width: number): string[] { return this.#search?.render(width) ?? []; }
}

type SetupStep = "presets" | "presetModels" | "customProvider" | "customApi" | "customBaseUrl" | "customModel" | "apiKey";
const CUSTOM_PROVIDER_CHOICE = "__custom__";
const customApis: readonly ModelChoice[] = [
  { id: "openai-completions", label: "OpenAI 兼容 (/v1/chat/completions)" },
  { id: "anthropic-messages", label: "Anthropic 兼容 (/v1/messages)" },
];

type ModelEntryKind =
  | { kind: "model"; model: LoungeModel }
  | { kind: "add" }
  | { kind: "catalog" };

export class ModelPanel {
  readonly #socket: string;
  readonly #task?: string;
  readonly #render: () => void;
  #view: LoungeModels = { models: [], providers: [], presets: [] };
  #loaded = false;
  #cursor = 0;
  #actionModel?: LoungeModel;
  #actionIndex = 0;
  #choosingHarness = false;
  #harnessCursor = 0;
  #native?: Harness;
  #nativeCatalog?: ModelCatalog;
  #picker: ModelPicker<ModelChoice> = new ModelPicker([]);
  #form?: Partial<ModelSetup>;
  #preset?: ModelPreset;
  #setupPicker?: ModelPicker;
  #editingKey = false;
  #step?: SetupStep;
  #input = this.#newInput();
  #searchQuery = "";
  #searchInput?: Input;
  #busy = false;
  #notice = "";
  #removing?: string;

  constructor(socket: string, task: string | undefined, render: () => void) {
    this.#socket = socket;
    this.#task = task;
    this.#render = render;
  }

  get inSubflow(): boolean {
    return Boolean(
      this.#step || this.#removing || this.#actionModel || this.#choosingHarness || this.#native || this.#searchInput,
    );
  }

  #newInput() {
    const input = new Input({ prompt: "› " });
    input.focused = true;
    input.onSubmit = (value) => this.#next(value);
    return input;
  }

  get selection() { return this.#view.selected; }

  async refresh() {
    this.#show(await call(this.#socket, "model.list", { id: this.#task }));
  }

  #show(view: LoungeModels) {
    this.#loaded = true;
    this.#view = view;
    const entries = this.#entries();
    const selectedIdx = view.selected ? entries.findIndex((e) => e.kind === "model" && e.model.id === view.selected) : 0;
    this.#cursor = Math.max(0, selectedIdx >= 0 ? selectedIdx : 0);
    this.#render();
  }

  #entries(): ModelEntryKind[] {
    const query = this.#searchQuery.trim().toLowerCase();
    const models = query
      ? this.#view.models.filter((m) => `${m.id} ${m.label} ${m.provider}`.toLowerCase().includes(query))
      : this.#view.models;
    return [
      ...models.map((model): ModelEntryKind => ({ kind: "model", model })),
      { kind: "add" },
      { kind: "catalog" },
    ];
  }

  #modelActions(model: LoungeModel): { id: "use" | "default" | "key" | "remove" | "back"; title: string; badge?: string }[] {
    const list: { id: "use" | "default" | "key" | "remove" | "back"; title: string; badge?: string }[] = [];
    if (this.#task) {
      list.push({ id: "use", title: "应用到对话", badge: this.#view.selected === model.id ? "当前" : undefined });
    }
    list.push({ id: "default", title: "设为默认", badge: model.isDefault ? "默认" : undefined });
    list.push({ id: "key", title: "更新密钥" });
    list.push({ id: "remove", title: "移除模型" });
    list.push({ id: "back", title: "返回列表" });
    return list;
  }

  #operate(action: () => Promise<void>) {
    if (this.#busy) return;
    this.#busy = true;
    this.#notice = "";
    this.#render();
    void action().catch((error: unknown) => {
      this.#notice = error instanceof Error ? error.message : "模型操作失败";
    }).finally(() => {
      this.#busy = false;
      this.#render();
    });
  }

  #setStep(step?: SetupStep, picker?: ModelPicker, value?: string) {
    this.#step = step;
    this.#setupPicker = picker;
    this.#input = this.#newInput();
    if (value) this.#input.setValue(value);
  }

  #chooseProvider(selection = this.#form?.provider) {
    const options: ModelChoice[] = [
      ...this.#view.presets,
      { id: CUSTOM_PROVIDER_CHOICE, label: "+ 自定义端点" },
    ];
    this.#setStep("presets", new ModelPicker(options, selection));
  }

  #choosePresetModel() {
    if (this.#preset) this.#setStep("presetModels", new ModelPicker(this.#preset.models, this.#form?.model));
  }

  #closeSetup() {
    this.#form = undefined;
    this.#preset = undefined;
    this.#editingKey = false;
    this.#setStep();
  }

  #back() {
    this.#notice = "";
    switch (this.#step) {
      case "presetModels": this.#chooseProvider(); break;
      case "customApi": this.#setStep("customProvider", undefined, this.#form?.provider); break;
      case "customBaseUrl": this.#setStep("customApi", new ModelPicker(customApis, this.#form?.api)); break;
      case "customModel": this.#setStep("customBaseUrl", undefined, this.#form?.baseUrl); break;
      case "apiKey":
        if (this.#editingKey) this.#closeSetup();
        else if (this.#form?.baseUrl) this.#setStep("customModel", undefined, this.#form?.model);
        else this.#choosePresetModel();
        break;
      default: this.#closeSetup();
    }
  }

  #choose(choice: ModelChoice) {
    const form = this.#form;
    if (!form) return;
    this.#notice = "";
    switch (this.#step) {
      case "presets":
        if (choice.id === CUSTOM_PROVIDER_CHOICE) {
          this.#preset = undefined;
          this.#form = {};
          this.#setStep("customProvider");
          break;
        }
        this.#operate(async () => {
          this.#preset = await call(this.#socket, "model.preset", { provider: choice.id });
          this.#form = { provider: choice.id, usePreset: true };
          this.#choosePresetModel();
        });
        break;
      case "presetModels":
        form.model = choice.id;
        this.#setStep("apiKey");
        break;
      case "customApi":
        form.api = choice.id as ModelSetup["api"];
        this.#setStep("customBaseUrl", undefined, form.baseUrl);
        break;
    }
  }

  #next(raw: string) {
    const value = raw.trim();
    const form = this.#form;
    if (!form || this.#busy) return;
    this.#notice = "";
    switch (this.#step) {
      case "customProvider":
        if (!/^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}$/.test(value)) {
          this.#notice = "请输入字母/数字开头的供应商标识（如 custom-openai）";
          return;
        }
        form.provider = value;
        const existingCustom = this.#view.models.find(({ provider, baseUrl }) => provider === value && baseUrl);
        if (existingCustom) {
          form.baseUrl = existingCustom.baseUrl;
          form.api = existingCustom.api as ModelSetup["api"];
        }
        this.#setStep("customApi", new ModelPicker(customApis, form.api));
        break;
      case "customBaseUrl":
        try {
          const parsed = new URL(value);
          if (!["http:", "https:"].includes(parsed.protocol) || parsed.username || parsed.password) throw new Error();
        } catch {
          this.#notice = "请输入合法的 HTTP/HTTPS Base URL（不含用户名密码）";
          return;
        }
        form.baseUrl = value;
        this.#setStep("customModel", undefined, form.model);
        break;
      case "customModel":
        if (!value || /[\u0000-\u001f\u007f-\u009f]/u.test(value)) {
          this.#notice = "请输入有效的模型 ID";
          return;
        }
        form.model = value;
        this.#setStep("apiKey");
        break;
      case "apiKey": {
        if (!form.provider || !form.model) return;
        if (!value && this.#editingKey) { this.#notice = "请输入新的 API Key，或按 Esc 返回"; return; }
        const params = { ...form, provider: form.provider, model: form.model, ...(value && { apiKey: value }) };
        if (!value && !this.#hasKey) { this.#notice = "请输入此供应商的 API Key"; return; }
        const editingKey = this.#editingKey;
        this.#setStep("apiKey");
        this.#operate(async () => {
          const view = await call(this.#socket, "model.save", params);
          this.#closeSetup();
          if (!editingKey && this.#task) {
            this.#show({ ...view, selected: this.#view.selected ?? view.selected });
            this.#show(await call(this.#socket, "model.select", { id: this.#task, model: `${params.provider}/${params.model}` }));
            this.#notice = "已保存并启用新模型";
          } else {
            this.#show({ ...view, selected: this.#task ? this.#view.selected ?? view.selected : view.selected });
            this.#notice = editingKey ? "API Key 已更新" : "Lounge 模型已保存";
          }
        });
        break;
      }
    }
  }

  get #hasKey(): boolean {
    return this.#form?.usePreset ? this.#preset?.keySaved === true
      : this.#view.models.some(({ provider }) => provider === this.#form?.provider);
  }

  handleInput(data: string): boolean {
    if (this.#busy) return true;
    if (!this.#loaded) return matchesKey(data, "escape") ? false : true;
    if (this.#step) {
      if (this.#setupPicker) {
        const action = this.#setupPicker.input(data);
        if (action === "close") this.#back();
        else if (action === "select" && this.#setupPicker.selected) this.#choose(this.#setupPicker.selected);
      } else if (matchesKey(data, "escape")) this.#back();
      else this.#input.handleInput(data);
      return true;
    }
    if (this.#removing) {
      const model = this.#removing;
      this.#removing = undefined;
      if (matchesKey(data, "enter")) {
        this.#operate(async () => {
          await call(this.#socket, "model.remove", { model });
          await this.refresh();
          this.#notice = `已移除模型 ${model}`;
        });
      }
      return true;
    }
    if (this.#actionModel) {
      const actions = this.#modelActions(this.#actionModel);
      if (matchesKey(data, "escape")) {
        this.#actionModel = undefined;
        return true;
      }
      if (matchesKey(data, "up")) this.#actionIndex = Math.max(0, this.#actionIndex - 1);
      else if (matchesKey(data, "down")) this.#actionIndex = Math.min(actions.length - 1, this.#actionIndex + 1);
      else if (matchesKey(data, "enter")) {
        const picked = actions[this.#actionIndex];
        const target = this.#actionModel;
        this.#actionModel = undefined;
        if (!picked || picked.id === "back") return true;
        if (picked.id === "use" || picked.id === "default") {
          this.#operate(async () => {
            await call(this.#socket, "model.select", { id: picked.id === "default" ? undefined : this.#task, model: target.id });
            await this.refresh();
            this.#notice = picked.id === "default" ? `已将 ${target.id} 设为 Home 默认模型` : `当前对话已切换为 ${target.id}`;
          });
        } else if (picked.id === "key") {
          this.#form = { provider: target.provider, model: target.model };
          this.#editingKey = true;
          this.#notice = "";
          this.#setStep("apiKey");
        } else if (picked.id === "remove") {
          this.#removing = target.id;
        }
      }
      return true;
    }
    if (this.#native) {
      const action = this.#picker.input(data);
      if (action === "close") {
        this.#native = undefined;
        this.#nativeCatalog = undefined;
        this.#notice = "";
      }
      return true;
    }
    if (this.#choosingHarness) {
      if (matchesKey(data, "escape")) {
        this.#choosingHarness = false;
        return true;
      }
      if (matchesKey(data, "up")) this.#harnessCursor = Math.max(0, this.#harnessCursor - 1);
      else if (matchesKey(data, "down")) this.#harnessCursor = Math.min(HARNESS_LIST.length - 1, this.#harnessCursor + 1);
      else if (matchesKey(data, "enter")) {
        const harness = HARNESS_LIST[this.#harnessCursor]!.id;
        this.#native = harness;
        this.#nativeCatalog = undefined;
        this.#picker = new ModelPicker([]);
        this.#operate(async () => {
          const catalog = await call(this.#socket, "model.catalog", { harness });
          this.#nativeCatalog = catalog;
          this.#picker = new ModelPicker(catalog.models);
        });
      }
      return true;
    }
    if (this.#searchInput) {
      if (matchesKey(data, "enter")) {
        this.#searchInput = undefined;
      } else if (matchesKey(data, "escape")) {
        this.#searchInput = undefined;
        this.#searchQuery = "";
        this.#cursor = 0;
      } else {
        this.#searchInput.handleInput(data);
        this.#searchQuery = this.#searchInput.getValue();
        this.#cursor = 0;
      }
      return true;
    }
    const entries = this.#entries();
    if (matchesKey(data, "escape")) return false;
    if (data === "/") {
      this.#searchInput = new Input({ prompt: "筛选模型 › " });
      this.#searchInput.focused = true;
      this.#searchInput.setValue(this.#searchQuery);
      return true;
    }
    if (matchesKey(data, "up")) this.#cursor = Math.max(0, this.#cursor - 1);
    else if (matchesKey(data, "down")) this.#cursor = Math.min(entries.length - 1, this.#cursor + 1);
    else if (matchesKey(data, "enter")) {
      const current = entries[this.#cursor];
      if (!current) return true;
      if (current.kind === "add") {
        this.#form = {};
        this.#notice = "";
        this.#chooseProvider();
      } else if (current.kind === "catalog") {
        this.#choosingHarness = true;
        this.#harnessCursor = 0;
      } else {
        this.#actionModel = current.model;
        this.#actionIndex = 0;
      }
    }
    return true;
  }

  renderLines(width: number, embedded = false): string[] {
    const lines: string[] = [];
    if (!embedded) {
      lines.push(...renderSectionHeading("模型", this.#task ? "当前对话" : "全局默认", width), "");
    }
    if (this.#notice) lines.push(...renderNoticeBanner(this.#notice, "info", width), "");

    if (this.#removing) {
      lines.push(...renderCard({
        title: "确认移除模型",
        badgeText: "不可撤销",
        badgeTone: "warn",
        tone: "accent",
        width,
        lines: [`确定从当前 Home 移除模型「${this.#removing}」吗？`, "仍在使用该模型的已有对话需重新指定模型。"],
      }));
      return lines;
    }

    const supplier = (this.#form?.usePreset || this.#editingKey
      ? this.#view.presets?.find(({ id }) => id === this.#form?.provider)?.label : undefined) ?? this.#form?.provider;

    if (this.#step === "presets") {
      lines.push(...renderCard({
        title: "选择模型供应商",
        width,
        lines: this.#setupPicker?.renderLines(Math.max(16, width - 6), ({ label }) => ({ title: label }), "无匹配供应商") ?? [],
      }));
      return lines;
    }
    if (this.#step === "presetModels") {
      lines.push(...renderCard({
        title: `${supplier} · 模型`,
        width,
        lines: this.#setupPicker?.renderLines(Math.max(16, width - 6)) ?? [],
      }));
      return lines;
    }
    if (this.#step === "customProvider" || this.#step === "customApi" || this.#step === "customBaseUrl" || this.#step === "customModel") {
      const stepNum = this.#step === "customProvider" ? 1 : this.#step === "customApi" ? 2 : this.#step === "customBaseUrl" ? 3 : 4;
      const fields = [
        { label: "供应商标识", value: this.#form?.provider ?? "", placeholder: "例如 custom-openai 或 relay" },
        { label: "接口协议", value: this.#form?.api ?? "", placeholder: "OpenAI / Anthropic 兼容" },
        { label: "Base URL", value: this.#form?.baseUrl ?? "", placeholder: "https://api.example.com/v1" },
        { label: "模型 ID", value: this.#form?.model ?? "", placeholder: "例如 deepseek-chat / claude-sonnet" },
      ];
      lines.push(...renderCard({
        title: `自定义兼容端点 · 步骤 ${stepNum}/4`,
        width,
        lines: [
          ...renderFormFields(fields, stepNum - 1, Math.max(16, width - 6)),
          ...(this.#step === "customApi" && this.#setupPicker
            ? ["", ...this.#setupPicker.renderLines(Math.max(16, width - 6), ({ label }) => ({ title: label }))] : []),
        ],
      }));
      return lines;
    }
    if (this.#step === "apiKey") {
      lines.push(...renderCard({
        title: this.#editingKey ? `${supplier} · 更新 API Key` : `${supplier} · 配置密钥`,
        width,
        lines: [
          ...(this.#preset?.endpoint ? [ui.muted(`端点  ${this.#preset.endpoint}`)] : this.#form?.baseUrl ? [ui.muted(`端点  ${this.#form.baseUrl}`)] : []),
          "",
          this.#editingKey ? "请在下方输入新的 API Key。" : this.#hasKey
            ? "输入新 API Key，或直接按 Enter 复用此供应商已保存的密钥。" : "请在下方粘贴或输入此供应商的 API Key。",
          ...(this.#hasKey ? [ui.dim("更新密钥将同步作用于同供应商的所有 Lounge 模型。")] : []),
        ],
      }));
      return lines;
    }

    if (this.#native) {
      lines.push(...renderCard({
        title: `${modelHarnesses[this.#native]} 原生模型目录`,
        badgeText: `${this.#nativeCatalog?.models.length ?? 0} 项`,
        width,
        lines: [
          ...(this.#nativeCatalog?.diagnostic ? [ui.warn(this.#nativeCatalog.diagnostic), ""] : []),
          ...(this.#nativeCatalog?.models.length
            ? this.#picker.renderLines(Math.max(16, width - 6))
            : [ui.muted(this.#busy ? "正在探测原生目录…" : "未检测到可用模型")]),
        ],
      }));
      return lines;
    }

    if (this.#choosingHarness) {
      lines.push(...renderCard({
        title: "CLI 目录",
        width,
        lines: renderSelectableList(
          HARNESS_LIST.map((item) => ({ title: item.label, badge: "只读", badgeTone: "muted" as const })),
          this.#harnessCursor,
          Math.max(16, width - 6),
        ),
      }));
      return lines;
    }

    if (this.#actionModel) {
      const m = this.#actionModel;
      lines.push(...renderCard({
        title: `操作模型 · ${m.id}`,
        badgeText: m.isDefault ? "Home 默认" : undefined,
        badgeTone: "ok",
        tone: "accent",
        width,
        lines: renderSelectableList(
          this.#modelActions(m).map((a) => ({ title: a.title, badge: a.badge, badgeTone: "ok" })),
          this.#actionIndex,
          Math.max(16, width - 6),
        ),
      }));
      return lines;
    }

    if (!this.#loaded) {
      lines.push(...renderCard({
        title: this.#task ? "当前对话模型" : "Home 默认模型",
        badgeText: "加载中",
        badgeTone: "info",
        width,
        lines: [`  ${ui.muted("正在读取模型与供应商列表…")}`],
      }));
      return lines;
    }

    const activeLabel = this.#view.selected ?? "尚未配置";
    lines.push(...renderCard({
      title: this.#task ? "当前对话模型" : "Home 默认模型",
      badgeText: this.#view.selected ? "已配置" : "待设置",
      badgeTone: this.#view.selected ? "ok" : "warn",
      width,
      lines: [
        `  ${ui.title(activeLabel)}`,
        ...(this.#searchQuery ? [`  ${ui.muted(`筛选词：${this.#searchQuery}`)}`] : []),
      ],
    }), "");

    const entries = this.#entries();
    const listItems = entries.map((entry) => {
      if (entry.kind === "add") return { title: "添加模型", value: "连接供应商或端点", badge: "新建", badgeTone: "accent" as const };
      if (entry.kind === "catalog") return { title: "CLI 目录", value: "只读浏览原生模型", badge: "只读", badgeTone: "muted" as const };
      const item = entry.model;
      const custom = item.baseUrl ? ` · ${item.api} @ ${item.baseUrl}` : "";
      const active = item.id === this.#view.selected;
      return {
        title: item.label && item.label !== item.id ? `${item.id} · ${item.label}` : item.id,
        subtitle: custom ? custom.slice(3) : undefined,
        badge: item.isDefault ? "Home 默认" : active ? "当前启用" : undefined,
        badgeTone: "ok" as const,
        active,
      };
    });

    lines.push(...renderSelectableList(listItems, this.#cursor, width, 10));
    return lines;
  }

  body(width = 88): string {
    return this.renderLines(width, false).join("\n");
  }

  help(): string {
    if (!this.#loaded || this.#busy) return "正在读取或保存模型配置…";
    if (this.#removing) return "Enter 确认移除 · Esc 取消";
    if (this.#setupPicker?.searching || this.#picker.searching || this.#searchInput) return "输入关键词 · Enter 完成筛选 · Esc 清除";
    if (this.#setupPicker) return "↑↓ 选择 · Enter 继续 · / 筛选 · Esc 返回";
    if (this.#step === "apiKey") return `Enter ${this.#task && !this.#editingKey ? "保存并启用" : "保存"} · Esc 返回`;
    if (this.#step) return "Enter 下一步 · Esc 返回";
    if (this.#actionModel || this.#choosingHarness) return "↑↓ 选择 · Enter 确认 · Esc 返回";
    if (this.#native) return "↑↓ 浏览 · / 筛选 · Esc 返回";
    return "↑↓ 选择模型或操作 · / 筛选 · Enter 操作菜单 · Esc 返回";
  }

  editor(width: number): string[] {
    if (this.#step === "apiKey") return [truncateToWidth(`密钥 › ${"•".repeat(Math.min(this.#input.getValue().length, Math.max(0, width - 8)))}`, width)];
    if (this.#setupPicker) return this.#setupPicker.editor(width);
    if (this.#native) return this.#picker.editor(width);
    if (this.#searchInput) return this.#searchInput.render(width);
    return this.#step ? this.#input.render(width) : [];
  }

  invalidate() {
    this.#input.invalidate();
    this.#searchInput?.invalidate();
  }
}
