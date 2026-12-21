/** Acceptance for resolving the packaged conversation bridge without a network bootstrap. */
import { strict as assert } from "node:assert";
import * as fs from "node:fs";
import * as path from "node:path";
import { createRequire } from "node:module";
import { test } from "node:test";
import { restoreEnvironmentAfter } from "../../test/fixtures/environment.ts";

const require_ = createRequire(import.meta.url);

test("conversation backend resolution is explicit, local, version-bound, and spawn-free on failure", async () => {
  const backend = require_("../../out/conversation/conversationBackend.js") as {
    resolveConversationBackend(options: {
      projectPath?: string;
      minimumVersion: string;
      workspaceRoot: string;
      path?: string;
      platform?: NodeJS.Platform;
      pathExt?: string;
    }): Promise<{ available: boolean; command?: string; args?: string[]; reason?: string }>;
  };
  const root = path.resolve("..", "out/tests/conversation-backend");
  fs.rmSync(root, { recursive: true, force: true });
  fs.mkdirSync(root, { recursive: true });

  const fixture = path.resolve("test/fixtures/fakeHost.ts");
  const stale = path.join(root, "candidate-a");
  const compatible = path.join(root, "candidate-b");
  const unverifiable = path.join(root, "unverifiable-bin");
  const nonExecutable = path.join(root, "non-executable-bin");
  const nonRegular = path.join(root, "non-regular-bin");
  for (const directory of [compatible, stale, unverifiable, nonExecutable, nonRegular]) {
    fs.mkdirSync(directory, { recursive: true });
    const executable = path.join(directory, "galaius");
    fs.rmSync(executable, { force: true });
    fs.copyFileSync(fixture, executable);
    fs.chmodSync(executable, 0o700);
  }
  fs.chmodSync(path.join(nonExecutable, "galaius"), 0o600);
  fs.writeFileSync(`${path.join(stale, "galaius")}.version`, "0.29.0\n");
  fs.writeFileSync(`${path.join(compatible, "galaius")}.version`, "0.39.4\n");  // newer than the minimum: taken
  fs.writeFileSync(`${path.join(unverifiable, "galaius")}.version`, "not-semver\n");
  fs.rmSync(path.join(nonRegular, "galaius"), { force: true });
  fs.mkdirSync(path.join(nonRegular, "galaius"));

  const canonicalProject = fs.realpathSync(path.resolve(".."));
  const projectAlias = path.join(root, "project-alias");
  fs.rmSync(projectAlias, { force: true });
  fs.symlinkSync(canonicalProject, projectAlias, "dir");
  const workspaceAlias = path.join(root, "workspace-alias");
  fs.rmSync(workspaceAlias, { force: true });
  fs.symlinkSync(root, workspaceAlias, "dir");

  const dev = await backend.resolveConversationBackend({
    projectPath: projectAlias, minimumVersion: "0.39.0", workspaceRoot: workspaceAlias,
  });
  assert.deepEqual(dev, {
    available: true,
    command: "uv",
    origin: "project_checkout",
    args: ["run", "--directory", canonicalProject, "galaius", "agents", "console",
      "--workspace-root", fs.realpathSync(root)],
  });

  const local = await backend.resolveConversationBackend({
    minimumVersion: "0.39.0", workspaceRoot: root, path: compatible,
  });
  assert.equal(local.available, true);
  if (local.available) {
    assert.equal(local.origin, "local_path");
    assert.equal(local.command, path.join(compatible, "galaius"));
    assert.deepEqual(local.args, ["agents", "console", "--workspace-root", root]);
    assert.doesNotMatch(`${local.command} ${local.args.join(" ")}`, /uvx|https?:|git\+|\b(?:sh|bash|cmd)\b/);
    const { createConversationClient } = require_("../../out/conversation/conversationClient.js");
    const client = createConversationClient({ ...local, cwd: root });
    try {
      const catalog = await client.catalog();
      assert.equal(catalog.version, 1);
      assert.ok(Array.isArray(catalog.routes));
      assert.ok(Array.isArray(catalog.criteria));
    } finally { client.dispose(); }
  }

  for (const [name, pathValue, reason] of [
    ["missing", "", /install.*0\.39\.0/i],
    ["non-executable", nonExecutable, /install.*0\.39\.0/i],
    ["non-regular", nonRegular, /install.*0\.39\.0/i],
    ["relative-path-entry", path.relative(process.cwd(), compatible), /install.*0\.39\.0/i],
    ["malformed-version-datum", unverifiable, /could not be verified.*0\.39\.0/i],
  ] as const) {
    const resolved = await backend.resolveConversationBackend({
      minimumVersion: "0.39.0", workspaceRoot: root, path: pathValue,
    });
    assert.equal(resolved.available, false, name);
    assert.match(resolved.reason ?? "", reason, name);
    assert.equal(resolved.command, undefined, `${name} must be unavailable before spawn`);
  }

  const onlyStale = await backend.resolveConversationBackend({
    minimumVersion: "0.39.0", workspaceRoot: root, path: stale,
  });
  assert.equal(onlyStale.available, false, "version identity must come from bounded data, not a path name");
  assert.match(onlyStale.reason ?? "", /0\.29\.0.*0\.39\.0/i);
  const exhaustive = await backend.resolveConversationBackend({
    minimumVersion: "0.39.0", workspaceRoot: root,
    path: [stale, compatible].join(path.delimiter),
  });
  assert.equal(exhaustive.available, true, "a stale first candidate must not hide a later exact version");
  if (exhaustive.available) assert.equal(exhaustive.command, fs.realpathSync(path.join(compatible, "galaius")));

  const windows = path.join(root, "windows-bin");
  fs.mkdirSync(windows, { recursive: true });
  const windowsExecutable = path.join(windows, "galaius.CMD");
  fs.rmSync(windowsExecutable, { force: true });
  fs.symlinkSync(fixture, windowsExecutable);
  const windowsResolved = await backend.resolveConversationBackend({
    minimumVersion: "0.39.0", workspaceRoot: root,
    path: `${path.join(root, "missing-windows-bin")};${windows}`,
    platform: "win32", pathExt: ".EXE;.CMD",
  });
  assert.equal(windowsResolved.available, true, "the injected platform and PATHEXT define candidate order");
  if (windowsResolved.available) assert.equal(windowsResolved.command, fixture);

  const nonDirectory = path.join(root, "not-a-directory");
  fs.writeFileSync(nonDirectory, "fixture");
  for (const [name, projectPath, workspaceRoot] of [
    ["missing-project", path.join(root, "missing-project"), root],
    ["non-directory-project", nonDirectory, root],
    ["missing-workspace", canonicalProject, path.join(root, "missing-workspace")],
    ["non-directory-workspace", canonicalProject, nonDirectory],
  ] as const) {
    const resolved = await backend.resolveConversationBackend({
      projectPath, minimumVersion: "0.39.0", workspaceRoot,
    });
    assert.equal(resolved.available, false, name);
    assert.match(resolved.reason ?? "", /configured.*directory.*reload/i, name);
  }

  const hadVersionMode = Object.hasOwn(process.env, "GALAIUS_FAKE_VERSION_MODE");
  const restoreEnvironment = restoreEnvironmentAfter(["GALAIUS_FAKE_VERSION_MODE"]);
  try {
    for (const versionMode of ["malformed", "failure", "timeout"] as const) {
      process.env.GALAIUS_FAKE_VERSION_MODE = versionMode;
      const resolved = await backend.resolveConversationBackend({
        minimumVersion: "0.39.0", workspaceRoot: root, path: unverifiable,
      });
      assert.equal(resolved.available, false, versionMode);
      assert.match(resolved.reason ?? "", /could not be verified.*0\.39\.0/i, versionMode);
      assert.equal(resolved.command, undefined, `${versionMode} must fail before host spawn`);
    }
  } finally {
    restoreEnvironment();
  }
  assert.equal(Object.hasOwn(process.env, "GALAIUS_FAKE_VERSION_MODE"), hadVersionMode,
    "a test-only mode absent on entry must remain absent after the resolver matrix");
  fs.rmSync(root, { recursive: true });
});

