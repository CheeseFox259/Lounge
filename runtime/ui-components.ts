import { truncateToWidth, visibleWidth, wrapTextWithAnsi } from "@earendil-works/pi-tui";
import { applyTone, badge, hasColor, sanitizeDisplay, selectionRow, surfaceLine, type Tone, ui } from "./ui-theme.ts";

export type TabItem = {
  id: string;
  label: string;
  badge?: string;
};

export type KeyValueItem = {
  label: string;
  value: string;
  tone?: Tone;
};

export type SelectableRowItem = {
  title: string;
  value?: string;
  subtitle?: string;
  badge?: string;
  badgeTone?: Tone;
  active?: boolean;
};

export type FormFieldView = {
  label: string;
  value: string;
  placeholder?: string;
  secret?: boolean;
  hint?: string;
};

const KNOWN_STATES: Record<string, { label: string; tone: Tone }> = {
  ready: { label: "已就绪", tone: "ok" },
  registered: { label: "已登记", tone: "info" },
  active: { label: "活跃", tone: "ok" },
  running: { label: "运行中", tone: "info" },
  streaming: { label: "生成中", tone: "info" },
  pending: { label: "待审批", tone: "warn" },
  observed: { label: "已发现", tone: "info" },
  unverified: { label: "未验证", tone: "warn" },
  managed: { label: "受管", tone: "accent" },
  awaiting: { label: "待审批", tone: "warn" },
  complete: { label: "已完成", tone: "ok" },
  completed: { label: "已完成", tone: "ok" },
  delivered: { label: "已交付", tone: "ok" },
  integrated: { label: "已集成", tone: "ok" },
  applied: { label: "已应用", tone: "ok" },
  exited: { label: "已退出", tone: "muted" },
  stopped: { label: "已停止", tone: "muted" },
  interrupted: { label: "已中断", tone: "warn" },
  failed: { label: "失败", tone: "err" },
  error: { label: "异常", tone: "err" },
  conflict: { label: "冲突", tone: "err" },
  unavailable: { label: "不可用", tone: "err" },
  missing: { label: "路径缺失", tone: "err" },
  expired: { label: "已过期", tone: "muted" },
  rejected: { label: "已拒绝", tone: "err" },
  denied: { label: "已拒绝", tone: "err" },
  released: { label: "已释放", tone: "muted" },
  draft: { label: "草稿", tone: "info" },
  EXISTS: { label: "已就绪", tone: "ok" },
  NEEDED: { label: "待准备", tone: "warn" },
  PENDING: { label: "等待前置", tone: "muted" },
  bound: { label: "已绑定", tone: "ok" },
  unbound: { label: "未绑定", tone: "muted" },
  unauthorized: { label: "未授权", tone: "warn" },
  checking: { label: "检查中", tone: "info" },
  advancing: { label: "推进中", tone: "info" },
  waiting: { label: "等待中", tone: "warn" },
  review: { label: "待审阅", tone: "warn" },
  blocked: { label: "受阻", tone: "err" },
  transferred: { label: "已交接", tone: "ok" },
  cancelled: { label: "已取消", tone: "muted" },
};

export function translateState(state: string | undefined): { label: string; tone: Tone } {
  if (!state) return { label: "未知", tone: "muted" };
  return KNOWN_STATES[state] ?? { label: state, tone: "muted" };
}

export function renderRule(width: number, caption = "", left = "╭", right = "╮", accentBorder = false): string {
  const safeWidth = Math.max(2, width);
  const paint = accentBorder ? ui.accentSoft : ui.dim;
  if (safeWidth < 4) return paint("─".repeat(safeWidth));
  const titleText = caption ? truncateToWidth(` ${sanitizeDisplay(caption)} `, Math.max(1, safeWidth - 4)) : "";
  const titleChunk = titleText ? (accentBorder ? ui.accent(titleText) : ui.title(titleText)) : "";
  const fillCount = Math.max(0, safeWidth - 2 - (titleText ? 1 : 0) - visibleWidth(titleText));
  return `${paint(left)}${titleText ? paint("─") : ""}${titleChunk}${paint("─".repeat(fillCount))}${paint(right)}`;
}

