import { Markdown, type MarkdownTheme, truncateToWidth, visibleWidth, wrapTextWithAnsi } from "@earendil-works/pi-tui";

export type Tone = "default" | "accent" | "muted" | "dim" | "ok" | "warn" | "err" | "info";

export type CanvasLayout = {
  viewportWidth: number;
  marginLeft: number;
  innerWidth: number;
};

export function hasColor(): boolean {
  return process.env.NO_COLOR === undefined && process.env.TERM !== "dumb";
}

/** Strip unsafe terminal control sequences while normalizing tabs. */
export function sanitizeDisplay(text: string): string {
  return text.replace(/[\u0000-\u0008\u000b-\u001a\u001c-\u001f\u007f-\u009f]/g, "");
}

function wrapAnsi(code: string, text: string): string {
  if (!hasColor() || !text) return text;
  return `\x1b[${code}m${text}\x1b[0m`;
}

export const ui = {
  accent: (text: string) => wrapAnsi("1;38;2;94;234;212", text),
  accentSoft: (text: string) => wrapAnsi("38;2;45;212;191", text),
  title: (text: string) => wrapAnsi("1;38;2;241;245;249", text),
  body: (text: string) => wrapAnsi("38;2;226;232;240", text),
  muted: (text: string) => wrapAnsi("38;2;148;163;184", text),
  dim: (text: string) => wrapAnsi("38;2;100;116;139", text),
  ok: (text: string) => wrapAnsi("38;2;74;222;128", text),
  warn: (text: string) => wrapAnsi("38;2;251;191;36", text),
  err: (text: string) => wrapAnsi("38;2;251;113;133", text),
  info: (text: string) => wrapAnsi("38;2;56;189;248", text),
  code: (text: string) => wrapAnsi("38;2;165;243;252", text),
  italic: (text: string) => wrapAnsi("3", text),
  bold: (text: string) => wrapAnsi("1", text),
  strike: (text: string) => wrapAnsi("9", text),
  underline: (text: string) => wrapAnsi("4", text),
} as const;

export function applyTone(text: string, tone: Tone = "default"): string {
  switch (tone) {
    case "accent": return ui.accent(text);
    case "muted": return ui.muted(text);
    case "dim": return ui.dim(text);
    case "ok": return ui.ok(text);
    case "warn": return ui.warn(text);
    case "err": return ui.err(text);
    case "info": return ui.info(text);
    default: return ui.body(text);
  }
}

export function badge(label: string, tone: Tone = "info"): string {
  if (!hasColor()) return `[${label}]`;
  const pillColor: Record<Tone, string> = {
    default: "38;2;226;232;240;48;2;51;65;85",
    accent: "1;38;2;19;78;74;48;2;94;234;212",
    muted: "38;2;203;213;225;48;2;30;41;59",
    dim: "38;2;148;163;184;48;2;30;41;59",
    ok: "1;38;2;20;83;45;48;2;74;222;128",
    warn: "1;38;2;120;53;15;48;2;251;191;36",
    err: "1;38;2;136;19;55;48;2;251;113;133",
    info: "1;38;2;12;74;110;48;2;56;189;248",
  };
  return `\x1b[${pillColor[tone]}m ${label} \x1b[0m`;
}

const SELECTED_ROW_BG = "\x1b[48;2;22;58;66m";
const SELECTED_ROW_FG = "\x1b[38;2;236;254;255m";
const SELECTED_ROW_STYLE = `\x1b[1m${SELECTED_ROW_FG}${SELECTED_ROW_BG}`;

export function selectionRow(text: string, width: number): string {
  const clipped = truncateToWidth(text, Math.max(1, width));
  if (!hasColor()) return clipped;
  // Re-apply row highlight styles across inner chalk/badge resets so colored pills stay vivid inside selected rows.
  const preserved = clipped
    .replaceAll("\x1b[0m", `\x1b[0m${SELECTED_ROW_STYLE}`)
    .replaceAll("\x1b[m", `\x1b[0m${SELECTED_ROW_STYLE}`)
    .replaceAll("\x1b[39m", SELECTED_ROW_FG)
    .replaceAll("\x1b[49m", SELECTED_ROW_BG)
    .replaceAll("\x1b[22m", "\x1b[1m");
  const pad = " ".repeat(Math.max(0, width - visibleWidth(clipped)));
  return `${SELECTED_ROW_STYLE}${preserved}${pad}\x1b[0m`;
}

export function surfaceLine(line: string, width: number, kind: "user" | "card" | "drawer"): string {
  const clipped = truncateToWidth(line, Math.max(1, width));
  if (!hasColor()) return clipped;
  const pad = " ".repeat(Math.max(0, width - visibleWidth(clipped)));
  const bg = kind === "user" ? "48;2;28;38;54" : kind === "drawer" ? "48;2;17;24;39" : "48;2;22;30;44";
  return `\x1b[${bg}m${clipped}${pad}\x1b[0m`;
}

export function tintUserMessage(text: string, width: number): string[] {
  const cleanWidth = Math.max(1, width - 3);
  const lines = wrapTextWithAnsi(sanitizeDisplay(text).replaceAll("\t", "   "), cleanWidth);
  return lines.map((line, index) => {
    const gutter = index === 0 ? ui.accent("▎ ") : ui.accentSoft("▎ ");
    return surfaceLine(`${gutter}${ui.body(line)}`, width, "user");
  });
}

/** Compute balanced centered reading column geometry for any terminal width. */
export function computeCanvasLayout(viewportWidth: number): CanvasLayout {
  const safeWidth = Math.max(1, viewportWidth);
  const marginLeft = safeWidth > 20 ? 1 : 0;
  return { viewportWidth: safeWidth, marginLeft, innerWidth: Math.max(1, safeWidth - marginLeft * 2) };
}

export function padToCanvas(lines: readonly string[], layout: CanvasLayout): string[] {
  if (layout.marginLeft <= 0) return [...lines];
  const prefix = " ".repeat(layout.marginLeft);
  return lines.map((line) => (line ? `${prefix}${line}` : ""));
}

export const loungeMarkdownTheme: MarkdownTheme = {
  heading: (text) => ui.accent(text),
  link: (text) => ui.info(text),
  linkUrl: (text) => ui.muted(text),
  code: (text) => ui.code(text),
  codeBlock: (text) => ui.body(text),
  codeBlockBorder: (text) => ui.dim(text),
  quote: (text) => ui.muted(text),
  quoteBorder: (text) => ui.accentSoft(text),
  hr: (text) => ui.dim(text),
  listBullet: (text) => ui.accentSoft(text),
  bold: (text) => ui.bold(text),
  italic: (text) => ui.italic(text),
  strikethrough: (text) => ui.strike(text),
  underline: (text) => ui.underline(text),
  codeBlockIndent: "  ",
};

/** Render Markdown text wrapped cleanly to `width` columns using Lounge's unified palette. */
export function renderMarkdownLines(source: string, width: number): string[] {
  const clean = sanitizeDisplay(source);
  if (!clean.trim()) return [];
  const md = new Markdown(clean, 0, 0, loungeMarkdownTheme);
  return [...md.render(Math.max(8, width))];
}
