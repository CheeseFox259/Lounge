import { readFileSync } from "node:fs";
import { gunzipSync } from "node:zlib";
import { truncateToWidth } from "@earendil-works/pi-tui";
import type { CuckooNotice } from "./task-protocol.ts";

const REASONS: Record<CuckooNotice["reason"], string> = {
  turnEnded: "Reply ready",
  failure: "Reply failed",
  approval: "Approval requested",
  question: "Question",
  rateLimit: "Rate limit",
  contextExhausted: "Context exhausted",
  unclassified: "Needs attention",
};
const RESET = "\x1b[0m";
type Sprite = { width: number; rows: number; fps: number; frames: string[][] };

function loadSprite(): Sprite {
  const source = new URL("assets/cuckoo/cream-square-idle.rgba.gz", import.meta.url);
  const bytes = gunzipSync(readFileSync(source));
  const [version, width, height, fps] = bytes;
  const frameBytes = width * height * 4;
  if (version !== 1 || !width || !height || height % 2 || !fps || bytes.length <= 4 ||
      (bytes.length - 4) % frameBytes) {
    throw new Error("Invalid Cuckoo frame data");
  }
  const color = (offset: number) => bytes[offset + 3] > 102
    ? `${bytes[offset]};${bytes[offset + 1]};${bytes[offset + 2]}` : undefined;
  const frames: string[][] = [];
  for (let start = 4; start < bytes.length; start += frameBytes) {
    const lines: string[] = [];
    for (let y = 0; y < height; y += 2) {
      let line = "";
      for (let x = 0; x < width; x++) {
        const offset = start + (y * width + x) * 4;
        const top = color(offset);
        const bottom = color(offset + width * 4);
        if (top && bottom) line += `\x1b[38;2;${top};48;2;${bottom}m▀${RESET}`;
        else if (top) line += `\x1b[38;2;${top}m▀${RESET}`;
        else if (bottom) line += `\x1b[38;2;${bottom}m▄${RESET}`;
        else line += " ";
      }
      lines.push(line);
    }
    frames.push(lines);
  }
  return { width, rows: height / 2, fps, frames };
}

export class TerminalCuckoo {
  #notices: CuckooNotice[] = [];
  #visited = new Set<string>();
  #index = 0;
  #sprite: Sprite | undefined;
  #loaded = false;

  get count(): number { return this.#notices.length; }
  get selected(): CuckooNotice | undefined { return this.#notices[this.#index]; }

  update(notices: CuckooNotice[]): boolean {
    const retained = new Set(notices.map(({ id }) => id));
    for (const id of this.#visited) if (!retained.has(id)) this.#visited.delete(id);
    const next = notices.filter(({ id }) => !this.#visited.has(id));
    if (this.#notices.length === next.length && this.#notices.every((notice, index) => notice.id === next[index].id)) {
      return false;
    }
    const selectedId = this.selected?.id;
    this.#notices = next;
    const retainedIndex = next.findIndex(({ id }) => id === selectedId);
    this.#index = retainedIndex === -1 ? 0 : retainedIndex;
    return true;
  }

  move(offset: number): void {
    this.#index = Math.max(0, Math.min(this.#notices.length - 1, this.#index + offset));
  }

  visit(id: string): void {
    this.#visited.add(id);
    this.#notices = this.#notices.filter((notice) => notice.id !== id);
    this.move(0);
  }

  animates(width: number, height: number): boolean {
    return this.#sprite !== undefined && width >= this.#sprite.width + 10 && height >= this.#sprite.rows + 6;
  }

  render(width: number, height: number): string[] {
    if (!this.#loaded) {
      this.#loaded = true;
      if (process.env.TERM !== "dumb" && process.env.NO_COLOR === undefined) {
        this.#sprite = loadSprite();
      }
    }
    const notice = this.selected;
    const text = notice ? [
      notice.label.replace(/[\u0000-\u001f\u007f-\u009f]/g, "�"),
      `${REASONS[notice.reason]} · ${this.#index + 1}/${this.count}`,
    ] : ["No reminders"];
    const lines = text.map((line) => truncateToWidth(line, width));
    const sprite = this.#sprite;
    if (!sprite || !this.animates(width, height)) return lines;
    const index = Math.floor(performance.now() * sprite.fps / 1_000) % sprite.frames.length;
    return [...lines, "", ...sprite.frames[index]];
  }
}
