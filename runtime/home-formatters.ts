import { renderCard, renderKeyValueRows, translateState } from "./ui-components.ts";
import { renderMarkdownLines, ui } from "./ui-theme.ts";

export type HomeModuleEntry = {
  id: string;
  title: string;
  subtitle: string;
  detail: Record<string, unknown>;
};

const HARNESS_NAMES: Record<string, string> = {
  pi: "Pi",
  codex: "Codex",
  claude: "Claude Code",
  kimi: "Kimi Code",
  antigravity: "Antigravity",
};

const KIND_LABELS: Record<string, string> = {
  git: "Git 仓库",
  worktree: "Git 工作树",
  "nested-directory": "嵌套子目录",
  container: "多仓库上级目录",
  directory: "普通本地目录",
  missing: "本地路径不存在",
};

const EXTRA_KEY_ZH: Record<string, string> = {
  id: "标识",
  name: "名称",
  owner: "归属方",
  revision: "版本摘要",
  sourceRevision: "来源版本",
  purpose: "用途说明",
  description: "能力描述",
  defaultExposure: "默认暴露级别",
  harness: "适配 Harness",
  harnesses: "支持 Harness",
  tools: "包含工具",
  capabilities: "能力列表",
  skills: "包含技能",
  entrypoints: "入口脚本",
  command: "执行命令",
  source: "来源路径",
  target: "目标位置",
  installed: "已安装状态",
  healthy: "健康状态",
  state: "状态",
  status: "状态",
  version: "版本",
  sourceCommit: "源码提交",
};

function formatScalar(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "boolean") return value ? "是" : "否";
  if (Array.isArray(value)) {
    if (!value.length) return "无";
    return value.map((item) => (typeof item === "string" || typeof item === "number" ? String(item) : JSON.stringify(item))).join(", ");
  }
  if (typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>);
    if (!entries.length) return "无";
    return entries.map(([k, v]) => `${EXTRA_KEY_ZH[k] ?? k}: ${formatScalar(v)}`).join(" · ");
  }
  return String(value);
}

/** Render structured Project details without raw JSON dumps. */
export function renderProjectDetailLines(entry: HomeModuleEntry, detail: Record<string, unknown>, width: number): string[] {
  const inner = Math.max(20, width - 6);
  const kind = String(detail.kind ?? "");
  const lifecycle = String(detail.lifecycle ?? "active");
  const st = translateState(kind === "missing" ? "missing" : lifecycle);
  const worktree = detail.worktree as { path?: string } | null | undefined;
  const access = detail.access as { grants?: Array<{ harness: string; operations?: string[]; binding?: string }> } | undefined;

  const lines: string[] = [
    ...renderCard({
      title: `项目「${String(detail.name ?? entry.title)}」`,
      badgeText: st.label,
      badgeTone: st.tone,
      tone: kind === "missing" ? "dim" : "accent",
      width,
      lines: renderKeyValueRows([
        { label: "项目标识", value: String(detail.id ?? entry.id) },
        { label: "本地路径", value: String(detail.path ?? "—") },
        { label: "目录类型", value: KIND_LABELS[kind] ?? (kind || "未知"), tone: kind === "missing" ? "err" : "info" },
        { label: "Git 根目录", value: String(detail.gitRoot ?? "无独立 Git 仓") },
        ...(worktree?.path ? [{ label: "当前工作树", value: worktree.path }] : []),
        { label: "项目分类", value: String(detail.category ?? "未分类") },
        { label: "项目指导", value: String(detail.guidance ?? "未设置"), tone: detail.guidance ? "default" : "muted" },
      ], inner),
    }),
  ];

  const grants = access?.grants ?? [];
  lines.push("");
  lines.push(...renderCard({
    title: "本机设备授权",
    badgeText: grants.length ? `${grants.length} 项` : "未配置",
    badgeTone: grants.length ? "ok" : "muted",
    width,
    lines: grants.length
      ? renderKeyValueRows(grants.map((g) => ({
        label: HARNESS_NAMES[g.harness] ?? g.harness,
        value: `${(g.operations ?? []).join(", ") || "无操作"} · ${translateState(g.binding).label}`,
        tone: g.binding === "bound" ? "ok" : "muted",
      })), inner)
      : [ui.muted("尚未为任何 Harness 授予设备写权限；可在下方操作中添加授权。")],
  }));

  return lines;
}

/** Render shared Knowledge note content as formatted Markdown. */
export function renderKnowledgeDetailLines(noteId: string, content: string, width: number): string[] {
  const inner = Math.max(16, width - 6);
  const rendered = content.trim()
    ? renderMarkdownLines(content, inner)
    : [ui.muted("空文档")];
  return renderCard({
    title: `共享知识 · ${noteId}`,
    badgeText: "Markdown",
    badgeTone: "info",
    tone: "accent",
    width,
    lines: rendered,
  });
}

