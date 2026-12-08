import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { execFileSync } from "node:child_process";

const EVALS_DIR = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(EVALS_DIR, "..");
const read = (rel) => fs.readFileSync(path.join(REPO_ROOT, rel), "utf8");

const tSuites = JSON.parse(fs.readFileSync(path.join(EVALS_DIR, "fixtures/t1-t5-regressions.json"), "utf8"));

test("Eval suite fixture defines all T1-T5 regression gates", () => {
  assert.deepEqual(tSuites.suites.map((s) => s.id), ["T1", "T2", "T3", "T4", "T5"]);
});

test("[T1] ADR-0004 human approval guard and fork reset remain enforced", () => {
  const daemon = read("runtime/task-daemon.ts");
  assert.match(daemon, /shouldAutoApprove:\s*\(\)\s*=>\s*false/);
  assert.match(daemon, /case "task\.auto-approve":[\s\S]*if \(enabled\)[\s\S]*throw new TaskError\(4,/);
  const store = read("runtime/task-store.ts");
  assert.match(store, /INSERT INTO task\(id, project, created_at, auto_approve_sandbox, custom_title\) VALUES \(\?, \?, \?, 0, \?\)/);
});

test("[T2] License fail-closed audit: zero restricted upstreams & Tier-0 skill safety", () => {
  const lockRaw = read("runtime/package-lock.json").toLowerCase();
  for (const banned of ["mcp_agent_mail", "oh-my-openagent", "oh-my-opencode", "basic-memory", "agpl"]) {
    assert.equal(lockRaw.includes(banned), false, `Restricted upstream token leaked into package-lock: ${banned}`);
  }
  const rootLicense = read("LICENSE");
  assert.match(rootLicense, /MIT License/);
  assert.match(rootLicense, /Copyright \(c\) 2026 CheeseFox/);
  const notices = read("docs/third-party.md");
  assert.match(notices, /MIT/);
  assert.equal(notices.includes("LicenseRef-Agent-Lounge-Unspecified"), false);
  const sourceLock = JSON.parse(read("docs/research/upstream-audit/source-lock.json"));
  assert.ok(Object.keys(sourceLock.upstreamAuditCache).length >= 30);
  assert.ok(Object.keys(sourceLock.openSourcePortalSources).length >= 12);
});

test("[T3] Orchestration result.read not_ready and result.publish result_id contract", () => {
  const orchestration = read("runtime/orchestration.ts");
  assert.match(orchestration, /status:\s*"not_ready",\s*ready:\s*false/);
  assert.match(orchestration, /new Set\(normalizedIds\)\.size > 1[\s\S]*throw new TaskError\(4,/);
  const taskToolExec = read("runtime/task-tool-executor.ts");
  assert.match(taskToolExec, /result_id:\s*opt\(str\(\)\)/);
});

test("[T4] External CLI version freedom (RC-11) & evals/ excluded from Product Manifest", async () => {
  for (const rel of [
    "runtime/codex/types.ts",
    "runtime/codex/thread.ts",
    "runtime/codex/history.ts",
    "runtime/dispatch-codex.ts",
    "lounge/managed_terminal.py",
  ]) {
    const body = read(rel);
    assert.equal(body.includes("0.172.0"), false, `Forbidden pinned external CLI version left in ${rel}`);
  }
  const contracts = read("lounge/contracts.py");
  assert.equal(contracts.includes("evals/"), false, "evals/ must never enter Product Manifest contracts");

  // Exercise real capability probe with non-semver custom --version string on fake executable
  const tmpDir = fs.mkdtempSync(path.join(REPO_ROOT, ".scratch", "eval-cli-probe-"));
  try {
    const fakeCodex = path.join(tmpDir, "codex");
    fs.writeFileSync(
      fakeCodex,
      `#!/bin/sh
if [ "$1" = "--version" ]; then echo "codex-custom-experimental-build"; exit 0; fi
if [ "$1" = "--help" ]; then echo "Usage: codex --sandbox workspace-write --disable feat --config k=v features"; exit 0; fi
if [ "$1" = "app-server" ] && [ "$2" = "--help" ]; then echo "Usage: codex app-server --listen stdio:// -c key=val"; exit 0; fi
if [ "$1" = "features" ] && [ "$2" = "list" ]; then echo "multi_agent_v2 stable true"; exit 0; fi
exit 0
`,
      { mode: 0o755 }
    );
    const pyOut = execFileSync(
      "python3",
      [
        "-c",
        "import json; from lounge.cli_capabilities import probe_cli_version, probe_codex_managed_terminal; "
        + `v, err = probe_cli_version(${JSON.stringify(fakeCodex)}); `
        + `caps = probe_codex_managed_terminal(${JSON.stringify(fakeCodex)}); `
        + "print(json.dumps({'version': v, 'err': err, 'supportsSandbox': caps.supports_sandbox, 'disableFeatures': list(caps.disable_features)}))",
      ],
      { cwd: REPO_ROOT, encoding: "utf8" }
    );
    const probed = JSON.parse(pyOut);
    assert.equal(probed.version, "codex-custom-experimental-build");
    assert.equal(probed.err, null);
    assert.equal(probed.supportsSandbox, true);
    assert.deepEqual(probed.disableFeatures, ["multi_agent_v2"]);
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test("[T5] Home direct_project_edit Change Plan routing & updated task-tools skill", () => {
  const homeSetup = read("lounge/home_setup.py");
  assert.match(homeSetup, /operations\.preview\(intent, changes/);
  assert.match(homeSetup, /operations\.apply\(intent, plan\["digest"\]\)/);
  assert.doesNotMatch(homeSetup, /def direct_project_edit[\s\S]*write_file\(checked_path/);

  const skill = read("skills/local/task-tools/SKILL.md");
  assert.equal(skill.includes("F11"), false, "Stale F11 shortcut found in skills/local/task-tools/SKILL.md");
  assert.match(skill, /result_id/);
  assert.match(skill, /\/tools/);
});
