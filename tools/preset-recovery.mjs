import { createHash } from 'node:crypto';
import { accessSync, closeSync, constants, openSync, readFileSync, readSync, realpathSync, statSync, writeSync } from 'node:fs';
import { basename, dirname, isAbsolute, join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { isDeepStrictEqual, parseArgs } from 'node:util';

const sessionIdPattern = /^[a-zA-Z0-9_-][a-zA-Z0-9._-]*$/;
const referencePattern = /^[a-zA-Z0-9][a-zA-Z0-9._:/-]*$/;
const scope = 'Recovery covers the recorded Preset environment. Project code, knowledge, model services and authentication have their own state.';
const read = path => JSON.parse(readFileSync(path, 'utf8'));
const isFile = path => typeof path === 'string' && statSync(path, { throwIfNoEntry: false })?.isFile();
const isDirectory = path => typeof path === 'string' && statSync(path, { throwIfNoEntry: false })?.isDirectory();

function observedFile(path) {
  const real = realpathSync(path);
  const content = readFileSync(real);
  const metadata = statSync(real);
  if (!metadata.isFile()) throw new Error('Expected a verified native revision file.');
  return { path: real, state: { sha256: createHash('sha256').update(content).digest('hex'), mode: metadata.mode & 0o7777 } };
}

function sessionHeader(file) {
  const fd = openSync(file, 'r');
  try {
    const buffer = Buffer.alloc(8192);
    const length = readSync(fd, buffer, 0, buffer.length, 0);
    const line = buffer.subarray(0, length).toString('utf8').split('\n', 1)[0];
    const header = JSON.parse(line);
    return header.type === 'session' && sessionIdPattern.test(header.id || '') ? header : null;
  } catch { return null; }
  finally { closeSync(fd); }
}

// Wardrobe's first native release exposes the binding registry and validator.
// Inspection remains read-only and accepts its command binding subset.
function commandBindingStatus(bindings, store, profile) {
  const values = bindings.deviceValues(store, profile);
  return bindings.validateBindings(profile.deviceBindings).map(item => {
    if (item.kind !== 'command') return { item, error: 'Binding kind requires a newer Wardrobe build.' };
    try {
      const real = realpathSync(values[item.id]);
      if (!isFile(real)) return { item, error: 'Expected a file.' };
      accessSync(real, constants.X_OK);
      return { item, real };
    } catch { return { item, error: 'Command unavailable.' }; }
  });
}

async function wardrobe(options) {
  const location = options['wardrobe-dir'] || process.env.LOUNGE_WARDROBE_DIR;
  const agentDir = options['agent-dir'] || process.env.WARDROBE_NATIVE_AGENT_DIR;
  const pi = options.pi || process.env.WARDROBE_PI_CLI;
  if (!location || !agentDir || !pi) throw new Error('Supply --wardrobe-dir, --agent-dir and --pi.');
  const directory = resolve(location);
  const manifest = read(join(directory, 'package.json'));
  if (manifest.name !== '@pi-wardrobe/manager') throw new Error('Choose the Pi Wardrobe manager package directory.');
  process.env.WARDROBE_PI_CLI = resolve(pi);
  const load = module => import(pathToFileURL(join(directory, 'src', module + '.mjs')));
  const [store, history, runtime, ownership, bindings, approval, staging, plans, activation, bootstrap] = await Promise.all([
    load('native-store'), load('native-history'), load('native-runtime'), load('native-ownership'),
    load('native-bindings'), load('approval'), load('staging'), load('plan'), load('launch'), load('native-bootstrap'),
  ]);
  if (typeof bootstrap.profileInvocation !== 'function' || typeof bootstrap.executeProfile !== 'function') {
    throw new Error('This Wardrobe build lacks the native recovery interface. Use record-task to preserve the task environment.');
  }
  return { ...store, ...history, ...runtime, ...ownership, ...bindings, ...approval, ...staging, ...plans,
    ...activation, ...bootstrap, agentDir: resolve(agentDir), version: manifest.version,
    checkNativeProfile: bootstrap.checkNativeProfile || ((state, profile) => {
      runtime.checkPreparedProfile(profile);
      ownership.checkNativeOwnership(state, profile);
    }),
    nativeSessionHeader: history.nativeSessionHeader || sessionHeader,
    deviceBindingStatus: bindings.deviceBindingStatus || ((state, profile) => commandBindingStatus(bindings, state, profile)),
    bindingsSupportAllKinds: typeof bindings.deviceBindingStatus === 'function',
    presetKey: store.presetKey || (profile => profile.presetKey ?? (profile.id === 'pi' ? 'builtin/pi' : profile.id)),
    displayName: store.displayName || ((_, profile) => profile.name),
  };
}

function taskEnvironment({ harness, taskId, presetId, revision, sessionId, diagnostic }) {
  return {
    schemaVersion: 1, status: 'TASK_ENVIRONMENT_ONLY', nativeRecovery: false, harness,
    ...(taskId && { taskId }), ...(presetId && { presetId }), ...(revision && { revision }),
    ...(sessionId && { sessionId }),
    diagnostic: diagnostic || 'Native session recovery is unverified for this task.', scope,
  };
}

function findSession(native, store, selector) {
  const selectedFile = /[/\\]|\.jsonl$/.test(selector) ? resolve(selector) : null;
  const selectedHeader = selectedFile && isFile(selectedFile) ? native.nativeSessionHeader(selectedFile) : null;
  const sessionId = selectedFile ? selectedHeader?.id : selector;
  if (!sessionId || !sessionIdPattern.test(sessionId)) return {};

  let binding;
  try { binding = native.readJson(join(store.root, 'sessions', sessionId + '.json')); }
  catch { return { sessionId, file: selectedFile, header: selectedHeader, corrupt: true }; }
  if (!binding) return { sessionId, file: selectedFile, header: selectedHeader };
  const file = selectedFile || binding.sessionFile;
  const header = isFile(file) ? native.nativeSessionHeader(file) : null;
  if (binding.sessionId !== sessionId || !sessionIdPattern.test(binding.profile || '') || header?.id !== sessionId
      || !isFile(binding.sessionFile) || realpathSync(binding.sessionFile) !== realpathSync(file)) {
    return { sessionId, file: selectedFile, header: selectedHeader, corrupt: true };
  }
  return { sessionId, file, header, binding };
}

function resourceReport(plan) {
  return {
    tools: plan.agent?.settings?.defaultTools ?? [],
    packages: plan.installationSurfaces.map(({ alias, resolvesTo, artifact }) => ({
      alias, kind: artifact.kind,
      ...(artifact.kind === 'npm' && { version: resolvesTo, integrity: artifact.integrity }),
      ...(artifact.commit && { commit: artifact.commit }),
    })),
    selected: plan.resourceSelectors.flatMap(({ package: alias, kind, loaded }) =>
      loaded.map(path => ({ kind, package: alias, path }))),
    files: (plan.agent?.files ?? []).map(({ target, mutable }) => ({ target, mutable: Boolean(mutable) })),
  };
}

function inspectExact(native, store, config, session, profile) {
  const { sessionId, binding, header } = session;
  const actions = [...(config.initialized && header ? [{ action: 'safe-fork', command: 'fork-pi' }] : []), { action: 'cancel' }];
  if (!binding) return {
    ...taskEnvironment({ harness: 'pi', sessionId,
      diagnostic: session.corrupt ? 'The indexed binding does not match a Pi session.' : 'An indexed Pi session binding is required for exact recovery.' }),
    actions,
  };

  const report = { schemaVersion: 1, status: 'BLOCKED', harness: 'pi', mode: 'exact', sessionId,
    revision: binding.profile, selectionMode: 'session-binding', nativeRecovery: false,
    project: { cwd: header?.cwd ?? 'unknown', root: 'unknown', worktree: 'unknown' },
    verification: { state: 'unknown', receipt: null }, actions, scope };
  const blocked = (diagnostic, repair) => ({ ...report, diagnostic,
    actions: [...(repair ? [{ action: 'repair', ...repair }] : []), ...actions] });
  if (!profile) return blocked('The bound revision is missing.', {
    instruction: 'Restore the exact Wardrobe profile registration from a local backup.',
  });
  report.preset = { id: native.presetKey(profile), name: native.displayName(store, profile, config), version: profile.version ?? null };
  report.adapter = { name: 'Pi Wardrobe', version: native.version };
  if (!profile.revision || profile.id !== binding.profile || profile.revision !== binding.profile) {
    return blocked('The indexed profile has no matching immutable revision.');
  }

  const repair = { command: `/wardrobe repair ${profile.id}` };
  const verify = { command: `/wardrobe verify ${profile.id}` };
  const restorePlan = { instruction: 'Restore the exact approved plan from a local backup.' };
  let plan;
  try { plan = new native.PlanStore(store.nativeDir).read(profile.revision); }
  catch { return blocked('The exact approved plan is missing or unreadable.', restorePlan); }
  if (plan.planId !== profile.revision || plan.approved?.digest !== plan.digest || !native.digestMatches(plan)) {
    return blocked('The stored plan no longer matches the approved revision.', restorePlan);
  }
  report.adapter.presetSchemaVersion = plan.declaration.schemaVersion;
  report.digest = plan.digest;
  report.resources = resourceReport(plan);
  const bind = { command: `/wardrobe bind ${profile.id} <requirement-id> <local-path>` };
  try {
    report.deviceRequirements = native.deviceBindingStatus(store, profile).map(({ item, error }) => ({
      id: item.id, required: item.required, status: error ? 'unavailable' : 'available',
    }));
  } catch { return blocked('The Device Binding registry could not be read.', bind); }
  let cache, pi;
  try {
    cache = profile.cache && native.readJson(profile.cache);
    pi = native.currentPiVersion();
  } catch { return blocked('The Pi runtime or verification record is unreadable.', verify); }
  report.runtime = {
    current: { pi, node: process.version, platform: process.platform, arch: process.arch },
    verified: cache ? { pi: cache.pi, node: cache.node, platform: cache.platform } : null,
  };
  report.verification = {
    state: cache ? 'stale' : 'unknown',
    receipt: { revision: profile.revision, digest: plan.digest, approvedAt: plan.approved.at ?? null },
  };
  if (!isDirectory(header.cwd) || !isAbsolute(header.cwd)) return blocked('The original project directory is unavailable.');
  if (report.deviceRequirements.some(item => item.required && item.status !== 'available')) {
    return blocked('A required Device Binding is unavailable.', bind);
  }
  if (!cache || !pi || cache.pi !== pi || cache.node !== process.version || cache.platform !== process.platform) {
    return blocked('The Pi or Node runtime differs from the verified revision.', verify);
  }
  if (report.deviceRequirements.some(item => item.status !== 'available') && !native.bindingsSupportAllKinds) {
    const unsupported = native.validateBindings(profile.deviceBindings).some(item => item.kind !== 'command');
    if (unsupported) return blocked('This Wardrobe build cannot verify every Device Binding kind.', bind);
  }
  try {
    native.checkPreparedProfile(profile);
    native.checkNativeOwnership(store, profile);
    const record = new native.StagingStore(store.nativeDir).read(profile.revision);
    const attempt = record?.attempts.at(-1);
    if (!attempt || realpathSync(attempt.agentDir) !== realpathSync(profile.agentDir)) {
      return blocked('The recorded installation of this revision is unavailable.', repair);
    }
    const inventory = attempt.installed.map(entry => ({ ...entry,
      installedPath: entry.installedRelative ? join(profile.agentDir, entry.installedRelative) : entry.installedPath,
    }));
    const expected = native.activatedSettingsFor({ plan, inventory }).defaultTools;
    const actual = read(join(profile.agentDir, 'settings.json')).defaultTools;
    if (!isDeepStrictEqual(actual, expected)) return blocked('The installed tool selection differs from the approved plan.', {
      instruction: 'Restore the approved defaultTools in this revision’s Pi settings after ending its sessions. Wardrobe repair can preserve local preferences.',
      expectedTools: expected ?? [],
    });
    report.resources.tools = expected ?? [];
  } catch { return blocked('The bound resources are unavailable, changed or in use.', repair); }
  return { ...report, status: 'READY', nativeRecovery: true,
    verification: { ...report.verification, state: 'verified' },
    actions: [{ action: 'resume', command: 'resume-pi' }, ...actions] };
}

async function launch(native, store, session, profile, args, fork) {
  if (typeof process.execve !== 'function' || !['darwin', 'linux'].includes(process.platform)) {
    throw new Error('Pi recovery requires Node 22.19+ on macOS or Linux.');
  }
  const { checkNativeProfile, executeProfile, profileInvocation } = native;
  const { header, file } = session;
  const directory = isDirectory(header.cwd) && isAbsolute(header.cwd) ? header.cwd : process.cwd();
  process.chdir(directory);
  try { checkNativeProfile(store, profile); }
  catch { throw new Error('The selected Pi profile changed or became unavailable during launch. Run inspection again.'); }
  let selectedFile = file;
  if (fork) {
    const { SessionManager } = await import(pathToFileURL(join(dirname(native.currentPiCli()), 'core/session-manager.js')));
    const branch = SessionManager.forkFrom(file, directory, dirname(file));
    selectedFile = branch.getSessionFile();
    writeSync(2, JSON.stringify({ status: 'FORKED', sessionId: branch.getSessionId(), parentSessionId: header.id,
      presetId: native.presetKey(profile) }) + '\n');
  }
  const interactive = process.stdin.isTTY && process.stdout.isTTY && !args.some(arg => ['-p', '--print', '--mode'].includes(arg));
  let invocation;
  try {
    invocation = await profileInvocation(store, profile, {
      args: ['--session', selectedFile, ...args],
      resume: !fork && interactive ? { sessionFile: selectedFile, repairAttempted: false } : null,
    });
  } catch { throw new Error('Wardrobe could not prepare the selected Pi profile. Run inspection again.'); }
  executeProfile(invocation);
}

function assertPiArguments(args) {
  try {
    parseArgs({ args, allowPositionals: true, options: {
      offline: { type: 'boolean' }, print: { type: 'boolean', short: 'p' }, mode: { type: 'string' },
      model: { type: 'string' }, provider: { type: 'string' },
    } });
  } catch {
    throw new Error('Unsupported Pi argument. Recovery accepts --offline, --print, --mode, --model and --provider.');
  }
}

function inspectProfile(native, store, selector, options) {
  if (!sessionIdPattern.test(selector) || !referencePattern.test(options.preset || '')
      || !/^[a-f0-9]{64}$/.test(options['adapter-digest'] || '')) {
    throw new Error('Use an exact Wardrobe revision, Preset identity and adapter digest.');
  }
  const config = store.read();
  const profile = Object.hasOwn(config.profiles, selector) ? config.profiles[selector] : null;
  if (!profile || profile.id !== selector || profile.revision !== selector) {
    throw new Error('Install and verify the exact approved revision in Pi Wardrobe first.');
  }
  const plans = new native.PlanStore(store.nativeDir);
  const plan = plans.read(selector);
  if (plan.planId !== selector || plan.identity.id !== options.preset || plan.approved?.digest !== plan.digest
      || !native.digestMatches(plan)) {
    throw new Error('The Wardrobe revision does not match the approved Preset identity.');
  }
  const executable = process.env.WARDROBE_PI_CLI;
  const runtime = { pi: native.currentPiVersion(), node: process.version, platform: process.platform, arch: process.arch };
  const cache = native.readJson(profile.cache);
  if (!runtime.pi || cache?.pi !== runtime.pi || cache.node !== runtime.node || cache.platform !== runtime.platform) {
    throw new Error('Verify this Wardrobe revision with the current Pi and Node versions.');
  }
  native.checkNativeProfile(store, profile);
  const adapters = profile.resources.filter(resource => basename(resource.path) === 'preset-tool-scope.ts');
  if (adapters.length !== 1 || observedFile(adapters[0].path).state.sha256 !== options['adapter-digest']) {
    throw new Error('The installed Pi extension differs from the reviewed shared Preset.');
  }
  const expectedSkills = JSON.parse(options['skill-digests'] || '{}');
  const skills = Object.fromEntries(profile.selectedSkills.map(path => [basename(dirname(path)), observedFile(path).state.sha256]));
  if (profile.resources.length !== profile.selectedSkills.length + 1
      || profile.selectedSkills.length !== Object.keys(skills).length || !isDeepStrictEqual(skills, expectedSkills)) {
    throw new Error('The native resource selection differs from the reviewed shared Preset.');
  }
  const settings = join(profile.agentDir, 'settings.json');
  const tools = read(settings).defaultTools;
  if (!isDeepStrictEqual(tools, plan.agent?.settings?.defaultTools)) {
    throw new Error('Restore the approved native tool selection before launching.');
  }
  const bindingStatus = native.deviceBindingStatus(store, profile);
  if (bindingStatus.some(({ item }) => item.kind !== 'command')) {
    throw new Error('Only command Device Bindings are supported for a shared Preset.');
  }
  const deviceRequirements = bindingStatus.map(({ item, error }) => ({
    id: item.id, required: item.required, kind: item.kind, state: error ? 'missing' : 'available',
  }));
  if (deviceRequirements.some(({ required, state }) => required && state !== 'available')) {
    throw new Error(`Bind the required device commands in Pi Wardrobe before starting ${selector}.`);
  }
  const sources = [store.path, join(plans.root, `${selector}.json`), profile.cache, settings, executable,
    ...profile.resources.map(resource => resource.path), ...bindingStatus.filter(entry => !entry.error).map(entry => entry.real)];
  const bindings = join(store.root, 'bindings.json');
  if (isFile(bindings)) sources.push(bindings);
  const preconditions = [...new Set(sources)].map(observedFile);
  return { profile, report: { status: 'READY', revision: selector, digest: plan.digest, runtime, tools,
    deviceRequirements, preconditions } };
}

async function runProfile(native, store, profile, options, args) {
  if (options['session-observer-fd'] === undefined) {
    native.executeProfile(await native.profileInvocation(store, profile, { args }));
    return;
  }
  const fd = Number(options['session-observer-fd']);
  if (!Number.isSafeInteger(fd) || fd < 3) throw new Error('Invalid session observation descriptor.');
  const cwd = process.cwd();
  const { SessionManager } = await import(pathToFileURL(join(dirname(native.currentPiCli()), 'core/session-manager.js')));
  const directory = native.nativeSessionDir(store.nativeDir, cwd);
  const file = SessionManager.create(cwd, directory).getSessionFile();
  const invocation = await native.profileInvocation(store, profile, { args: ['--session-dir', directory, '--session', file, ...args] });
  writeSync(fd, JSON.stringify({ file }) + '\n');
  closeSync(fd);
  native.executeProfile(invocation);
}

async function main() {
  const args = process.argv.slice(2);
  const separator = args.indexOf('--');
  const piArgs = separator < 0 ? [] : args.splice(separator).slice(1);
  const { values, positionals } = parseArgs({ args, allowPositionals: true, options: Object.fromEntries(
    ['agent-dir', 'wardrobe-dir', 'pi', 'harness', 'task', 'preset', 'revision', 'adapter-digest',
      'skill-digests', 'plan-digest', 'session-observer-fd']
      .map(name => [name, { type: 'string' }]),
  ) });
  const [command, selector, ...extra] = positionals;
  if (command === 'record-task' && !selector && !piArgs.length) {
    const { harness, task, preset, revision } = values;
    if (!harness || !task || [harness, task, preset, revision].some(value => value !== undefined && !referencePattern.test(value))) {
      throw new Error('Supply --harness, --task and optional --preset and --revision identifiers.');
    }
    console.log(JSON.stringify(taskEnvironment({ harness, taskId: task, presetId: preset, revision }), null, 2));
    return;
  }
  if (!['inspect-pi', 'resume-pi', 'fork-pi', 'inspect-profile-pi', 'run-profile-pi'].includes(command) || !selector || extra.length) {
    throw new Error('Usage: preset-recovery.mjs inspect-pi | resume-pi | fork-pi SESSION [options] [-- PI_ARGS], or record-task.');
  }
  assertPiArguments(piArgs);
  const native = await wardrobe(values);
  const store = new native.NativeStore(native.agentDir);
  if (command === 'inspect-profile-pi' || command === 'run-profile-pi') {
    const { report, profile } = inspectProfile(native, store, selector, values);
    if (values['plan-digest'] && values['plan-digest'] !== report.digest) throw new Error('The approved native plan changed.');
    if (command === 'inspect-profile-pi') console.log(JSON.stringify(report));
    else await runProfile(native, store, profile, values, piArgs);
    return;
  }
  const session = findSession(native, store, selector);
  const config = store.read();
  const profile = session.binding && Object.hasOwn(config.profiles, session.binding.profile)
    ? config.profiles[session.binding.profile] : null;
  const report = inspectExact(native, store, config, session, profile);
  if (values['plan-digest'] && report.status === 'READY' && values['plan-digest'] !== report.digest) {
    throw new Error('The approved recovery plan changed.');
  }
  if (command === 'inspect-pi') {
    console.log(JSON.stringify(report, null, 2));
    return report.status === 'READY' ? 0 : 1;
  }
  const fork = command === 'fork-pi';
  if (fork ? !report.actions.some(item => item.action === 'safe-fork') : report.status !== 'READY') {
    console.error(JSON.stringify(report));
    return 1;
  }
  if (!fork) writeSync(2, JSON.stringify(report) + '\n');
  await launch(native, store, session, fork ? store.builtin() : profile, piArgs, fork);
}

try { process.exitCode = (await main()) ?? 0; }
catch (error) {
  console.error(JSON.stringify({ status: 'BLOCKED', diagnostic: error.message }));
  process.exitCode = 1;
}
