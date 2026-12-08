import { matchesKey, truncateToWidth } from "@earendil-works/pi-tui";
import type { CuckooNotice, CuckooPreferences } from "./task-protocol.ts";

const REASONS: Record<CuckooNotice["reason"], string> = {
  turnEnded: "回复已就绪",
  failure: "回复失败",
  approval: "需要审批",
  question: "等待回答",
  rateLimit: "触发速率限制",
  contextExhausted: "上下文已用尽",
  unclassified: "需要关注",
};
const PAGE_SIZE = 3;

export class TerminalCuckoo {
  #notices: CuckooNotice[] = [];
  #groups: CuckooNotice[][] = [];
  #visited = new Set<string>();
  #index = 0;
  preferences: CuckooPreferences = { muted: true, reducedMotion: false, visible: true };

  get count(): number { return this.#notices.length; }
  get selected(): CuckooNotice | undefined { return this.#groups[this.#index]?.[0]; }

  update(notices: CuckooNotice[]): boolean {
    const retained = new Set(notices.map(({ id }) => id));
    for (const id of this.#visited) if (!retained.has(id)) this.#visited.delete(id);
    const next = notices.filter(({ id }) => !this.#visited.has(id));
    if (this.#notices.length === next.length && this.#notices.every((notice, index) => notice.id === next[index].id)) {
      return false;
    }
    this.#setNotices(next);
    return true;
  }

  handleNavigation(data: string): boolean {
    const lower = data.length === 1 ? data.toLowerCase() : "";
    if (matchesKey(data, "up") || lower === "k") this.#move(-1);
    else if (matchesKey(data, "down") || lower === "j") this.#move(1);
    else if (matchesKey(data, "left")) this.#turnPage(-1);
    else if (matchesKey(data, "right")) this.#turnPage(1);
    else return false;
    return true;
  }

  #move(offset: number): void {
    if (!this.#groups.length) return;
    const start = this.#page * PAGE_SIZE;
    this.#index = Math.max(start, Math.min(this.#groups.length - 1, start + PAGE_SIZE - 1, this.#index + offset));
  }

  #turnPage(offset: number): void {
    const pages = Math.ceil(this.#groups.length / PAGE_SIZE);
    const page = Math.max(0, Math.min(pages - 1, this.#page + offset));
    if (page !== this.#page) this.#index = page * PAGE_SIZE;
  }

  get #page(): number { return Math.floor(this.#index / PAGE_SIZE); }

  visit(id: string): void {
    this.#visited.add(id);
    this.#setNotices(this.#notices.filter((notice) => notice.id !== id));
  }

  #setNotices(next: CuckooNotice[]): void {
    const key = ({ locator }: CuckooNotice) => JSON.stringify([locator.taskId, locator.repositoryId, locator.sessionId]);
    const previous = this.selected;
    const groups = new Map<string, CuckooNotice[]>();
    for (const notice of next) {
      const id = key(notice);
      const group = groups.get(id) ?? [];
      group.push(notice);
      groups.set(id, group);
    }
    this.#notices = next;
    this.#groups = [...groups.values()];
    const retained = previous ? [...groups.keys()].indexOf(key(previous)) : -1;
    this.#index = retained >= 0 ? retained : Math.max(0, Math.min(this.#index, this.#groups.length - 1));
  }

  compact(): string {
    if (!this.preferences.visible) return "";
    return this.count ? `🔔 Cuckoo ${this.count}` : "Cuckoo 0";
  }

  render(width: number): string[] {
    if (!this.count) return ["暂无待处理提醒"];
    const pages = Math.ceil(this.#groups.length / PAGE_SIZE);
    const start = this.#page * PAGE_SIZE;
    return [
      ...(pages > 1 ? [`第 ${this.#page + 1}/${pages} 页`] : []),
      ...this.#groups.slice(start, start + PAGE_SIZE).map(([notice, ...rest], index) => {
        const label = notice!.label.replace(/[\u0000-\u001f\u007f-\u009f]/g, "�");
        const reason = REASONS[notice!.reason];
        const count = rest.length ? ` ×${rest.length + 1}` : "";
        return `${start + index === this.#index ? "›" : " "} ${reason}${count} · ${label}`;
      }),
    ].map((line) => truncateToWidth(line, width));
  }
}
