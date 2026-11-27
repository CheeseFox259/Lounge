import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { copyFileSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, realpathSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { test } from 'node:test';
import { pathToFileURL } from 'node:url';

const root = resolve(import.meta.dirname, '..');
const fixtureRoot = process.env.WARDROBE_TEST_ROOT && resolve(process.env.WARDROBE_TEST_ROOT);
const presetRoot = process.env.LOUNGE_PRESET_TEST_ROOT || root;
const read = path => JSON.parse(readFileSync(path, 'utf8'));
const raw = path => readFileSync(path, 'utf8');

test('a Harness without native recovery produces a task environment record', () => {
  const record = JSON.parse(execFileSync(process.execPath, [join(root, 'tools/preset-recovery.mjs'), 'record-task',
    '--harness', 'kimi', '--task', 'lounge-12', '--preset', 'agent-lounge/reviewer', '--revision', '1.0.0',
  ], { encoding: 'utf8' }));
  assert.equal(record.nativeRecovery, false);
  assert.equal(record.status, 'TASK_ENVIRONMENT_ONLY');
  assert.equal(record.taskId, 'lounge-12');
  assert.equal(record.presetId, 'agent-lounge/reviewer');
  assert.equal(record.revision, '1.0.0');
});

test('Lounge restores the bound Pi revision after the startup default changes', { skip: !fixtureRoot }, async context => {
  const { createFixtureHarness } = await import(pathToFileURL(join(fixtureRoot, 'fixtures/index.mjs')));
  const evidenceDir = mkdtempSync(join(tmpdir(), 'lounge-recovery-evidence-'));
  context.after(() => rmSync(evidenceDir, { recursive: true, force: true }));
  const harness = await createFixtureHarness({ label: 'lounge-preset-recovery', evidenceDir });
  try {
    const manager = join(fixtureRoot, 'packages/wardrobe');
    const agent = harness.agentPath('primary');
    const extraEnv = { WARDROBE_REGISTRY: `${harness.server.origin}/npm/` };
    const launchEnv = harness.sandbox.childEnv({ agentDir: agent, extra: extraEnv });
    const args = ['--agent-dir', agent, '--wardrobe-dir', manager, '--pi', harness.runtime.cliPath];
    const lounge = (command, ...rest) => harness.sandbox.runner.run(process.execPath, [
      join(root, 'tools/preset-recovery.mjs'), command, ...args, ...rest,
    ], { cwd: harness.sandbox.project, env: launchEnv });
    const preset = (...parameters) => JSON.parse(execFileSync('python3', [
      '-B', join(presetRoot, 'tools/presets.py'), ...parameters,
    ], { encoding: 'utf8', env: launchEnv }));
    const install = async (session, definition, output) => {
      preset('prepare-pi', definition, output, '--reviewed', preset('review', definition).digest);
      await session.command(`wardrobe import ${JSON.stringify(output)} --yes`);
      const result = (await session.readCustomEntries('wardrobe.native-result')).at(-1)?.data;
      assert.equal(result?.ok, true, JSON.stringify(result));
      return result.profile;
    };
    const provider = join(harness.sandbox.project, '.pi/extensions/provider.ts');
    mkdirSync(dirname(provider), { recursive: true });
    copyFileSync(process.env.LOUNGE_PI_TEST_PROVIDER || join(root, 'tests/fixtures/pi-offline-pdf.ts'), provider);
    writeFileSync(join(dirname(provider), 'binding-probe.ts'), `export default function (pi) {
      pi.registerCommand('fixture-directory-binding', { description: 'Use the fixture directory as a command',
        handler: async (_, ctx) => { process.env.WARDROBE_DEVICE_FIXTURE_COMMAND = ctx.cwd; } });
    }`);
    const skill = join(harness.sandbox.project, '.pi/skills/project-fixture/SKILL.md');
    mkdirSync(dirname(skill), { recursive: true });
    writeFileSync(skill, '---\nname: project-fixture\ndescription: Project fixture summary for the model.\n---\n\nFixture body.\n');
    const { ProjectTrustStore } = await import(pathToFileURL(join(dirname(harness.runtime.cliPath), 'core/trust-manager.js')));
    new ProjectTrustStore(agent).set(harness.sandbox.project, true);
    const piArgs = ['--offline', '--model', 'lounge-fixture/offline', '-p'];
    const turn = text => harness.pi.runOk('primary', [...piArgs,
      '--session-dir', harness.sandbox.sessions, text], { extraEnv });
    const request = result => {
      const line = result.stderr.split('\n').find(line => line.startsWith('LOUNGE_FIXTURE '));
      assert.ok(line, result.stderr);
      return JSON.parse(line.slice('LOUNGE_FIXTURE '.length));
    };
    const tools = result => {
      const capture = request(result);
      const names = capture.tools.map(({ name }) => name);
      assert.deepEqual(capture.active, names);
      return names;
    };

    await harness.pi.runOk('primary', ['install', manager]);
    const originalDefinition = join(harness.sandbox.work, 'original.json');
    const updatedDefinition = join(harness.sandbox.work, 'updated.json');
    const bindingTool = join(harness.sandbox.work, 'private-fixture-tool');
    writeFileSync(bindingTool, '#!/bin/sh\nexit 0\n', { mode: 0o700 });
    const reviewer = read(join(presetRoot, 'presets/reviewer.json'));
    writeFileSync(originalDefinition, JSON.stringify({ ...reviewer,
      deviceRequirements: [{ id: 'fixture-command', purpose: 'A required test command', required: true, kind: 'command' }],
    }));
    writeFileSync(updatedDefinition, JSON.stringify({ ...reviewer, version: '1.0.1', capabilities: ['code.read'] }));
    const shell = await harness.pi.rpc('primary', { extraEnv });
    let minimal, first, second;
    try {
      await shell.command('wardrobe adopt --yes');
      minimal = await install(shell, join(presetRoot, 'presets/minimal-coding.json'), join(harness.sandbox.work, 'minimal'));
      first = await install(shell, originalDefinition, join(harness.sandbox.work, 'first'));
      await shell.command(`wardrobe bind ${first.id} fixture-command ${JSON.stringify(bindingTool)}`);
      second = await install(shell, updatedDefinition, join(harness.sandbox.work, 'second'));
      await shell.command(`wardrobe default ${minimal.id}`);
    } finally { await shell.close(); }
    const plainTurn = await harness.pi.runOk('primary', ['--no-session', ...piArgs, 'Check Minimal Coding.'], { extraEnv });
    assert.deepEqual(tools(plainTurn), ['read', 'edit', 'write', 'bash']);
    assert.doesNotMatch(request(plainTurn).systemPrompt, /Project fixture summary|<available_skills>/);
    execFileSync('python3', ['-B', '-c',
      'from pathlib import Path; import sys; from fixture_pdf import make_pdf; make_pdf(Path(sys.argv[1]), sys.argv[2])',
      join(harness.sandbox.project, 'sample.pdf'), 'Lounge PDF from Minimal Coding',
    ], { cwd: join(root, 'tests'), env: launchEnv });
    const pdfTurn = await harness.pi.runOk('primary', ['--no-session', '--no-extensions', '--no-mcp',
      '--tools', 'read,lounge_pdf_text', '-e', provider, '-e', join(root, 'harnesses/pi/pdf-text.ts'),
      ...piArgs, '--mode', 'json', 'Read sample.pdf.',
    ], { extraEnv });
    assert.deepEqual(tools(pdfTurn), ['read', 'lounge_pdf_text']);
    const extracted = pdfTurn.stdout.split('\n').filter(Boolean).map(JSON.parse)
      .find(event => event.type === 'tool_execution_end' && event.toolName === 'lounge_pdf_text');
    assert.equal(extracted?.isError, false);
    assert.match(JSON.stringify(extracted.result), /Lounge PDF from Minimal Coding/);
    const afterPdf = await harness.pi.runOk('primary', ['--no-session', ...piArgs, 'Check the retained default.'], { extraEnv });
    assert.deepEqual(tools(afterPdf), ['read', 'edit', 'write', 'bash']);
    const firstDefault = await harness.pi.rpc('primary', { extraEnv });
    try { await firstDefault.command(`wardrobe default ${first.id}`); }
    finally { await firstDefault.close(); }
    assert.notEqual(first.id, second.id);
    assert.equal(first.presetKey, second.presetKey);
    const originalTurn = await turn('Original full Reviewer turn.');
    const originalTools = tools(originalTurn);
    assert.deepEqual(originalTools, ['read', 'grep', 'find', 'ls']);
    assert.match(request(originalTurn).systemPrompt, /Project fixture summary for the model/);
    const inspectionShell = await harness.pi.rpc('primary', { extraArgs: ['--model', 'lounge-fixture/offline'], extraEnv });
    try {
      inspectionShell.agentDir = first.agentDir;
      const environment = async () => {
        await inspectionShell.command('lounge-environment');
        return (await inspectionShell.readCustomEntries('lounge.environment')).at(-1)?.data;
      };
      const report = await environment();
      assert.equal(report.harness.name, 'Pi');
      assert.equal(report.harness.frontend, 'rpc');
      assert.equal(report.runtime.pi, harness.runtime.version);
      assert.match(report.runtime.node, /^v\d+\.\d+\.\d+/);
      assert.equal(report.project.cwd, realpathSync(harness.sandbox.project));
      assert.equal(report.project.root, null);
      assert.equal(report.model, 'lounge-fixture/offline');
      assert.equal(report.preset.definition.purpose, reviewer.purpose);
      assert.equal(report.preset.revision, first.id);
      assert.equal(report.preset.revisionPolicy, 'exact');
      assert.equal(report.preset.selectionMode, 'unknown');
      assert.equal(report.preset.sessionRevision, first.id);
      assert.deepEqual(report.verification, { state: 'unknown', receipt: null });
      assert.equal(report.permissions.projectTrusted, true);
      assert.equal(report.permissions.presetScope.write, 'none');
      const reviewerTools = report.resources.flatMap(({ tools }) => tools);
      assert.deepEqual(reviewerTools.filter(({ active }) => active).map(({ name }) => name), originalTools);
      assert.ok(reviewerTools.every(({ registered, visible }) => registered && visible === 'unknown'));
      assert.ok(reviewerTools.every(({ called }) => typeof called === 'boolean'));
      assert.deepEqual(report.deviceRequirements, [
        { id: 'fixture-command', required: true, state: 'available', boundAtLaunch: true },
      ]);
      assert.ok(!JSON.stringify(report).includes(bindingTool));

      const response = await inspectionShell.request('prompt', { message: 'Observe model-visible tools.' });
      assert.equal(response.success, true);
      const afterPrompt = await environment();
      assert.deepEqual(afterPrompt.toolVisibility, { source: 'pi-context_with_system', model: 'lounge-fixture/offline' });
      assert.deepEqual(afterPrompt.resources.flatMap(({ tools }) => tools).filter(({ visible }) => visible)
        .map(({ name }) => name), tools(inspectionShell));

      const nativeCommand = async command => {
        await inspectionShell.command(`wardrobe ${command}`);
        const result = (await inspectionShell.readCustomEntries('wardrobe.native-result')).at(-1)?.data;
        assert.equal(result?.ok, true, JSON.stringify(result));
        return result;
      };
      await nativeCommand(`verify ${first.id}`);
      const verified = (await environment()).verification;
      assert.equal(verified.state, 'recorded');
      assert.equal(verified.receipt.source, 'wardrobe.verify');
      assert.equal(verified.receipt.revision, first.id);
      assert.ok(Date.parse(verified.receipt.at));
      await inspectionShell.command('fixture-directory-binding');
      assert.deepEqual((await environment()).deviceRequirements, [
        { id: 'fixture-command', required: true, state: 'missing', boundAtLaunch: true },
      ]);
      const current = await nativeCommand('create --name "From current"');
      const copied = await nativeCommand(`copy ${first.id} --name "Copy"`);
      const blank = await nativeCommand('create --blank --name "From blank"');
      const derived = await nativeCommand(`edit ${first.id}`);
      assert.deepEqual([current, copied, blank, derived].map(({ state }) => state), Array(4).fill('draft'));
      assert.equal(new Set([current, copied, blank, derived].map(({ draft }) => draft.presetId)).size, 4);
      assert.equal(derived.draft.parent, first.id);
      assert.equal(derived.draft.presetId, first.presetKey);
      assert.notEqual(copied.draft.presetId, first.presetKey);
      const saved = await nativeCommand(`save ${derived.draft.id} --yes`);
      assert.equal(saved.state, 'saved');
      assert.equal(saved.active, false);
      assert.equal(saved.profile.presetKey, first.presetKey);
      assert.equal(saved.profile.parent, first.id);
      assert.notEqual(saved.profile.id, first.id);
      const renamed = await nativeCommand(`rename ${first.id} "Local Reviewer"`);
      assert.equal(renamed.name, 'Local Reviewer');
      assert.equal(renamed.profile.presetKey, first.presetKey);
      assert.equal(read(join(agent, 'wardrobe', 'native.json')).default, first.id);
    } finally { await inspectionShell.close(); }
    const file = join(harness.sandbox.sessions, readdirSync(harness.sandbox.sessions).find(name => name.endsWith('.jsonl')));
    const oldTranscript = raw(file);
    const { id } = JSON.parse(oldTranscript.split('\n')[0]);
    const wardrobe = join(agent, 'wardrobe');
    const binding = join(wardrobe, 'sessions', id + '.json');
    const oldBinding = raw(binding);

    const nextShell = await harness.pi.rpc('primary', { extraEnv });
    try { await nextShell.command(`wardrobe default ${second.id}`); }
    finally { await nextShell.close(); }
    assert.deepEqual(tools(await turn('New reduced Reviewer turn.')), ['read']);

    const inspected = await lounge('inspect-pi', id);
    assert.equal(inspected.code, 0, inspected.stderr);
    const history = JSON.parse(inspected.stdout);
    assert.equal(history.status, 'READY');
    assert.equal(history.mode, 'exact');
    assert.equal(history.selectionMode, 'session-binding');
    assert.equal(history.project.cwd, realpathSync(harness.sandbox.project));
    assert.equal(history.project.root, 'unknown');
    assert.equal(history.project.worktree, 'unknown');
    assert.equal(history.verification.state, 'verified');
    assert.equal(history.verification.receipt.revision, first.id);
    assert.equal(history.preset.id, first.presetKey);
    assert.equal(history.revision, first.id);
    assert.equal(history.sessionId, id);
    assert.deepEqual(history.resources.tools, ['read', 'grep', 'find', 'ls']);
    assert.equal(history.runtime.verified.pi, harness.runtime.version);
    assert.deepEqual(history.deviceRequirements, [{ id: 'fixture-command', required: true, status: 'available' }]);
    assert.ok(!inspected.stdout.includes(bindingTool));
    assert.equal(raw(file), oldTranscript);
    assert.equal(raw(binding), oldBinding);

    const resumed = await lounge('resume-pi', id, '--', ...piArgs, 'Follow-up in the original conversation.');
    assert.equal(resumed.code, 0, resumed.stderr);
    assert.deepEqual(tools(resumed), originalTools);
    assert.ok(raw(file).startsWith(oldTranscript));
    assert.match(raw(file), /Follow-up in the original conversation\./);
    assert.equal(read(binding).profile, first.id);

    const resumedTranscript = raw(file);
    const overriding = await lounge('resume-pi', id, '--', '--extension', provider);
    assert.equal(overriding.code, 1, overriding.stderr);
    assert.match(overriding.stderr, /Unsupported Pi argument/);

    renameSync(bindingTool, bindingTool + '.removed');
    const missingRequirement = await lounge('inspect-pi', id);
    assert.equal(missingRequirement.code, 1, missingRequirement.stderr);
    assert.deepEqual(JSON.parse(missingRequirement.stdout).deviceRequirements, [
      { id: 'fixture-command', required: true, status: 'unavailable' },
    ]);
    assert.ok(!missingRequirement.stdout.includes(bindingTool));
    renameSync(bindingTool + '.removed', bindingTool);

    const cache = raw(first.cache);
    writeFileSync(first.cache, JSON.stringify({ ...JSON.parse(cache), pi: '0.0.0' }));
    const oldCache = raw(first.cache);
    const runtime = await lounge('inspect-pi', id);
    assert.equal(runtime.code, 1, runtime.stderr);
    assert.match(JSON.parse(runtime.stdout).diagnostic, /runtime differs/);
    assert.equal(raw(first.cache), oldCache);
    writeFileSync(first.cache, cache);

    const settings = join(first.agentDir, 'settings.json');
    const priorSettings = raw(settings);
    writeFileSync(settings, JSON.stringify({ ...JSON.parse(priorSettings), defaultTools: ['read'] }));
    const drift = await lounge('inspect-pi', id);
    assert.equal(drift.code, 1, drift.stderr);
    assert.deepEqual(JSON.parse(drift.stdout).actions.map(({ action }) => action), ['repair', 'safe-fork', 'cancel']);
    assert.equal(JSON.parse(drift.stdout).verification.state, 'stale');
    const forked = await lounge('fork-pi', id, '--', ...piArgs, 'A separate Pi conversation.');
    assert.equal(forked.code, 0, forked.stderr);
    const branch = JSON.parse(forked.stderr.split('\n')[0]);
    assert.equal(branch.status, 'FORKED');
    assert.equal(branch.parentSessionId, id);
    assert.notEqual(branch.sessionId, id);
    assert.equal(read(join(wardrobe, 'sessions', branch.sessionId + '.json')).profile, 'pi');
    assert.equal(read(binding).profile, first.id);
    assert.equal(raw(file), resumedTranscript);

    assert.deepEqual(JSON.parse(drift.stdout).actions[0].expectedTools, ['read', 'grep', 'find', 'ls']);
    writeFileSync(settings, priorSettings);
    writeFileSync(first.resources[0].path, '// Damaged local extension.\n');
    const damaged = await lounge('inspect-pi', id);
    assert.equal(damaged.code, 1, damaged.stdout || damaged.stderr);
    assert.equal(JSON.parse(damaged.stdout).actions[0].command, `/wardrobe repair ${first.id}`);
    const repairShell = await harness.pi.rpc('primary', { extraEnv });
    try {
      repairShell.agentDir = second.agentDir;
      await repairShell.command(`wardrobe repair ${first.id} --yes`);
      const result = (await repairShell.readCustomEntries('wardrobe.native-result')).at(-1)?.data;
      assert.equal(result?.state, 'repaired', JSON.stringify(result));
      assert.equal(result.profile.id, first.id);
    } finally { await repairShell.close(); }
    const repaired = await lounge('inspect-pi', id);
    assert.equal(repaired.code, 0, repaired.stderr || repaired.stdout);
    assert.equal(JSON.parse(repaired.stdout).revision, first.id);
    const resumedAfterRepair = await lounge('resume-pi', id, '--', ...piArgs, 'Continue after repairing the original revision.');
    assert.equal(resumedAfterRepair.code, 0, resumedAfterRepair.stderr);
    assert.deepEqual(tools(resumedAfterRepair), originalTools);
    assert.ok(raw(file).startsWith(resumedTranscript));
    const repairedTranscript = raw(file);

    const registry = join(wardrobe, 'native.json');
    const savedRegistry = raw(registry);
    const config = JSON.parse(savedRegistry);
    delete config.profiles[first.id];
    writeFileSync(registry, JSON.stringify(config));
    const unavailable = await lounge('inspect-pi', id);
    assert.equal(unavailable.code, 1, unavailable.stderr);
    assert.equal(JSON.parse(unavailable.stdout).revision, first.id);
    assert.match(JSON.parse(unavailable.stdout).diagnostic, /bound revision is missing/);
    writeFileSync(registry, savedRegistry);

    renameSync(binding, binding + '.removed');
    const refused = await lounge('resume-pi', file, '--', ...piArgs, 'Do not append this turn.');
    assert.equal(refused.code, 1, refused.stderr);
    assert.equal(JSON.parse(refused.stderr).status, 'TASK_ENVIRONMENT_ONLY');
    assert.equal(raw(file), repairedTranscript);
  } finally { await harness.dispose(); }
});

test('Home authoring selects an exact Wardrobe revision for a real custom-role turn', { skip: !fixtureRoot }, async context => {
  const { createFixtureHarness } = await import(pathToFileURL(join(fixtureRoot, 'fixtures/index.mjs')));
  const evidenceDir = mkdtempSync(join(tmpdir(), 'lounge-managed-preset-'));
  context.after(() => rmSync(evidenceDir, { recursive: true, force: true }));
  const harness = await createFixtureHarness({ label: 'lounge-managed-preset', evidenceDir });
  try {
    const manager = join(fixtureRoot, 'packages/wardrobe');
    const agent = harness.agentPath('primary');
    const home = join(harness.sandbox.work, 'lounge-home');
    const recipient = join(harness.sandbox.work, 'recipient');
    mkdirSync(home);
    mkdirSync(recipient);
    const project = harness.sandbox.project;
    const provider = join(project, '.pi/extensions/provider.ts');
    mkdirSync(dirname(provider), { recursive: true });
    copyFileSync(join(root, 'tests/fixtures/pi-offline-pdf.ts'), provider);
    writeFileSync(join(project, 'authorization.txt'), 'Default deny; grant project reads explicitly.\n');
    const { ProjectTrustStore } = await import(pathToFileURL(join(dirname(harness.runtime.cliPath), 'core/trust-manager.js')));
    new ProjectTrustStore(agent).set(project, true);
    const extraEnv = { WARDROBE_REGISTRY: `${harness.server.origin}/npm/`, LOUNGE_WARDROBE_DIR: manager,
      WARDROBE_NATIVE_AGENT_DIR: agent, WARDROBE_PI_CLI: harness.runtime.cliPath,
      XDG_STATE_HOME: join(harness.sandbox.work, 'state'), XDG_DATA_HOME: join(harness.sandbox.work, 'data'),
      XDG_CACHE_HOME: join(harness.sandbox.work, 'cache'), PI_OFFLINE: '1', LOUNGE_FIXTURE_READ: 'authorization.txt' };
    const env = harness.sandbox.childEnv({ agentDir: agent, extra: extraEnv });
    const cli = async (args, { status = 0, target = home } = {}) => {
      const result = await harness.sandbox.runner.run('python3', ['-B', join(root, 'bin/lounge'), '--home', target, ...args, '--json'], { cwd: project, env });
      assert.equal(result.code, status, result.stdout || result.stderr);
      return JSON.parse(result.stdout).facts;
    };
    const apply = async (args, target) => {
      const review = await cli(args, { target });
      return cli([...args, '--apply', review.plan.digest], { target });
    };
    const id = 'personal/authorization-auditor';
    await apply(['preset', 'create', id, '--from', 'blank', '--name', 'Authorization Auditor']);
    const draft = (await cli(['preset', 'draft', id])).draft;
    const edit = join(harness.sandbox.work, 'edit.json');
    draft.purpose = 'Audit the project authorization policy with evidence.';
    draft.capabilities = ['code.read', 'code.search'];
    draft.deviceRequirements = [{ id: 'audit-command', purpose: 'Required device binding check', required: true, kind: 'command' }];
    draft.role.instructions = ['Inspect authorization.txt and report the default rule.'];
    writeFileSync(edit, JSON.stringify(draft));
    await apply(['preset', 'edit', id, '--from', edit]);
    const first = (await apply(['preset', 'save', id])).preset.revision;
    const prepared = await apply(['preset', 'install', id, '--harness', 'pi']);
    await harness.pi.runOk('primary', ['install', manager]);
    const shell = await harness.pi.rpc('primary', { extraEnv });
    let native;
    try {
      await shell.command('wardrobe adopt --yes');
      await shell.command(`wardrobe import ${JSON.stringify(prepared.installation.packageDirectory)} --yes`);
      const result = (await shell.readCustomEntries('wardrobe.native-result')).at(-1)?.data;
      assert.equal(result?.ok, true, JSON.stringify(result));
      native = result.profile;
      await shell.command('wardrobe default pi');
    } finally { await shell.close(); }
    new ProjectTrustStore(native.agentDir).set(project, true);
    const defaultBefore = read(join(agent, 'wardrobe/native.json')).default;
    await apply(['project', 'add', 'policy', '--path', project]);
    await apply(['project', 'grant', 'policy', '--harness', 'pi', '--operation', 'read']);
    await apply(['door', 'scope', 'audit', '--project', 'policy', '--harness', 'pi', '--role', id, '--operation', 'read']);
    const use = ['preset', 'use', id, '--harness', 'pi', '--task', 'audit', '--native-revision', native.id];
    await cli(use, { status: 3 });
    const binding = join(harness.sandbox.work, 'audit-command');
    writeFileSync(binding, '#!/bin/sh\nexit 0\n', { mode: 0o700 });
    const management = await harness.pi.rpc('primary', { extraEnv });
    try { await management.command(`wardrobe bind ${native.id} audit-command ${JSON.stringify(binding)}`); }
    finally { await management.close(); }
    const selected = (await apply(use)).environment;
    assert.equal(selected.preset.revision, first);
    assert.equal(selected.recovery.selection.nativeRevision, native.id);
    assert.deepEqual(selected.deviceRequirements, [{ id: 'audit-command', required: true, state: 'available' }]);
    const launch = ['door', 'launch', 'pi', '--project', 'policy', '--task', 'audit', '--preset', id,
      '--prompt', 'Review the default project access rule.'];
    const run = await cli(launch);
    const capture = JSON.parse(run.nativeLaunch.stderr.split('\n').find(line => line.startsWith('LOUNGE_FIXTURE ')).slice('LOUNGE_FIXTURE '.length));
    assert.deepEqual(capture.tools.map(({ name }) => name), ['read', 'grep', 'find', 'ls']);
    assert.match(run.nativeLaunch.stdout, /End of offline fixture/);
    const sessionId = run.environment.recovery.nativeSession;
    assert.ok(sessionId, JSON.stringify(run.environment.verification));
    const indexed = read(join(agent, 'wardrobe', 'sessions', sessionId + '.json'));
    assert.equal(indexed.profile, native.id);
    const firstTurn = raw(indexed.sessionFile);
    assert.match(firstTurn, /Default deny; grant project reads explicitly/);
    assert.equal(read(join(agent, 'wardrobe/native.json')).default, defaultBefore);
    await apply(['preset', 'release', 'audit']);
    await cli(launch, { status: 3 });
    draft.version = '1.0.1';
    draft.purpose = 'Audit project and device authorization policy.';
    writeFileSync(edit, JSON.stringify(draft));
    await apply(['preset', 'update', id, '--from', edit]);
    assert.notEqual((await apply(['preset', 'save', id])).preset.revision, first);
    await cli(['preset', 'remove', id, '--revision', first], { status: 3 });
    const restored = (await apply(['preset', 'restore', 'audit'])).environment;
    assert.equal(restored.preset.revision, first);
    const resumed = await cli(launch);
    assert.equal(resumed.environment.recovery.nativeSession, sessionId);
    assert.ok(raw(indexed.sessionFile).startsWith(firstTurn));
    assert.ok(raw(indexed.sessionFile).length > firstTurn.length);
    const bundle = join(realpathSync(harness.sandbox.work), 'auditor.json');
    await apply(['preset', 'export', id, '--revision', first, '--output', bundle]);
    await apply(['preset', 'import', bundle], recipient);
    assert.equal((await cli(['preset', 'show', id], { target: recipient })).revision, first);
    assert.equal((await cli(['preset', 'default', '--harness', 'pi'], { target: recipient })).default, null);
  } finally { await harness.dispose(); }
});
