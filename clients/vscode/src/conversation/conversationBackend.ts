import { execFile } from "node:child_process";
import * as fs from "node:fs";
import * as path from "node:path";
import { extensionManifest } from "../paths.ts";

export type ConversationBackend =
  | { available: true; command: string; args: string[]; origin: "project_checkout" | "local_path" }
  | { available: false; reason: string };

export interface ConversationBackendOptions {
  projectPath?: string;
  /** The oldest galaius whose conversation bridge this extension speaks; any later one of the same major is taken. */
  minimumVersion: string;
  workspaceRoot: string;
  path?: string;
  platform?: NodeJS.Platform;
  pathExt?: string;
  /** Versions read on earlier starts (the editor's global state). Each `--version` is a Python start, 1.4 to 3 s under load. */
  versions?: VersionMemory;
}

/** The slice of a VS Code `Memento` the version memory uses. */
export interface VersionMemory {
  get<T>(key: string): T | undefined;
  update(key: string, value: unknown): PromiseLike<void>;
}

const VERSIONS_KEY = "galaius.conversation.runtimeVersions";

/** The executable's identity on disk: an install or upgrade replaces the file (a new runtime folder behind the PATH link), so a
 *  version read for this stamp stays true until the stamp changes. */
function fileStamp(command: string): string | undefined {
  try {
    const facts = fs.statSync(command);
    return `${facts.ino}:${facts.size}:${facts.mtimeMs}`;
  } catch { return undefined; }
}

async function rememberedVersionOf(command: string, memory: VersionMemory | undefined): Promise<string | undefined> {
  const stamp = fileStamp(command);
  const known = memory?.get<Record<string, { stamp: string; version: string }>>(VERSIONS_KEY) ?? {};
  if (stamp && known[command]?.stamp === stamp) return known[command].version;
  const version = await versionOf(command);
  if (memory && stamp && version) await memory.update(VERSIONS_KEY, { [command]: { stamp, version } });
  return version;
}

/** The manifest's `galaiusRuntime.minimum`, else the extension's own version. An exact match on the version left the side bar
 *  without its bridge each time the runtime moved ahead of the installed extension (0.44.3 against 0.44.2, 2026-12-01). */
export function conversationRuntimeMinimum(): string {
  try {
    const manifest = JSON.parse(fs.readFileSync(extensionManifest(), "utf8"));
    const minimum = manifest.galaiusRuntime?.minimum;
    if (typeof minimum === "string" && SEMVER.test(minimum)) return minimum;
    return typeof manifest.version === "string" ? manifest.version : "";
  } catch { return ""; }
}

const SEMVER = /^(\d+)\.(\d+)\.(\d+)$/;

/** A runtime the bridge works with: the minimum's major, at or above the minimum (the server's own floor on galaius). */
export function runtimeCompatible(found: string | undefined, minimum: string): boolean {
  const have = found?.match(SEMVER)?.slice(1).map(Number);
  const need = minimum.match(SEMVER)?.slice(1).map(Number);
  if (!have || !need || have[0] !== need[0]) return false;
  return have[1] !== need[1] ? have[1] > need[1] : have[2] >= need[2];
}

/** The CLI is a Python start: 1.4 to 3.0 s on a loaded machine (load 17, 2026-12-01), so 3 s timed out about one start in
 *  three and the side bar lost its bridge as "could not be verified". The bound every other CLI call has. */
const VERSION_TIMEOUT_MS = 10_000;

const versionOf = (command: string): Promise<string | undefined> => new Promise((resolve) => {
  execFile(command, ["--version"], { timeout: VERSION_TIMEOUT_MS, windowsHide: true }, (error, stdout) => {
    if (error) resolve(undefined);
    else resolve(stdout.match(/\d+\.\d+\.\d+/)?.[0]);
  });
});

function canonicalDirectory(value: string): string | undefined {
  try {
    const canonical = fs.realpathSync(value);
    return fs.statSync(canonical).isDirectory() ? canonical : undefined;
  } catch { return undefined; }
}

function executableCandidates(
  searchPath: string,
  platform: NodeJS.Platform,
  pathExt: string,
): string[] {
  const extensions = platform === "win32" ? pathExt.split(";").filter(Boolean) : [""];
  const delimiter = platform === "win32" ? ";" : ":";
  const candidates: string[] = [];
  const seen = new Set<string>();
  for (const directory of searchPath.split(delimiter).filter(path.isAbsolute)) {
    for (const extension of extensions) {
      const candidate = path.join(directory, `galaius${extension}`);
      try {
        fs.accessSync(candidate, fs.constants.X_OK);
        const canonical = fs.realpathSync(candidate);
        if (!fs.statSync(canonical).isFile() || seen.has(canonical)) continue;
        fs.accessSync(canonical, fs.constants.X_OK);
        seen.add(canonical);
        candidates.push(canonical);
      } catch { /* keep searching the inherited executable path */ }
    }
  }
  return candidates;
}

export async function resolveConversationBackend(
  options: ConversationBackendOptions,
): Promise<ConversationBackend> {
  const workspaceRoot = canonicalDirectory(options.workspaceRoot);
  if (!workspaceRoot) {
    return { available: false, reason: "The configured workspace directory is unavailable. Choose an existing directory, then reload the window." };
  }
  const args = ["agents", "console", "--workspace-root", workspaceRoot];
  if (options.projectPath?.trim()) {
    const projectPath = canonicalDirectory(options.projectPath.trim());
    if (!projectPath) {
      return { available: false, reason: "The configured project directory is unavailable. Choose an existing directory, then reload the window." };
    }
    return {
      available: true,
      command: "uv",
      args: ["run", "--directory", projectPath, "galaius", ...args],
      origin: "project_checkout",
    };
  }
  const candidates = executableCandidates(
    options.path ?? process.env.PATH ?? "",
    options.platform ?? process.platform,
    options.pathExt ?? process.env.PATHEXT ?? ".EXE;.CMD;.BAT",
  );
  if (candidates.length === 0) {
    return { available: false, reason: `Install galaius ${options.minimumVersion} or newer, then reload the window.` };
  }
  let observedVersion: string | undefined;
  for (const command of candidates) {
    const foundVersion = await rememberedVersionOf(command, options.versions);
    observedVersion ??= foundVersion;
    if (runtimeCompatible(foundVersion, options.minimumVersion)) return { available: true, command, args, origin: "local_path" };
  }
  const found = observedVersion ? `Found ${observedVersion}; ` : "The installed version could not be verified; ";
  return {
    available: false,
    reason: `${found}galaius ${options.minimumVersion} or a later ${options.minimumVersion.split(".")[0]}.x is required. Update it, then reload the window.`,
  };
}
