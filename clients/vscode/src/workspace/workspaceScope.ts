/** Which workspace's agents the panel is showing.
 *
 *  The panel used to show every run on the machine, always. That is the right answer for nobody:
 *  open a folder and you want THAT folder's team, and when a team is running in another checkout
 *  you want to be able to go and look at it. So: default to where you are, switch to anywhere, or
 *  see all of them at once.
 */
import * as fs from "fs";
import * as path from "path";

import type { AgentRun } from "../agents/agents";

export type Scope =
  | { kind: "current" }
  | { kind: "all" }
  | { kind: "project"; name: string };

/** A repo root beats any package manifest inside it. */
const REPO_MARKERS = [".git", ".hg", ".svn"];
/** Only meaningful when nothing above is version-controlled at all. */
const PACKAGE_MARKERS = ["pyproject.toml", "package.json", "Cargo.toml", "go.mod"];

/** The project a directory belongs to — the enclosing REPOSITORY, by name.
 *
 *  Deliberately the same rule as galaius.agents.registry.project_for, which is what actually
 *  stamps project onto a run. If these two ever disagree, the panel filters on a name the
 *  registry never wrote and the folder you have open appears to have no agents at all.
 */
export function projectFor(dir: string): string {
  if (!dir) return "";
  let here: string;
  try {
    here = fs.realpathSync(path.resolve(dir));
  } catch {
    here = path.resolve(dir);
  }
  const chain: string[] = [];
  for (let d = here; ; d = path.dirname(d)) {
    chain.push(d);
    if (path.dirname(d) === d) break;
  }
  for (const markers of [REPO_MARKERS, PACKAGE_MARKERS]) {
    for (const candidate of chain) {
      if (markers.some((m) => fs.existsSync(path.join(candidate, m)))) {
        return path.basename(candidate);
      }
    }
  }
  return path.basename(here);
}

/** Every workspace that actually has agents, for the switcher. */
export function projectsOf(runs: readonly AgentRun[]): string[] {
  return [...new Set(runs.map((r) => r.project).filter((p): p is string => !!p))].sort();
}

/** The runs this scope is looking at. */
export function scopeRuns(
  runs: readonly AgentRun[],
  scope: Scope,
  currentProject: string,
  workspaceFolders: readonly string[] = [],
): AgentRun[] {
  if (scope.kind === "all") return [...runs];
  const wanted = scope.kind === "project" ? scope.name : currentProject;
  // No folder open, or one that resolves to nothing: scoping would hide every agent and leave an
  // empty panel that looks broken rather than filtered.
  if (!wanted) return [...runs];
  if (scope.kind === "current" && workspaceFolders.length > 0) {
    const roots = workspaceFolders.map(resolvePath);
    const rootsKey = roots.join("\0");
    return runs.filter((run) => {
      // A parent workspace can contain several repositories, each with its own project name. The
      // run's cwd is the only value that can answer whether it belongs to this folder tree.
      const cwd = run.cwd;
      if (cwd) return within(rootsKey, roots, cwd);
      // Older/foreign records can lack cwd; retain the previous project-name fallback for those.
      return run.project === wanted;
    });
  }
  return runs.filter((r) => r.project === wanted);
}

/** Each folder resolved once: thousands of runs share a few dozen working folders, and resolving every run's on each refresh
 *  took 6.8 s of the extension host's first 75 s (2026-11-30). A folder moved or relinked while the editor runs is read
 *  again once the cache is dropped at its bound. */
const resolved = new Map<string, string>();
const RESOLVED_BOUND = 4096;

function resolvePath(value: string): string {
  let real = resolved.get(value);
  if (real !== undefined) return real;
  try {
    real = fs.realpathSync(path.resolve(value));
  } catch {
    real = path.resolve(value);
  }
  if (resolved.size >= RESOLVED_BOUND) resolved.clear();
  resolved.set(value, real);
  return real;
}

/** Each working folder placed once per set of workspace roots: thousands of runs share a few dozen folders, and placing
 *  every run's on each refresh was the idle panel's longest work (50 to 80 ms, 2026-11-30). */
const placed = new Map<string, boolean>();

function within(rootsKey: string, roots: readonly string[], cwd: string): boolean {
  const key = `${rootsKey}\u0001${cwd}`;
  let inside = placed.get(key);
  if (inside === undefined) {
    inside = roots.some((root) => isWithin(root, cwd));
    if (placed.size >= RESOLVED_BOUND) placed.clear();
    placed.set(key, inside);
  }
  return inside;
}

function isWithin(root: string, candidate: string): boolean {
  const relative = path.relative(root, resolvePath(candidate));
  return relative === "" || (relative !== ".." && !relative.startsWith(`..${path.sep}`)
    && !path.isAbsolute(relative));
}

/** What the panel is showing, in the words the title bar uses. */
export function describeScope(scope: Scope, currentProject: string): string {
  if (scope.kind === "all") return "all workspaces";
  if (scope.kind === "project") return scope.name;
  return currentProject || "all workspaces";
}


export interface ScopeChoice {
  label: string;
  detail?: string;
  scope: Scope;
}

/** What the workspace switcher offers, in order.
 *
 *  The folder you have open comes first — it's what you want nearly every time; "all" second,
 *  the other habitual answer; then every other workspace that has agents, the case he actually
 *  hit — a team running in a checkout he wasn't in, with no way to go and look at it.
 */
export function scopeChoices(runs: readonly AgentRun[], currentProject: string): ScopeChoice[] {
  const out: ScopeChoice[] = [];
  if (currentProject) out.push({ label: currentProject, detail: "this folder", scope: { kind: "current" } });
  out.push({ label: "All workspaces", scope: { kind: "all" } });
  for (const name of projectsOf(runs)) {
    if (name === currentProject) continue;
    out.push({ label: name, scope: { kind: "project", name } });
  }
  return out;
}
