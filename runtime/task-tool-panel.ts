import { randomUUID } from "node:crypto";
import { matchesKey } from "@earendil-works/pi-tui";
import { call } from "./task-rpc.ts";
import type { ToolCapabilityTarget, ToolCapabilityView, ToolCatalogEntry, ToolInvocation, ToolReference } from "./task-tool-protocol.ts";
import {
  renderCard, renderKeyValueRows, renderNoticeBanner, renderSectionHeading,
  renderSelectableList, renderTabBar, translateState,
} from "./ui-components.ts";
import { ui } from "./ui-theme.ts";

function reference({ toolId, revision }: ToolReference): string {
  return `${toolId}@${revision}`;
}

function location(target: ToolCapabilityTarget): string {
  return target.kind === "service" ? target.url : target.path;
}

export class TaskToolPanel {
  #rows: ToolInvocation[] = [];
  #selection = 0;
  #tools: ToolCatalogEntry[] = [];
  #toolSelection = 0;
  #capabilityPage = false;
  #capabilities?: { key: string; rows: ToolCapabilityView[] };
  #notice = "";
  #request?: { invocationId: string; requestId: string };
  #continuing = false;
  #lastRefresh = 0;
  #refreshRequest = 0;

  readonly #socket: string;
  readonly #taskId: string;
  readonly #render: () => void;

  constructor(socket: string, taskId: string, render: () => void) {
    this.#socket = socket;
    this.#taskId = taskId;
    this.#render = render;
  }