export function renderStyledRule(width: number, styledCaption: string, left = "╭", right = "╮", accentBorder = false): string {
  const safeWidth = Math.max(2, width);
  const paint = accentBorder ? ui.accentSoft : ui.dim;
  if (safeWidth < 4) return paint("─".repeat(safeWidth));
  const clipped = styledCaption ? truncateToWidth(styledCaption, Math.max(1, safeWidth - 6)) : "";
  const fillCount = Math.max(0, safeWidth - 2 - (clipped ? 3 : 0) - visibleWidth(clipped));
  return clipped
    ? `${paint(left)}${paint("─")} ${clipped} ${paint("─".repeat(fillCount))}${paint(right)}`
    : `${paint(left)}${paint("─".repeat(Math.max(0, safeWidth - 2)))}${paint(right)}`;
}

export function renderHairline(width: number): string {
  return ui.dim("─".repeat(Math.max(1, width)));
}

/** Render compact pill tabs with a single muted underline. */
export function renderTabBar(tabs: readonly TabItem[], activeId: string, width: number): string[] {
  const safeWidth = Math.max(1, width);
  const chips = tabs.map((tab, index) => {
    const active = tab.id === activeId;
    const countSuffix = tab.badge ? ` (${tab.badge})` : "";
    const text = `${index + 1} ${tab.label}${countSuffix}`;
    return active ? badge(text, "accent") : ui.muted(` ${text} `);
  });
  const line = truncateToWidth(chips.join(" "), safeWidth);
  return [line, renderHairline(safeWidth)];
}

/** Render a softly padded bordered card with consistent 2-space internal indentation. */
export function renderCard(options: {
  title?: string;
  badgeText?: string;
  badgeTone?: Tone;
  lines: readonly string[];
  width: number;
  tone?: "dim" | "accent";
}): string[] {
  const { title, badgeText, badgeTone = "info", lines, width, tone = "dim" } = options;
  const safeWidth = Math.max(1, width);
  const bodyLines = lines.length ? lines : [ui.muted("暂无内容")];
  if (safeWidth < 8) {
    const compact = [
      ...(title ? [ui.title(sanitizeDisplay(title))] : []),
      ...bodyLines.map((raw) => sanitizeDisplay(raw).replaceAll("\t", "   ")),
    ];
    return compact.map((line) => truncateToWidth(line, safeWidth));
  }
  const innerWidth = Math.max(1, safeWidth - 4);
  const borderPaint = tone === "accent" ? ui.accentSoft : ui.dim;
  const headerChunks = [
    title ? ui.title(sanitizeDisplay(title)) : "",
    badgeText ? badge(sanitizeDisplay(badgeText), badgeTone) : "",
  ].filter(Boolean);
  const topLine = truncateToWidth(renderStyledRule(safeWidth, headerChunks.join(" "), "╭", "╮", tone === "accent"), safeWidth);

  const output: string[] = [topLine];

  for (const raw of bodyLines) {
    if (raw === "") {
      output.push(`${borderPaint("│")} ${" ".repeat(innerWidth)} ${borderPaint("│")}`);
      continue;
    }
    const normalized = sanitizeDisplay(raw).replaceAll("\t", "   ");
    for (const part of normalized.split("\n")) {
      const wrapped = part === "" ? [""] : wrapTextWithAnsi(part, innerWidth);
      for (const rawPiece of wrapped) {
        const piece = truncateToWidth(rawPiece, innerWidth);
        const pad = " ".repeat(Math.max(0, innerWidth - visibleWidth(piece)));
        output.push(`${borderPaint("│")} ${piece}${pad} ${borderPaint("│")}`);
      }
    }
  }
  output.push(truncateToWidth(renderRule(safeWidth, "", "╰", "╯", tone === "accent"), safeWidth));
  return output;
}

