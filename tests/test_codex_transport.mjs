import { spawn } from "node:child_process";
import { PassThrough } from "node:stream";
import assert from "node:assert/strict";
import test from "node:test";
import { verifyCodexThread } from "../runtime/codex/thread.ts";
import { runCodexTurn } from "../runtime/codex/turn.ts";
import { CodexTransport } from "../runtime/codex/transport.ts";

function fixture(t) {
  const child = spawn(process.execPath, ["-e", "process.stdin.on('data', chunk => process.stdout.write(chunk))"]);
  const bootstrapped = { stdin: new PassThrough(), stdout: new PassThrough(), stderr: child.stderr,
    once: child.once.bind(child), kill: child.kill.bind(child) };
  const transport = new CodexTransport(bootstrapped);
  const outbound = [];
  bootstrapped.stdin.on("data", (chunk) => outbound.push(JSON.parse(chunk)));
  const wire = (value) => bootstrapped.stdout.write(Buffer.from(JSON.stringify(value) + "\n"));
  t.after(() => child.kill());
  return { child, transport, wire, outbound, stdout: bootstrapped.stdout };
}

test("accepts split UTF-8, dispatches server requests by original ID and binds replies before later notifications", async (t) => {
  const { transport, outbound, wire, stdout } = fixture(t);
  const observed = [];
  const unsubscribe = transport.subscribeNotifications((method, params) => observed.push([method, params]));
  transport.onServerRequest((method, id, params) => transport.respond(id, { method, params }));
  const reply = transport.request("turn/start", {}, {
    onReply: (value) => observed.push(["reply", value]),
  });
  const id = outbound[0].id;
  const frame = Buffer.from(JSON.stringify({ id, result: { id: "a" } }) + "\n"
    + JSON.stringify({ method: "delta", params: { text: "中" } }) + "\n");
  const split = frame.indexOf(Buffer.from("中")) + 1;
  stdout.write(frame.subarray(0, split));
  stdout.write(frame.subarray(split));
  unsubscribe();
  wire({ method: "delta", params: { text: "unsubscribed" } });
  wire({ id: "1", method: "first", params: {} });
  wire({ id: 1, method: "second", params: {} });
  assert.deepEqual(await reply, { id: "a" });
  assert.deepEqual(observed, [["reply", { id: "a" }], ["delta", { text: "中" }]]);
  assert.deepEqual(outbound.slice(1).map((value) => value.id), ["1", 1]);
});

test("times out, ignores late replies, then rejects pending requests when the child disconnects", async (t) => {
  const { transport, child, outbound, wire } = fixture(t);
  const timed = transport.request("turn/start", {}, { timeout: 20 });
  await assert.rejects(timed, /timed out/);
  wire({ id: outbound[0].id, result: { late: true } });
  const waiting = transport.request("thread/read", {});
  const check = assert.rejects(waiting, /disconnected/);
  child.kill();
  await check;
  await transport.closed;
});

test("attributes early native notifications and late notices to the exact acknowledged turn", async (t) => {
  const { transport, outbound, wire } = fixture(t);
  const observed = [];
  const result = runCodexTurn(transport, "thread-a", "intent", "change file", (event) => observed.push(event));
  const delta = (threadId, turnId, delta) =>
    wire({ method: "item/agentMessage/delta", params: { threadId, turnId, itemId: "message", delta } });
  const turn = (method, threadId, id, status) =>
    wire({ method, params: { threadId, turn: { id, status } } });
  turn("turn/started", "thread-a", "current", "inProgress");
  delta("thread-a", "current", "early ");
  delta("thread-a", "old", "discard");
  wire({ id: outbound[0].id, result: { turn: { id: "current", status: "inProgress" } } });
  delta("thread-b", "current", "discard");
  delta("thread-a", "current", "text");
  turn("turn/completed", "thread-a", "old", "failed");
  wire({ method: "item/completed", params: { threadId: "thread-a", turnId: "current",
    item: { id: "message", type: "agentMessage", text: "authoritative text" } } });
  turn("turn/completed", "thread-a", "current", "completed");
  assert.equal((await result).state, "completed");
  assert.deepEqual(observed, [
    { type: "turn", turnId: "current", status: "inProgress" },
    { type: "output", text: "early ", replace: false },
    { type: "output", text: "text", replace: false },
    { type: "output", text: "authoritative text", replace: true },
    { type: "turn", turnId: "current", status: "completed" },
  ]);
});

test("keeps an acknowledged turn outcome unknown after connection loss and distinguishes an explicit failure", async (t) => {
  const first = fixture(t);
  const reading = runCodexTurn(first.transport, "thread-a", "intent", "request", () => {});
  first.wire({ id: first.outbound[0].id, result: { turn: { id: "active", status: "inProgress" } } });
  first.child.kill();
  assert.equal((await reading).state, "unknown");

  const second = fixture(t);
  const checking = runCodexTurn(second.transport, "thread-a", "intent", "request", () => {});
  second.wire({ id: second.outbound[0].id, error: { code: -32602, message: "Invalid params" } });
  assert.equal((await checking).state, "failed");
});

test("accepts the declared native scope and rejects cwd, temp root and profile drift", () => {
  const expected = { cwd: "/worktree", profile: "lounge_scope", write: true,
    codexHome: "/native-state", connectionId: "connection", pid: 123 };
  const result = {
    cwd: "/worktree", runtimeWorkspaceRoots: ["/worktree"], approvalPolicy: "never", approvalsReviewer: "user",
    model: "fixture", modelProvider: "offline",
    activePermissionProfile: { id: "lounge_scope", extends: null },
    sandbox: { type: "workspaceWrite", writableRoots: [], excludeTmpdirEnvVar: true, excludeSlashTmp: true, networkAccess: false },
    thread: { id: "thread", sessionId: "session", cwd: "/worktree", cliVersion: "0.172.0", ephemeral: false,
      parentThreadId: null, modelProvider: "offline",
      environments: [{ environmentId: "local", cwd: "/worktree", runtimeWorkspaceRoots: ["/worktree"] }] },
  };
  assert.equal(verifyCodexThread(result, expected).threadId, "thread");
  assert.throws(() => verifyCodexThread({ ...result, cwd: "/elsewhere" }, expected), /did not confirm/);
  assert.throws(() => verifyCodexThread({ ...result, sandbox: { ...result.sandbox, excludeSlashTmp: false } }, expected), /did not confirm/);
  assert.throws(() => verifyCodexThread({ ...result, activePermissionProfile: { id: ":workspace", extends: null } }, expected), /did not confirm/);
});

test("reports terminal notification received before turn/start acknowledgement", async (t) => {
  const { transport, outbound, wire } = fixture(t);
  const states = [];
  const reading = runCodexTurn(transport, "thread-a", "intent", "request", (value) => states.push(value));
  wire({ method: "turn/completed", params: { threadId: "thread-a", turn: { id: "current", status: "completed" } } });
  wire({ id: outbound[0].id, result: { turn: { id: "current", status: "inProgress" } } });
  assert.equal((await reading).state, "completed");
  assert.deepEqual(states.map((value) => value.status), ["inProgress", "completed"]);
});