  async refresh(force = false): Promise<void> {
    if (!force && Date.now() - this.#lastRefresh < 400) return;
    this.#lastRefresh = Date.now();
    const request = ++this.#refreshRequest;
    const [{ invocations }, { revisions }] = await Promise.all([
      call(this.#socket, "tool.receipt", { id: this.#taskId }),
      call(this.#socket, "tool.catalog", { id: this.#taskId }),
    ]);
    if (request !== this.#refreshRequest) return;
    const selected = this.#rows[this.#selection]?.id;
    this.#rows = invocations;
    this.#selection = Math.max(0, this.#rows.findIndex(({ id }) => id === selected));
    const selectedTool = this.#tools[this.#toolSelection];
    this.#tools = revisions;
    this.#toolSelection = Math.max(0, this.#tools.findIndex((tool) => selectedTool && reference(tool) === reference(selectedTool)));
    const tool = this.#selectedTool();
    if (tool) {
      const { toolId, revision } = tool;
      const { capabilities } = await call(this.#socket, "tool.capabilities", { id: this.#taskId, toolId, revision });
      if (request !== this.#refreshRequest) return;
      this.#capabilities = { key: reference(tool), rows: capabilities };
    }
    this.#render();
  }

  handleInput(data: string): boolean {
    if (matchesKey(data, "escape")) return false;
    const key = data.length === 1 ? data.toLowerCase() : "";
    const offset = matchesKey(data, "up") ? -1 : matchesKey(data, "down") ? 1 : 0;
    const targetCaps = key === "2" ? true : key === "1" ? false
      : (matchesKey(data, "left") || matchesKey(data, "right")) ? !this.#capabilityPage
      : undefined;
    if (targetCaps !== undefined && targetCaps !== this.#capabilityPage) {
      if (targetCaps) {
        const tool = this.#selectedTool();
        if (tool) this.#toolSelection = Math.max(0, this.#tools.findIndex((row) => reference(row) === reference(tool)));
      }
      this.#capabilityPage = targetCaps;
      void this.refresh(true).catch((error) => this.#showError(error));
    }
    if (offset) {
      if (this.#capabilityPage && this.#tools.length) {
        this.#toolSelection = Math.max(0, Math.min(this.#tools.length - 1, this.#toolSelection + offset));
      } else if (this.#rows.length) {
        this.#selection = Math.max(0, Math.min(this.#rows.length - 1, this.#selection + offset));
      }
      this.#notice = "";
      void this.refresh(true).catch((error) => this.#showError(error));
    }
    if ((matchesKey(data, "enter") || key === "r") && !this.#capabilityPage) void this.#resume();
    return true;
  }

  #showError(error: unknown): void {
    this.#notice = error instanceof Error ? error.message : "刷新工具状态失败";
    this.#render();
  }

  #selectedTool(): ToolReference | undefined {
    return this.#capabilityPage ? this.#tools[this.#toolSelection] : this.#rows[this.#selection] ?? this.#tools[0];
  }

  async #resume(): Promise<void> {
    const selected = this.#rows[this.#selection];
    if (!selected?.canContinue || this.#continuing) return;
    if (this.#request?.invocationId !== selected.id) {
      this.#request = { invocationId: selected.id, requestId: randomUUID() };
    }
    this.#continuing = true;
    try {
      await call(this.#socket, "tool.continue", { id: this.#taskId, ...this.#request });
      this.#request = undefined;
      this.#notice = "已批准继续执行";
      await this.refresh(true);
    } catch (error) {
      this.#notice = error instanceof Error ? error.message : "恢复执行失败";
    } finally {
      this.#continuing = false;
      this.#render();
    }
  }

  renderLines(width: number): string[] {
    const inner = Math.max(20, width - 6);
    const lines: string[] = [
      ...renderSectionHeading("任务工具中心", this.#taskId.slice(0, 8), width),
      "",
      ...renderTabBar([
        { id: "runs", label: "运行记录", badge: this.#rows.length ? String(this.#rows.length) : undefined },
        { id: "caps", label: "能力目录", badge: this.#tools.length ? String(this.#tools.length) : undefined },
      ], this.#capabilityPage ? "caps" : "runs", width),
      "",
    ];
    if (this.#notice) lines.push(...renderNoticeBanner(this.#notice, "info", width), "");

    const tool = this.#selectedTool();
    const capRows = tool && this.#capabilities?.key === reference(tool) ? this.#capabilities.rows : undefined;
    const capLines = capRows?.length
      ? capRows.map(({ capability, state, diagnostic }) => {
        const st = translateState(state);
        return `${ui.title(capability.name)} (${capability.target.kind})  ${ui.muted(`[${st.label}]`)}\n  ${ui.muted(`${capability.projectId}/${capability.scopeId} · ${location(capability.target)}`)}${diagnostic ? `\n  ${ui.warn(diagnostic)}` : ""}`;
      })
      : [ui.muted(capRows ? "默认编排能力：运行状态读取、事件等待、结果读写、派遣提案" : "正在读取工具能力详情…")];

    if (this.#capabilityPage) {
      if (!this.#tools.length) {
        lines.push(...renderCard({ title: "任务工具目录", width, lines: ["当前任务暂无注册的自定义任务工具。"] }));
        return lines;
      }
      lines.push(...renderSelectableList(
        this.#tools.map((t) => ({ title: `${t.name}`, subtitle: reference(t) })),
        this.#toolSelection,
        width,
        6,
      ), "");
      lines.push(...renderCard({ title: `工具能力详情 · ${tool ? reference(tool) : ""}`, width, lines: capLines }));
      return lines;
    }

    if (!this.#rows.length) {
      lines.push(...renderCard({ title: "暂无工具调用记录", width, lines: ["该对话目前还没有产生工具运行记录。"] }));
      return lines;
    }

    lines.push(...renderSelectableList(
      this.#rows.map((row) => {
        const st = translateState(row.status);
        return {
          title: `${row.toolId}@${row.revision}`,
          subtitle: `调用 ${row.id.slice(0, 10)} · ${row.calls.length} 次动作`,
          badge: st.label,
          badgeTone: st.tone,
        };
      }),
      this.#selection,
      width,
      6,
    ), "");

    const selected = this.#rows[this.#selection]!;
    const st = translateState(selected.status);
    lines.push(...renderCard({
      title: `调用详情 · ${selected.id.slice(0, 12)}`,
      badgeText: st.label,
      badgeTone: st.tone,
      tone: "accent",
      width,
      lines: [
        ...renderKeyValueRows([
          { label: "工具版本", value: `${selected.toolId}@${selected.revision}` },
          ...(selected.caller.kind === "dispatch"
            ? [{ label: "来源派遣", value: `${selected.caller.projectId} · ${selected.caller.dispatchId} · 运行 ${selected.caller.runId}` }] : []),
          ...(selected.wait ? [{ label: "等待条件", value: `${selected.wait.type} · 游标 ${selected.wait.cursor}` }] : []),
          ...(selected.diagnostic?.message ? [{ label: "诊断信息", value: selected.diagnostic.message, tone: "warn" as const }] : []),
        ], inner),
        ...(selected.calls.length ? ["", ...selected.calls.map(({ name, status: s, diagnostic }, i) =>
          `  ${i + 1}. ${name} · ${translateState(s).label}${diagnostic ? ` — ${diagnostic}` : ""}`)] : []),
      ],
    }));

    return lines;
  }

  body(width = 88): string {
    return this.renderLines(width).join("\n");
  }

  help(): string {
    const canResume = !this.#capabilityPage && this.#rows[this.#selection]?.canContinue;
    return `←→ 切换标签 · ↑↓ 选择记录${canResume ? " · Enter 继续执行" : ""} · Esc 返回`;
  }
}
