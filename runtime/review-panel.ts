import { Input, matchesKey } from "@earendil-works/pi-tui";
import { runLoungeJson, runLoungeTaskJson } from "./lounge-cli.ts";
import {
  renderCard, renderFormFields, renderHairline, renderKeyValueRows,
  renderNoticeBanner, renderSectionHeading, renderSelectableList,
} from "./ui-components.ts";
import { ui } from "./ui-theme.ts";

const REVIEW_HARNESSES = ["codex", "pi", "claude", "kimi"] as const;
type ReviewHarness = (typeof REVIEW_HARNESSES)[number];

type ReviewResultPayload = {
  review: {
    harness: string;
    project: string;
    task: string;
    base: string;
    model: string;
    verdict?: string;
    summary?: string;
    findings?: Array<{ severity?: string; file?: string; line?: number; message?: string; rationale?: string }>;
    runtimeEnforcement?: { filesystemWrites: string; projectReads: string; nativeControls: string };
    effectiveEnvironment?: { declaredSkills?: string[]; loadedSkills?: string[]; blockedCount?: number };
  };
};

export type ReviewPanelOptions = {
  command: readonly string[];
  projects: readonly string[];
  initialProject?: string;
  initialGoal?: string;
  onChanged: () => void;
  onDraftToChat: (text: string) => void;
};

/** Standalone Read-Only Independent Review Panel (`/review`, `lounge door review`). */
export class ReviewPanel {
  readonly #command: readonly string[];
  readonly #projects: readonly string[];
  readonly #onChanged: () => void;
  readonly #onDraftToChat: (text: string) => void;
  readonly #goalInput = new Input({ prompt: "审查目标 › " });
  readonly #filesInput = new Input({ prompt: "指定文件(可选,逗号分隔) › " });

  #projectIndex = 0;
  #harnessIndex = 0;
  #editing: "goal" | "files" = "goal";
  #availableHarnesses: readonly ReviewHarness[] = REVIEW_HARNESSES;
  #result?: ReviewResultPayload["review"];
  #resultAction = 0;
  #busy = false;
  #error = "";

  constructor(options: ReviewPanelOptions) {
    this.#command = options.command;
    this.#projects = options.projects;
    this.#onChanged = options.onChanged;
    this.#onDraftToChat = options.onDraftToChat;
    if (options.initialProject) {
      const idx = options.projects.indexOf(options.initialProject);
      if (idx >= 0) this.#projectIndex = idx;
    }
    this.#goalInput.focused = true;
    this.#goalInput.setValue(options.initialGoal || "检查近期改动与潜在缺陷，仅输出有据可依的问题。");
    void this.#probeHarnesses();
  }