/** Render Preset, Capability, or Workbench resource metadata as Chinese key-value cards. */
export function renderResourceDetailLines(
  category: "preset" | "capability" | "workbench",
  entry: HomeModuleEntry,
  detail: Record<string, unknown>,
  width: number,
): string[] {
  const inner = Math.max(20, width - 6);
  const categoryTitle = category === "preset" ? "预设 Preset" : category === "capability" ? "扩展工具能力" : "工作台维护资源";
  const isDraft = Boolean(detail.draft);
  const badgeText = isDraft ? "草稿" : String(detail.owner ?? detail.defaultExposure ?? "已就绪");

  const rows: { label: string; value: string; tone?: "default" | "accent" | "muted" | "dim" | "ok" | "warn" | "err" | "info" }[] = [
    { label: "资源标识", value: entry.id },
  ];
  const orderedKeys = ["purpose", "description", "owner", "defaultExposure", "revision", "sourceRevision", "tools", "skills", "capabilities", "harnesses"];
  const seen = new Set<string>(["id", "draft"]);

  for (const key of orderedKeys) {
    if (key in detail && detail[key] !== undefined && detail[key] !== null) {
      seen.add(key);
      rows.push({ label: EXTRA_KEY_ZH[key] ?? key, value: formatScalar(detail[key]) });
    }
  }
  for (const [key, value] of Object.entries(detail)) {
    if (seen.has(key) || value === undefined || value === null) continue;
    rows.push({ label: EXTRA_KEY_ZH[key] ?? key, value: formatScalar(value), tone: "muted" });
  }

  return renderCard({
    title: `${categoryTitle} · ${entry.title}`,
    badgeText,
    badgeTone: isDraft ? "warn" : "info",
    tone: "accent",
    width,
    lines: renderKeyValueRows(rows, inner),
  });
}

/** Render System Version, Installation & Harness Adapters card cleanly. */
export function renderSystemOverviewLines(detail: Record<string, unknown>, width: number): string[] {
  const inner = Math.max(20, width - 6);
  const version = (detail.version ?? {}) as { version?: string; sourceCommit?: string };
  const status = (detail.status ?? {}) as {
    home?: string;
    installation?: { root?: string; launcher?: string; adapters?: Record<string, { state?: string; launcher?: string }> } | null;
  };
  const install = status.installation;
  const adapters = install?.adapters ?? {};

  const lines: string[] = [
    ...renderCard({
      title: "Agent Lounge 产品与运行状态",
      badgeText: `v${version.version ?? "dev"}`,
      badgeTone: "ok",
      tone: "accent",
      width,
      lines: renderKeyValueRows([
        { label: "产品版本", value: String(version.version ?? "working-tree") },
        { label: "源码提交", value: String(version.sourceCommit ?? "本地工作区"), tone: "muted" },
        { label: "当前 Home", value: String(status.home ?? "—") },
        { label: "安装状态", value: install ? `已托管安装 (${install.root ?? install.launcher ?? "已就绪"})` : "源码直连开发态", tone: install ? "ok" : "info" },
      ], inner),
    }),
  ];

  const adapterEntries = Object.entries(adapters);
  if (adapterEntries.length) {
    lines.push("");
    lines.push(...renderCard({
      title: "CLI 适配器投影状态",
      width,
      lines: renderKeyValueRows(adapterEntries.map(([name, info]) => {
        const st = translateState(info?.state);
        return {
          label: HARNESS_NAMES[name] ?? name,
          value: `${st.label}${info?.launcher ? ` · ${info.launcher}` : ""}`,
          tone: st.tone,
        };
      }), inner),
    }));
  }
  return lines;
}

/** Render Doctor / Live Probe / Action Execution results as readable cards (never raw JSON). */
export function renderActionResultLines(
  title: string,
  code: number,
  facts: Record<string, unknown>,
  diagnostics: readonly string[],
  unknowns: readonly string[],
  width: number,
): string[] {
  const inner = Math.max(20, width - 6);
  const rows: { label: string; value: string; tone?: "default" | "ok" | "warn" | "err" | "info" | "muted" }[] = [];

  for (const [key, value] of Object.entries(facts)) {
    if (Array.isArray(value) && value.every((item) => typeof item === "object" && item !== null)) {
      rows.push({ label: EXTRA_KEY_ZH[key] ?? key, value: `${value.length} 项记录`, tone: "info" });
      for (const item of value.slice(0, 12)) {
        const obj = item as Record<string, unknown>;
        const name = String(obj.id ?? obj.name ?? obj.harness ?? obj.check ?? "条目");
        const stText = String(obj.status ?? obj.state ?? (obj.ok === true ? "通过" : obj.ok === false ? "异常" : formatScalar(obj)));
        rows.push({
          label: `  · ${name}`,
          value: obj.message ? `${stText} — ${String(obj.message)}` : stText,
          tone: obj.ok === false || obj.status === "error" || obj.state === "missing" ? "err" : "muted",
        });
      }
      continue;
    }
    rows.push({ label: EXTRA_KEY_ZH[key] ?? key, value: formatScalar(value) });
  }

  const lines: string[] = [
    ...renderCard({
      title: `执行结果 · ${title}`,
      badgeText: code === 0 ? "成功" : `返回码 ${code}`,
      badgeTone: code === 0 ? "ok" : "warn",
      tone: code === 0 ? "accent" : "dim",
      width,
      lines: [
        ...(rows.length ? renderKeyValueRows(rows, inner) : [ui.muted("操作已完成，无额外输出字段。")]),
        ...(diagnostics.length ? ["", ...diagnostics.map((d) => `${ui.info("•")} ${d}`)] : []),
        ...(unknowns.length ? ["", ...unknowns.map((u) => `${ui.warn("?")} ${u}`)] : []),
      ],
    }),
  ];
  return lines;
}