/** Render a lighter left-bordered block for timeline events and subtle callouts. */
export function renderCallout(options: {
  title: string;
  tone?: Tone;
  lines?: readonly string[];
  width: number;
}): string[] {
  const { title, tone = "accent", lines = [], width } = options;
  const safeWidth = Math.max(4, width);
  const innerWidth = Math.max(1, safeWidth - 3);
  const bar = tone === "warn" ? ui.warn("▎") : tone === "err" ? ui.err("▎") : tone === "ok" ? ui.ok("▎") : ui.accentSoft("▎");
  const head = truncateToWidth(
    `${bar} ${applyTone(truncateToWidth(sanitizeDisplay(title), innerWidth), tone === "default" ? "accent" : tone)}`,
    safeWidth,
  );
  const out = [head];
  for (const raw of lines) {
    if (!raw) continue;
    for (const part of sanitizeDisplay(raw).replaceAll("\t", "   ").split("\n")) {
      for (const wrapped of wrapTextWithAnsi(part, innerWidth)) {
        out.push(truncateToWidth(`${bar} ${ui.muted(wrapped)}`, safeWidth));
      }
    }
  }
  return out;
}

export function renderSectionHeading(title: string, rightText: string | undefined, width: number): string[] {
  const safeWidth = Math.max(1, width);
  const left = ui.title(sanitizeDisplay(title));
  const right = rightText ? ui.muted(sanitizeDisplay(rightText)) : "";
  const gap = right ? Math.max(1, safeWidth - visibleWidth(left) - visibleWidth(right)) : 0;
  const row = right && visibleWidth(left) + visibleWidth(right) + 1 <= safeWidth
    ? `${left}${" ".repeat(gap)}${right}`
    : truncateToWidth(right ? `${left} · ${right}` : left, safeWidth);
  return [row, renderHairline(safeWidth)];
}

/** Render aligned 2-column metadata rows with hanging indentation on wrapped values. */
export function renderKeyValueRows(items: readonly KeyValueItem[], width: number, labelCols = 14): string[] {
  const safeWidth = Math.max(4, width);
  const maxLabel = items.reduce((max, item) => Math.max(max, visibleWidth(sanitizeDisplay(item.label))), 0);
  const cols = Math.min(labelCols, Math.max(1, Math.min(maxLabel, Math.floor(safeWidth * 0.36))));
  const valueWidth = Math.max(1, safeWidth - cols - 3);
  const lines: string[] = [];

  for (const { label, value, tone = "default" } of items) {
    const cleanLabel = truncateToWidth(sanitizeDisplay(label), cols);
    const labelPad = " ".repeat(Math.max(0, cols - visibleWidth(cleanLabel)));
    const wrapped = wrapTextWithAnsi(sanitizeDisplay(value || "—").replaceAll("\t", "   "), valueWidth);
    wrapped.forEach((line, index) => {
      if (index === 0) {
        lines.push(truncateToWidth(` ${ui.muted(cleanLabel)}${labelPad}  ${applyTone(line, tone)}`, safeWidth));
      } else {
        lines.push(truncateToWidth(`${" ".repeat(cols + 3)}${applyTone(line, tone)}`, safeWidth));
      }
    });
  }
  return lines;
}