  async #probeHarnesses(): Promise<void> {
    try {
      const { launchers = [] } = await runLoungeTaskJson<{ launchers?: string[] }>(
        this.#command, ["terminal-list", "--launchers"],
      );
      const valid = launchers.filter((h): h is ReviewHarness => (REVIEW_HARNESSES as readonly string[]).includes(h));
      if (valid.length) this.#availableHarnesses = valid;
    } catch {
      // keep default list
    }
    this.#onChanged();
  }

  async #runReview(): Promise<void> {
    const project = this.#projects[this.#projectIndex];
    const harness = this.#availableHarnesses[this.#harnessIndex] ?? "codex";
    const goal = this.#goalInput.getValue().trim();
    if (!project) {
      this.#error = "请先登记一个 Git 项目再发起只读审查";
      return;
    }
    if (!goal) {
      this.#error = "请输入审查目标";
      return;
    }
    const taskId = `review-${Date.now().toString(36)}`;
    const files = this.#filesInput.getValue().split(",").map((s) => s.trim()).filter(Boolean);
    const args = [
      "door", "review", harness,
      "--project", project, "--task", taskId,
      "--goal", goal, "--authorized",
      ...files.flatMap((file) => ["--file", file]),
    ];
    this.#busy = true;
    this.#error = "";
    this.#onChanged();
    try {
      const { review } = await runLoungeJson<ReviewResultPayload>(this.#command, args, 120_000);
      this.#result = review;
      this.#resultAction = 0;
    } catch (error) {
      this.#error = error instanceof Error ? error.message : "只读审查失败";
    } finally {
      this.#busy = false;
      this.#onChanged();
    }
  }

  #sendDraft(): void {
    if (!this.#result) return;
    const lines = [
      `独立只读审查结果（${this.#result.project} · ${this.#result.harness}/${this.#result.model}）：`,
      this.#result.summary ?? "",
      ...(this.#result.findings ?? []).map((f) => `- [${f.severity ?? "info"}] ${f.file ?? ""}:${f.line ?? ""} ${f.message ?? ""}`),
    ].filter(Boolean).join("\n");
    this.#onDraftToChat(lines);
  }

  handleInput(data: string): boolean {
    if (this.#busy) return true;
    if (matchesKey(data, "escape")) {
      if (this.#result) {
        this.#result = undefined;
        this.#onChanged();
        return true;
      }
      return false;
    }
    if (this.#result) {
      if (matchesKey(data, "up") || matchesKey(data, "down")) {
        this.#resultAction = this.#resultAction === 0 ? 1 : 0;
      } else if (matchesKey(data, "enter")) {
        if (this.#resultAction === 0) {
          this.#sendDraft();
          return false;
        }
        this.#result = undefined;
      }
      this.#onChanged();
      return true;
    }
    if (matchesKey(data, "left") || matchesKey(data, "right")) {
      this.#harnessIndex = (this.#harnessIndex + (matchesKey(data, "right") ? 1 : -1) + this.#availableHarnesses.length) % this.#availableHarnesses.length;
    } else if (matchesKey(data, "up") || matchesKey(data, "down")) {
      if (this.#projects.length > 1) {
        this.#projectIndex = (this.#projectIndex + (matchesKey(data, "down") ? 1 : -1) + this.#projects.length) % this.#projects.length;
      }
    } else if (matchesKey(data, "tab")) {
      this.#editing = this.#editing === "goal" ? "files" : "goal";
    } else if (matchesKey(data, "enter")) {
      void this.#runReview();
    } else {
      (this.#editing === "goal" ? this.#goalInput : this.#filesInput).handleInput(data);
    }
    this.#onChanged();
    return true;
  }

  renderLines(width: number): string[] {
    const project = this.#projects[this.#projectIndex] ?? "暂无项目";
    const harness = this.#availableHarnesses[this.#harnessIndex] ?? "codex";
    const inner = Math.max(20, width - 6);
    const lines: string[] = [
      ...renderSectionHeading("独立只读审查", "/review · sandbox-exec", width),
      "",
    ];
    if (this.#error) lines.push(...renderNoticeBanner(this.#error, "err", width), "");

    if (this.#result) {
      const r = this.#result;
      lines.push(...renderCard({
        title: `审查报告 · ${r.project}`,
        badgeText: `${r.harness}/${r.model}`,
        badgeTone: "ok",
        tone: "accent",
        width,
        lines: renderKeyValueRows([
          { label: "基线提交", value: r.base.slice(0, 12), tone: "muted" },
          {
            label: "沙箱策略",
            value: r.runtimeEnforcement
              ? `writes=${r.runtimeEnforcement.filesystemWrites} · reads=${r.runtimeEnforcement.projectReads} · ${r.runtimeEnforcement.nativeControls}`
              : "frozen-read-only",
            tone: "info",
          },
          ...(r.effectiveEnvironment ? [{
            label: "技能可见性",
            value: `loaded=${r.effectiveEnvironment.loadedSkills?.length ?? 0} / declared=${r.effectiveEnvironment.declaredSkills?.length ?? 0} · blocked=${r.effectiveEnvironment.blockedCount ?? 0}`,
            tone: "muted" as const,
          }] : []),
          ...(r.verdict ? [{ label: "审查结论", value: r.verdict, tone: "ok" as const }] : []),
          ...(r.summary ? [{ label: "总结摘要", value: r.summary }] : []),
        ], inner),
      }), "");

      const findingLines = r.findings?.length
        ? r.findings.map((f, i) => {
          const sev = (f.severity ?? "note").toLowerCase();
          const paint = sev.includes("high") || sev.includes("err") ? ui.err : sev.includes("warn") || sev.includes("med") ? ui.warn : ui.info;
          return `${i + 1}. ${paint(`[${f.severity ?? "note"}]`)} ${ui.title(`${f.file ?? "?"}:${f.line ?? 0}`)}  ${f.message ?? ""}`;
        })
        : [ui.ok("✓ 未发现明确缺陷。")];

      lines.push(...renderCard({
        title: "发现列表",
        badgeText: `${r.findings?.length ?? 0} 项`,
        badgeTone: r.findings?.length ? "warn" : "ok",
        width,
        lines: findingLines,
      }), "", renderHairline(width), "");

      lines.push(...renderSelectableList([
        { title: "将审查摘要导入对话输入框", badge: "继续追问或修复", badgeTone: "accent" },
        { title: "返回重新配置审查参数" },
      ], this.#resultAction, width, 4));
      return lines;
    }

    lines.push(...renderCard({
      title: "只读多模型交叉审查配置",
      badgeText: "不修改任何代码",
      badgeTone: "info",
      tone: "accent",
      width,
      lines: [
        ...renderKeyValueRows([
          { label: "目标项目", value: project, tone: "info" },
          { label: "审查 CLI", value: harness, tone: "accent" },
        ], inner),
        "",
        ...renderFormFields([
          { label: "审查目标", value: this.#goalInput.getValue(), placeholder: "问题或改动范围" },
          { label: "限定文件", value: this.#filesInput.getValue(), placeholder: "选填 · 逗号分隔路径" },
        ], this.#editing === "goal" ? 0 : 1, inner),
      ],
    }));

    if (this.#busy) lines.push("", `  ${ui.info("正在冻结沙箱中运行独立审查，请稍候…")}`);
    return lines;
  }

  body(width = 88): string {
    return this.renderLines(width).join("\n");
  }

  editor(width: number): string[] {
    if (this.#result) return [];
    return (this.#editing === "goal" ? this.#goalInput : this.#filesInput).render(width);
  }

  help(): string {
    if (this.#busy) return "正在运行只读审查…";
    if (this.#result) return "PgUp/PgDn 滚动 · ↑↓ 选择动作 · Enter 执行 · Esc 返回";
    return "←→ 切换 CLI · ↑↓ 切换项目 · Tab 切输入框 · Enter 开始审查 · Esc 关闭";
  }
}
