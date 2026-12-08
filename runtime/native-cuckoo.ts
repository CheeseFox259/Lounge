import { execFile } from "node:child_process";
import { unlink, writeFile } from "node:fs/promises";
import { promisify } from "node:util";
import { matchesKey, ProcessTerminal, Text, TuiAltScreen } from "@earendil-works/pi-tui";
import { call } from "./task-rpc.ts";
import { TerminalCuckoo } from "./terminal-cuckoo.ts";
import type { CuckooPreferences } from "./task-protocol.ts";

const [socket, visitPath, client, tmux, ...tmuxArgs] = process.argv.slice(2);
const inWorkspace = tmux === undefined && (client === "workspace" || client === "read-only");
const readOnly = inWorkspace && client === "read-only";
if (!socket || !visitPath || !client || (!tmux && !inWorkspace)) throw new Error("无效的 Cuckoo 终端绑定");
const exec = promisify(execFile);
const cuckoo = new TerminalCuckoo();
const footer = new Text("", 0, 0);
let settings = false;
let busy = false;
let error = "";
const tui = new TuiAltScreen(new ProcessTerminal());

function render(): void {
  const { muted, reducedMotion, visible } = cuckoo.preferences;
  footer.setText(error || (settings
    ? `M 静音 ${muted ? "开" : "关"} · A 减动效 ${reducedMotion ? "开" : "关"} · V 角标 ${visible ? "开" : "关"} · Esc 返回`
    : `↑↓/jk · ←→ · Enter 打开 · ${inWorkspace ? "" : "G 回城 · "}${readOnly ? "" : "X 忽略 · S 设置 · "}Esc`));
  tui.requestRender();
}

async function refresh(): Promise<void> {
  const { notices, preferences } = await call(socket!, "notices");
  cuckoo.preferences = preferences;
  cuckoo.update(notices);
}

async function operate(run: () => Promise<void>): Promise<void> {
  if (busy) return;
  busy = true;
  error = "";
  try {
    await run();
  } catch {
    error = "无法处理提醒，请重试";
  } finally {
    busy = false;
    render();
  }
}

function exit(): void {
  tui.stop();
  process.exit(0);
}

async function leave(openNotice: boolean): Promise<void> {
  const notice = cuckoo.selected;
  if (openNotice && !notice) return;
  const route = openNotice && notice ? { id: notice.id, taskId: notice.locator.taskId } : { returnToTask: true };
  await writeFile(visitPath!, JSON.stringify(route), { flag: "wx", mode: 0o600 });
  try {
    if (tmux) await exec(tmux, [...tmuxArgs, "detach-client", "-t", client!], { timeout: 4000 });
  } catch (failure) {
    await unlink(visitPath!);
    throw failure;
  }
  exit();
}

const body = {
  invalidate() {},
  render: (width: number) => [`Cuckoo · Agent Lounge · ${cuckoo.count} 条`, ...cuckoo.render(width)],
  handleInput(data: string): void {
    if (matchesKey(data, "escape")) {
      if (!settings) exit();
      settings = false;
    } else if (settings) {
      const preference = new Map<string, keyof CuckooPreferences>([["m", "muted"], ["a", "reducedMotion"], ["v", "visible"]]).get(data.toLowerCase());
      if (preference) void operate(async () => {
        cuckoo.preferences = await call(socket!, "cuckoo.preferences", { [preference]: !cuckoo.preferences[preference] });
      });
    } else if (data.toLowerCase() === "g" && !inWorkspace) void operate(() => leave(false));
    else if (data.toLowerCase() === "s" && !readOnly) settings = true;
    else if (matchesKey(data, "enter")) void operate(() => leave(true));
    else if (!cuckoo.handleNavigation(data) && data.toLowerCase() === "x" && !readOnly) {
      const notice = cuckoo.selected;
      if (notice) void operate(async () => {
        const { dismissed } = await call(socket!, "cuckoo.dismiss", { taskId: notice.locator.taskId, noticeId: notice.id });
        if (dismissed) cuckoo.visit(notice.id);
      });
    }
    render();
  },
};
tui.addChild(body);
tui.addChild(footer);
tui.setFocus(body);
tui.start();
void operate(refresh);
setInterval(() => {
  if (!busy) void refresh().then(render, () => {});
}, 1000).unref();