export function renderSelectableList(
  items: readonly SelectableRowItem[],
  selectedIndex: number,
  width: number,
  maxItems = 9,
): string[] {
  const safeWidth = Math.max(1, width);
  if (!items.length) return [truncateToWidth(`  ${ui.muted("暂无条目")}`, safeWidth)];
  const clamped = Math.max(0, Math.min(items.length - 1, selectedIndex));
  const windowSize = Math.max(1, maxItems);
  const start = Math.max(0, Math.min(items.length - windowSize, clamped - Math.floor(windowSize / 2)));
  const end = Math.min(items.length, start + windowSize);
  const hasValues = items.some((item) => item.value !== undefined);
  const labelColumn = hasValues
    ? Math.min(20, Math.max(4, ...items.map((it) => visibleWidth(sanitizeDisplay(it.title)) + 3)))
    : 0;
  const lines: string[] = [];

  if (start > 0) lines.push(truncateToWidth(`  ${ui.dim(`↑ 上方还有 ${start} 项`)}`, safeWidth));
  for (let i = start; i < end; i++) {
    const item = items[i]!;
    const selected = i === clamped;
    const pointer = selected ? ui.accent("▎›") : item.active ? ` ${ui.ok("•")}` : "  ";
    const statusText = item.badge ? ` ${badge(item.badge, item.badgeTone ?? "muted")}` : "";
    const rawTitle = sanitizeDisplay(item.title);
    const titleBudget = Math.max(1, safeWidth - 5 - visibleWidth(statusText));
    let bodyText: string;
    if (hasValues) {
      const clippedLabel = truncateToWidth(rawTitle, Math.min(titleBudget, Math.max(1, labelColumn - 1)));
      const pad = " ".repeat(Math.max(1, labelColumn - visibleWidth(clippedLabel)));
      const valueText = item.value !== undefined ? sanitizeDisplay(item.value) : "";
      const valBudget = Math.max(0, titleBudget - visibleWidth(clippedLabel) - pad.length);
      const clippedValue = valueText ? truncateToWidth(selected ? valueText : ui.muted(valueText), valBudget) : "";
      bodyText = `${clippedLabel}${clippedValue ? `${pad}${clippedValue}` : ""}`;
    } else {
      bodyText = truncateToWidth(rawTitle, titleBudget);
    }
    const row = truncateToWidth(`${pointer} ${bodyText}${statusText}`, Math.max(1, safeWidth - 1));
    lines.push(selected ? truncateToWidth(selectionRow(` ${row}`, safeWidth), safeWidth) : truncateToWidth(` ${row}`, safeWidth));
    if (item.subtitle) {
      const subText = sanitizeDisplay(item.subtitle);
      lines.push(truncateToWidth(`     ${selected ? ui.title(subText) : ui.muted(subText)}`, safeWidth));
    }
  }
  if (end < items.length) lines.push(truncateToWidth(`  ${ui.dim(`↓ 下方还有 ${items.length - end} 项`)}`, safeWidth));
  return lines;
}

export function renderFormFields(fields: readonly FormFieldView[], activeIndex: number, width: number): string[] {
  const safeWidth = Math.max(4, width);
  const lines: string[] = [];
  fields.forEach((field, index) => {
    const active = index === activeIndex;
    const pointer = active ? ui.accent("›") : " ";
    const displayValue = field.secret && field.value
      ? "•".repeat(Math.min(24, field.value.length))
      : field.value || ui.muted(field.placeholder ?? "待填写");
    const labelLimit = Math.min(20, Math.max(1, Math.floor(safeWidth * 0.4)));
    const row = ` ${pointer} ${ui.muted(truncateToWidth(field.label, labelLimit))}  ${displayValue}`;
    lines.push(active ? truncateToWidth(surfaceLine(row, safeWidth, "card"), safeWidth) : truncateToWidth(row, safeWidth));
    if (active && field.hint) {
      lines.push(truncateToWidth(`     ${ui.dim(field.hint)}`, safeWidth));
    }
  });
  return lines;
}

/** Colorize unified diff output cleanly inside the content measure. */
export function renderDiffLines(diffLines: readonly string[], width: number): string[] {
  const safeWidth = Math.max(4, width);
  if (!diffLines.length) return [truncateToWidth(`  ${ui.muted("无直接文件文本差异，将按变更摘要执行")}`, safeWidth)];
  const out: string[] = [];
  for (const raw of diffLines) {
    const line = sanitizeDisplay(raw).replaceAll("\t", "   ");
    let painted = line;
    if (line.startsWith("+++") || line.startsWith("---")) painted = ui.title(line);
    else if (line.startsWith("@@")) painted = ui.info(line);
    else if (line.startsWith("+")) painted = ui.ok(line);
    else if (line.startsWith("-")) painted = ui.err(line);
    else painted = ui.muted(line);
    for (const part of wrapTextWithAnsi(painted, Math.max(2, safeWidth - 2))) {
      out.push(truncateToWidth(`  ${part}`, safeWidth));
    }
  }
  return out;
}