test("the explicit project path reaches the current Python conversation catalog", async () => {
  const backend = require_("../../out/conversation/conversationBackend.js");
  const { createConversationClient } = require_("../../out/conversation/conversationClient.js");
  const project = path.resolve("..");
  const workspace = path.join(project, "out", "tests", "conversation-project-path");
  fs.mkdirSync(workspace, { recursive: true });
  const resolved = await backend.resolveConversationBackend({
    projectPath: project, minimumVersion: "0.39.0", workspaceRoot: workspace,
  });
  assert.equal(resolved.available, true);
  const client = createConversationClient({ ...resolved, cwd: workspace });
  try {
    const catalog = await client.catalog();
    assert.equal(catalog.version, 1);
    assert.ok(Array.isArray(catalog.routes));
    assert.ok(Array.isArray(catalog.criteria));
  } finally {
    client.dispose();
  }
});

test("conversation launcher documentation agrees with the local backend boundary", () => {
  const chatSource = fs.readFileSync(path.resolve("src/conversation/chatView.ts"), "utf8");
  const clientSource = fs.readFileSync(path.resolve("src/conversation/conversationClient.ts"), "utf8");
  const loader = chatSource.match(/\/\*\*(?:(?!\*\/)[\s\S])*\*\/\s*private async loadConversationConsole\(/)?.[0] ?? "";
  const testSource = fs.readFileSync(new URL(import.meta.url), "utf8");

  assert.match(chatSource, /import \{[^}]*resolveConversationBackend[^}]*\} from "\.\/conversationBackend"/);
  assert.match(chatSource, /await resolveConversationBackend\(/);
  assert.doesNotMatch(loader, /\bMCP\b|\buvx\b/i,
    "the active launcher documentation must describe its local backend, not the removed network resolver");
  assert.doesNotMatch(chatSource, /conversationHostArgs/,
    "the active ChatView must not advertise or call the retired argument-rewriting helper");
  assert.doesNotMatch(clientSource, /export function conversationHostArgs\(/,
    "the historical argument rewriter must not remain part of the public client surface");
  assert.doesNotMatch(testSource, /#!\/usr\/bin\/env python|\bimport json, sys\b/,
    "resolver tests must use the shared executable fixture instead of embedded Python programs");
});

test("a runtime is taken at the minimum or later within its major, never older or of another major", () => {
  const { runtimeCompatible } = require_("../../out/conversation/conversationBackend.js") as {
    runtimeCompatible(found: string | undefined, minimum: string): boolean;
  };
  for (const [found, taken] of [
    ["0.44.2", true], ["0.44.3", true], ["0.45.0", true], ["0.44.1", false], ["0.43.9", false],
    ["1.0.0", false], [undefined, false], ["0.44", false],
  ] as const) assert.equal(runtimeCompatible(found, "0.44.2"), taken, String(found));
});

test("a runtime version read once is reused until the executable on disk changes", async () => {
  const backend = require_("../../out/conversation/conversationBackend.js") as {
    resolveConversationBackend(options: Record<string, unknown>): Promise<{ available: boolean }>;
  };
  const root = path.resolve("..", "out/tests/conversation-backend-memory");
  fs.rmSync(root, { recursive: true, force: true });
  const bin = path.join(root, "bin");
  fs.mkdirSync(bin, { recursive: true });
  const executable = path.join(bin, "galaius");
  fs.copyFileSync(path.resolve("test/fixtures/fakeHost.ts"), executable);
  fs.chmodSync(executable, 0o700);
  fs.writeFileSync(`${executable}.version`, "0.44.3\n");
  const stored = new Map<string, unknown>();
  const versions = { get: (key: string) => stored.get(key), update: async (key: string, value: unknown) => { stored.set(key, value); } };
  const resolve = () => backend.resolveConversationBackend({
    minimumVersion: "0.44.2", workspaceRoot: root, path: bin, platform: "linux", versions,
  });
  assert.equal((await resolve()).available, true);
  // The answer `--version` would now give is too old: an unchanged executable is not asked again.
  fs.writeFileSync(`${executable}.version`, "0.44.1\n");
  assert.equal((await resolve()).available, true, "the remembered version answers for the same file");
  const later = new Date(Date.now() + 5_000);
  fs.utimesSync(executable, later, later);
  assert.equal((await resolve()).available, false, "a changed executable is asked again");
});

test("the editor's tool server starts from what this computer holds, never from a ref nothing publishes", () => {
  const { toolServerCommand } = require_("../../out/conversation/conversationBackend.js") as {
    toolServerCommand(options: {
      projectPath?: string;
      source: string;
      path?: string;
      platform?: NodeJS.Platform;
      pathExt?: string;
    }): { command: string; args: string[]; origin: string };
  };
  const root = path.resolve("..", "out/tests/tool-server-command");
  fs.rmSync(root, { recursive: true, force: true });
  // An install as an upgrade lays it out: a versioned runtime folder, and the entry on the executable path that links to it.
  const runtime = path.join(root, "runtimes", "1.0.0", "bin");
  const bin = path.join(root, "bin");
  for (const directory of [runtime, bin]) fs.mkdirSync(directory, { recursive: true });
  fs.copyFileSync(path.resolve("test/fixtures/fakeHost.ts"), path.join(runtime, "galaius"));
  fs.chmodSync(path.join(runtime, "galaius"), 0o700);
  fs.symlinkSync(path.join(runtime, "galaius"), path.join(bin, "galaius"));
  const source: string = JSON.parse(fs.readFileSync(path.resolve("package.json"), "utf8")).repository.url;

  for (const [name, options, expected] of [
    ["installed", { path: bin }, { command: path.join(bin, "galaius"), args: ["mcp"], origin: "local_path" }],
    ["installed, first of two", { path: [bin, runtime].join(path.delimiter) },
      { command: path.join(bin, "galaius"), args: ["mcp"], origin: "local_path" }],
    ["dev checkout named", { path: bin, projectPath: " /a/checkout " },
      { command: "uv", args: ["run", "--directory", "/a/checkout", "galaius", "mcp"], origin: "project_checkout" }],
    ["none installed", { path: "" },
      { command: "uvx", args: ["--from", `git+${source}`, "galaius", "mcp"], origin: "published_source" }],
    ["entry not executable", { path: path.join(root, "runtimes") },
      { command: "uvx", args: ["--from", `git+${source}`, "galaius", "mcp"], origin: "published_source" }],
  ] as const) {
    const resolved = toolServerCommand({ source, ...options });
    assert.deepEqual(resolved, expected, name);
    // The complaint: `@v<extension version>` names a tag the repository never cut, so uvx failed at its git step.
    assert.doesNotMatch(resolved.args.join(" "), /@v?\d/, `${name}: no version ref`);
  }
  // The entry, not the versioned program behind it: that folder is removed by a later upgrade.
  assert.notEqual(fs.realpathSync(path.join(bin, "galaius")), path.join(bin, "galaius"));
});