export function renderNoticeBanner(notice: string, tone: Tone, width: number): string[] {
  if (!notice.trim()) return [];
  const safeWidth = Math.max(4, width);
  return wrapTextWithAnsi(sanitizeDisplay(notice), Math.max(2, safeWidth - 4)).map((line) =>
    truncateToWidth(surfaceLine(`  ${applyTone(line, tone)}`, safeWidth, "card"), safeWidth));
}

/**
 * Translate raw English/technical CLI action titles and field labels into cohesive Chinese UX copy.
 * Used when adapting Python Home catalog / action metadata into native Lounge cards.
 */
const ACTION_TITLE_ZH: Record<string, string> = {
  "project-add": "登记项目",
  "project-update": "编辑项目",
  "project-grant": "授予权限",
  "project-revoke": "撤销权限",
  "project-remove": "移除登记",
  "preset-create": "新建预设",
  "preset-import": "导入预设",
  "preset-save": "保存预设",
  "preset-install": "准备预设",
  "preset-use": "启用预设",
  "preset-default": "设为默认",
  "preset-export": "导出预设",
  "preset-rollback": "回退版本",
  "preset-repair": "修复预设",
  "preset-remove": "清理预设",
  "capability-add": "添加能力",
  "capability-install": "准备版本",
  "capability-use": "分配能力",
  "capability-invoke": "执行能力",
  "capability-release": "释放能力",
  "capability-update": "更新能力",
  "capability-repair": "修复版本",
  "capability-remove": "移除能力",
  "maintain-check": "检查资源",
  "maintain-preview": "预览更新",
  "maintain-verify": "验证更新",
  "maintain-install": "安装更新",
  "maintain-health": "健康检查",
  "maintain-use": "演练版本",
  "maintain-repair": "修复投影",
  "maintain-rollback": "回退版本",
  "maintain-remove": "清理版本",
  "bookshelf-add": "新建笔记",
  "bookshelf-update": "编辑笔记",
  "bookshelf-remove": "删除笔记",
  "doctor": "环境诊断",
  "live": "依赖探测",
  "install": "安装产品",
  "upgrade": "升级产品",
  "uninstall": "卸载产品",
};

const FIELD_LABEL_ZH: Record<string, string> = {
  id: "标识",
  path: "本地路径",
  name: "名称",
  category: "分类",
  lifecycle: "生命周期",
  guidance: "指导说明",
  harness: "目标 CLI",
  operations: "允许操作",
  source: "来源",
  bundle: "导入包路径",
  revision: "版本摘要",
  task: "任务 ID",
  fallback: "原生回退",
  output: "输出路径",
  definition: "定义文件",
  input: "输入路径",
  allow_script: "允许脚本",
  operation: "操作类型",
  approval: "批准口令",
  text: "段落文本",
  sheet: "工作表名",
  range: "单元格范围",
  sum: "汇总数值",
  upstream_repo: "上游仓库",
  ref: "目标 Ref",
  decisions: "决策配置",
  candidate: "候选目录",
  owners: "托管宿主",
  draft: "草稿路径",
  bin_dir: "安装目录",
};

export function translateHomeActionTitle(id: string, fallbackTitle: string): string {
  return ACTION_TITLE_ZH[id] ?? fallbackTitle;
}

export function translateHomeFieldLabel(name: string, fallbackLabel: string): string {
  return FIELD_LABEL_ZH[name] ?? fallbackLabel;
}
