/** The TEAM view — the workplace you watch your agents work in.
 *
 *  An editor tab, not a side-bar section: a room full of people needs width, and the point is to
 *  leave it open on a second monitor and glance at it. The side bar keeps the list and the chat.
 *
 *  This file is the HOST only — it assembles a TeamState from the registry and hands it to the
 *  renderer. The drawing lives in webview/workplace/, so the visual can be reworked without
 *  touching the data, and the data can be fixed without touching the visual.
 */
import * as fs from "fs";
import * as vscode from "vscode";

import { recentActivity, readAgentMessages, readAgentRuns, isShownFile, onRegistryChange, type AgentRun } from "../agents/agents";
import { buildTeam } from "../team/teamState";
import { selectedRunId } from "./workplaceMessage";
import { renderScene, renderWorkplace } from "./workplaceView";
import type { TeamState } from "../team/team";
import { scopeStore } from "../workspace/scopeStore";
import { facultiesOf, parseCapabilities } from "../competence/capabilities";
import { companyOf, readOrg } from "../team/org";
import { claimColumn, nextColumn, releaseColumn } from "../view/panelColumn";
import { buildRail, railRoute } from "../view/rail";
import { ROSTER_VIEWS, modelsOnScreen, railBody, railScript, railStyle,
  type RosterView } from "../view/railHtml";
import { shortCompetence } from "../competence/competence";
import { CompetenceStore } from "../competence/competenceStore";
import { actionsFor } from "../agents/agentActions";
import { agentLabel, conversationTitle, roleOf } from "../team/roster";
import { voiceOf } from "../view/statusLanguage";
import { lastObservedAt } from "../team/teamState";
import { describeScope, projectFor } from "../workspace/workspaceScope";
import { pageAgain } from "../view/pageAgain";
import { saysAlive } from "../view/pageAlive";

export class WorkplacePanel {
  private static current: WorkplacePanel | undefined;
  /** What each model is measured at — the one store every surface shares. */
  private readonly measured = new CompetenceStore();
  private watcher: { dispose(): void } | undefined;
  /** Whether the reader has the History fold open: its rows are built and sent only then. */
  private historyOpen = false;
  /** What the reader searches the history for. */
  private historyQuery = "";
  /** Whether the first frame's cold reads were done ahead of it. */
  private warmed = false;
  /** A frame is being painted, and another was asked for meanwhile. */
  private painting = false;
  private paintAgain = false;
  /** How long the last frame took, and when it ended. */
  private renderMs = 0;
  private renderedAt = 0;
  private timer: ReturnType<typeof setTimeout> | undefined;

  private constructor(
    private readonly panel: vscode.WebviewPanel,
    private readonly log: vscode.OutputChannel,
    /** Where a UI preference is remembered between windows. */
    private readonly store?: vscode.Memento,
  ) {
    this.panel.onDidDispose(() => this.dispose());
    // Its page stopped (pageAlive.ts): this panel is closed and another opened in its place.
    pageAgain(this.panel, () => this.panel.dispose(), () => WorkplacePanel.show(this.log, this.store), this.log);
    // One column for galaius's surfaces: a new one joins the group its siblings already
    // hold rather than opening yet another beside your code.
    claimColumn("workplace", this.panel.viewColumn);
    // A click in the room aims the side-bar Chat at that agent: the workplace is where you SEE
    // the team, the chat is where you talk to one of them, and this is the seam between.
    this.panel.webview.onDidReceiveMessage((msg) => {
      // The roster's view chooser. Handled before anything else because it is the one message
      // that is a PREFERENCE rather than a navigation: it changes how the list looks and nothing
      // about where you are in it.
      const view = (msg as { type?: string; view?: string } | null)?.type === "rosterView"
        ? (msg as { view?: string }).view : undefined;
      if (view) { void this.chooseView(view as RosterView); return; }
      const history = msg as { type?: string; open?: unknown; query?: unknown } | null;
      if (history?.type === "history" && typeof history.open === "boolean") {
        if (history.open !== this.historyOpen) {
          this.historyOpen = history.open;
          void this.panel.webview.postMessage({ type: "roster", html: this.roster() });
        }
        return;
      }
      if (history?.type === "historySearch" && typeof history.query === "string") {
        const query = history.query.slice(0, 200);  // untrusted: it arrives from a webview
        if (query !== this.historyQuery) {
          this.historyQuery = query;
          if (this.historyOpen) void this.panel.webview.postMessage({ type: "roster", html: this.roster() });
        }
        return;
      }
      // Two shapes on purpose: select/run_id is what the pixel-art scene posts, focus/runId what
      // the plain fallback does. Accepting only one was why clicking a sprite did nothing at all
      // — the hook was there, the two halves just never agreed on the word.
      const runId = selectedRunId(msg);
      if (runId) {
        // A character IS an agent now, so clicking one opens that agent and the errands it was
        // given, rather than dropping you into whichever single run happened to speak for it.
        // A READY character has no real run behind it — its id names the agent directly.
        if (runId.startsWith("decl:")) {
          void vscode.commands.executeCommand("galaius.agents.agent", runId.slice(5));
          return;
        }
        const run = readAgentRuns().find((r) => r.run_id === runId);
        const company = companyOf(readOrg()) ?? undefined;
        const who = run ? roleOf(run as never, company) : null;
        if (who && !who.plain) void vscode.commands.executeCommand("galaius.agents.agent", who.id);
        else void vscode.commands.executeCommand("galaius.agents.chat", runId);
        return;
      }
      // The roster shares this document now, so its buttons arrive here too. Routed through the
      // same railRoute the side-bar view used, so what a row can do is decided in one place and
      // an untrusted message still cannot name an arbitrary command.
      railRoute(msg, {
        run: (command) => void vscode.commands.executeCommand(command),
        // A row is a COLLEAGUE, so clicking it goes where clicking his character goes: the
        // agent and its errands. Dropping straight into one run was exactly the navigation
        // the sprite handler above already rejects; a conversation is one level deeper.
        // Drilled-in rows ARE conversations, and your own sessions have no agent to open.
        open: (id) => {
          const run = readAgentRuns().find((r) => r.run_id === id);
          if (run && run.status !== "foreign" && !this.inside) {
            const company = companyOf(readOrg()) ?? undefined;
            const who = roleOf(run as never, company);
            if (!who.plain) {
              void vscode.commands.executeCommand("galaius.agents.agent", who.id);
              return;
            }
          }
          void vscode.commands.executeCommand("galaius.agents.chat", id);
        },
        agent: (id) => {
          this.inside = id;
          this.pushRoster();
          // "on the sidepanel, we should be able to view what TASKS an agent was given" — clicking
          // the role opens that depth beside the room rather than only narrowing the list here.
          if (id) void vscode.commands.executeCommand("galaius.agents.agent", id);
        },
        act: (command, id) => {
          const run = readAgentRuns().find((r) => r.run_id === id);
          if (run) void vscode.commands.executeCommand(command, { run });
        },
      });
    });
    this.watch();
    this.render();
  }

  /** Where the chosen roster view is remembered. "store in configs (cache) so it reuses the same
   *  next time" — the same memento the agents tree already keeps its grouping in, so a preference
   *  survives a window close without inventing a second place for UI state to live. */
  private static readonly VIEW_KEY = "galaius.workplace.rosterView";

  /** The chosen view, this session at minimum. Held in a FIELD as well as the memento: with only
   *  this.store?.update(...) a missing memento made the whole chooser inert — the write was
   *  swallowed by the optional chaining, the getter fell back, and every click re-rendered the
   *  same view. A preference that cannot be persisted must still be honoured while the panel is
   *  open; silently doing nothing is the one behaviour worth ruling out. */
  private chosenView: RosterView | undefined;

  private get rosterView(): RosterView {
    const stored = this.chosenView ?? this.store?.get<RosterView>(WorkplacePanel.VIEW_KEY);
    return ROSTER_VIEWS.some((v) => v.id === stored) ? stored as RosterView : "grouped";
  }

  /** One panel, reused — opening it twice should focus the room, not stack tabs of it. */
  public static show(log: vscode.OutputChannel, state?: vscode.Memento): void {
    if (WorkplacePanel.current) {
      WorkplacePanel.current.panel.reveal();
      return;
    }
    const panel = vscode.window.createWebviewPanel(
      "galaius.workplace",
      "Galaius — Team",
      nextColumn() as vscode.ViewColumn,
      { enableScripts: true, retainContextWhenHidden: true },
    );
    WorkplacePanel.current = new WorkplacePanel(panel, log, state);
  }

  /** What an agent can do, from its own definition file — cached, because the file changes only
   *  when the definition is edited and the building re-renders constantly. */
  private static readonly FACULTIES = new Map<string, string[]>();

  /** Everyone in the building right now, placed by what they are doing. */
  /** One frame's inputs, read once and shared by the room and the roster: each read alone walks every run in scope. */
  private frame(): { runs: AgentRun[]; org: ReturnType<typeof readOrg> } {
    const org = readOrg();
    return { runs: WorkplacePanel.withDeclared(scopeStore()?.runs() ?? readAgentRuns(), org), org };
  }

  private state(
    { runs, org } = this.frame(),
    stepsOf: (runId: string) => ReturnType<typeof recentActivity> = (runId) => recentActivity(runId, STEP_WINDOW),
    facultiesFor: (path: string | null | undefined) => string[] = (path) => WorkplacePanel.facultiesOfDefinition(path),
  ): TeamState {
    // Read once per frame: asked per run, the org (built from the workspace's agent graph) took 23 s of one minute (2026-11-30).
    const company = companyOf(org) ?? undefined;
    return buildTeam(
      runs as never,
      // The whole recent window, not one event: the vendor emits housekeeping constantly, and a
      // finished worker's room is found by walking back to the last thing it actually did.
      stepsOf,
      Date.now() / 1000,
      readAgentMessages() as never,
      // What each one can DO, read from its own definition file. The parsing lives in
      // capabilities.ts and the filesystem read lives HERE, at the edge, so teamState stays pure.
      (run) => facultiesFor(run.definition_path),
      // Which DOMAIN each one belongs to. The company file has declared these rooms all along —
      // Quality & Critics, Production & Makers, Research, Records, the Finance Desk — and nothing
      // placed anybody by them, so a finance agent stood among the code reviewers.
      (agent) => WorkplacePanel.departmentOf(org, agent),
      // WHO each run was held with. One body per agent: five sessions recorded as claude are the
      // coordinator five times, not five teammates, and an agent given three errands is one
      // colleague — which is what "I can see multiple 'claude' agents... they're all duplicates"
      // was looking at.
      (run) => identityOf(run, company),
    );
  }

  /** The department a definition is filed under, from the company file. Cached with the
   *  faculties, for the same reason: the file changes when someone edits the org, not per frame. */
  private static departmentOf(org: ReturnType<typeof readOrg>, agent: string): { id: string; room?: string | null } | null {
    if (!org) return null;
    const seat = org.agents.find((a) => a.name === agent);
    if (!seat?.department) return null;
    const dept = org.departments.find((d) => d.id === seat.department);
    return { id: seat.department, room: dept?.room ?? null };
  }

  /** Everything else is pure; the one filesystem read for capabilities lives here. */
  private static facultiesOfDefinition(path: string | null | undefined): string[] {
    if (!path) return [];
    const cached = WorkplacePanel.FACULTIES.get(path);
    if (cached) return cached;
    let found: string[] = [];
    try {
      found = facultiesOf(parseCapabilities(fs.readFileSync(path, "utf8")));
    } catch {
      found = []; // a moved or unreadable definition must not take the building down
    }
    WorkplacePanel.FACULTIES.set(path, found);
    return found;
  }

  /** Re-draw if the building is on screen — the workspace switcher has to reach it too, or the
   *  tree changes workspace and the building carries on showing the old team. */
  public static refreshIfOpen(): void {
    WorkplacePanel.current?.render();
  }

  /** Whether the document exists yet. Assigning webview.html REBUILDS it — every sprite becomes
   *  a new element, every running animation dies, and there is no clock — so it happens once. */
  private mounted = false;
  /** The agent whose conversations the roster is narrowed to, if you have gone into one. */
  private inside: string | null = null;

  /** The roster, as a fragment for the panel beside the room.
   *
   *  It used to be a side-bar view. "Your team and agents panel are still on the left side, whereas
   *  they should be in the big main panel somewhere" — the room and the roster are two views of one
   *  company, so they share a surface, and the side bar is left for the conversation.
   */
  private roster(frame = this.frame()): string {
    return this.rosterHtml(this.railOf(frame));
  }

  /** The roster's rows, decided: the half of the roster that walks every run in scope. */
  private railOf({ runs, org }: { runs: AgentRun[]; org: ReturnType<typeof readOrg> }): { rail: ReturnType<typeof buildRail>; company: NonNullable<ReturnType<typeof companyOf>> | undefined } {
    const company = companyOf(org) ?? undefined;
    const store = scopeStore();
    const folder = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
    const now = Date.now() / 1000;
    // Asked once per run per render: the rail ranks a bucket's errands by it inside a sort, and each ask read the run's whole
    // transcript (a minute of a frozen extension host over 5,900 runs, 2026-11-30).
    const idle = new Map<string, number>();
    const idleOf = (run: { run_id: string; status: string }): number => {
      if (run.status !== "running") return 0; // only a running errand's attention reads how long it has been quiet
      let seconds = idle.get(run.run_id);
      if (seconds === undefined) {
        seconds = Math.max(0, now - (lastObservedAt(recentActivity(run.run_id, 40)) ?? now));
        idle.set(run.run_id, seconds);
      }
      return seconds;
    };
    const rail = buildRail(
      runs,
      store ? describeScope(store.scope, folder ? projectFor(folder) : "") : "",
      // Idleness is time since the run was last OBSERVED doing something, not since it started.
      idleOf,
      undefined,
      this.inside ? { agent: this.inside, roleOf: (r) => roleOf(r as never, company).id } : undefined,
      // The same identity the MAP draws with — so the roster's rows are the sprites, one unit.
      (r) => identityOf(r, company),
      // The clock: old finishes fold to the ledger instead of resting on the surface — the
      // panel led with 8-day-old smoke probes while the living company sat below the fold.
      now,
    );
    return { rail, company };
  }

  /** The roster's rows, written. */
  private rosterHtml({ rail, company }: ReturnType<WorkplacePanel["railOf"]>): string {
    // Asked BY NAME, because every run names a model the ranking does not carry (sonnet,
    // claude-sonnet-5): only a named ask resolves it, and the board on disk fills the rest.
    this.ensureCompetence(modelsOnScreen(rail));
    return railBody(
      rail,
      voiceOf,
      (run) => conversationTitle(run as never),
      (run) => identityOf(run, company),
      (run) => actionsFor(run as never),
      (run) => {
        const model = (run as { model?: string }).model;
        const full = this.measured.competence(model);
        const text = shortCompetence(full);
        if (full && text) {
          return { text, title: `${model} — ${full} — one measure, never a verdict` };
        }
        // Never a bare blank: "could not ask" and "not ranked" look identical in an empty cell,
        // and the first of the two is a fact about this machine the reader can act on.
        return this.measured.unavailable
          ? { text: "—", title: this.measured.unavailable }
          : undefined;
      },
      (run) => (run as { model?: string }).model,
      this.rosterView,
      this.historyOpen ? { query: this.historyQuery } : false,
    );
  }

  /** Remember the view and repaint the roster alone — the choice is a preference, not a reason to
   *  rebuild the panel. */
  private async chooseView(view: RosterView): Promise<void> {
    if (!ROSTER_VIEWS.some((v) => v.id === view)) return;  // untrusted: it arrives from a webview
    this.chosenView = view;
    this.pushRoster();                      // the view changes whether or not it can be REMEMBERED
    await this.store?.update(WorkplacePanel.VIEW_KEY, view);
  }

  /** Asked once for every surface that shows a number; never awaited by a paint. */
  private ensureCompetence(models: readonly string[]): void {
    void this.measured.ensure(models).then((known) => {
      if (known) WorkplacePanel.refreshIfOpen();
    });
  }

  /** Repaint just the roster — going into an agent must not rebuild the room and restart every
   *  animation in it. */
  private pushRoster(): void {
    void this.panel.webview.postMessage({ type: "roster", html: this.roster() });
  }

  /** The whole declared company, as synthetic READY runs for every agent with no real errand.
   *
   *  "We don't have all the agents! Some other agents exist but aren't used... rooms for all
   *  areas... Even all the finance agents... In any projects." The world drew only agents WITH
   *  runs, so a 13-member Finance Desk rendered as an empty room. The company file declares the
   *  roster; the world seats it — project-independent, because the company exists whether or not
   *  this folder has asked it anything yet.
   */
  private static withDeclared(runs: readonly AgentRun[], org: ReturnType<typeof readOrg>): AgentRun[] {
    if (!org) return [...runs];
    const company = companyOf(org) ?? undefined;
    const present = new Set(runs.map((r) => identityOf(r, company).id));
    const ready = org.agents
      .filter((a) => !present.has(a.name))
      .map((a) => ({
        run_id: `decl:${a.name}`,
        provider: a.providers?.[0] ?? "claude",
        name: a.title ?? a.name,
        agent: a.name,
        status: "declared",
      } as unknown as import("../agents/agents").AgentRun));
    return [...runs, ...ready];
  }

  /** One frame at a time; a frame asked for meanwhile follows it, spaced like any other. */
  private render(): void {
    if (this.painting) {
      this.paintAgain = true;
      return;
    }
    this.painting = true;
    let busy = 0;
    void this.paint((ms) => { busy += ms; })
      .catch((err) => this.log.appendLine(`workplace render failed: ${err}`))
      .finally(() => {
        this.painting = false;
        this.renderedAt = performance.now();
        this.renderMs = busy;
        if (!this.paintAgain || WorkplacePanel.current !== this) return;
        this.paintAgain = false;
        clearTimeout(this.timer);
        this.timer = setTimeout(() => {
          this.timer = undefined;
          this.render();
        }, Math.max(150, 4 * this.renderMs));
      });
  }

  /** A frame in stages, each handing the extension host back before the next: the room, the roster's rows and their
   *  writing each walk every run in scope, and one block of all three held the host 100 to 150 ms with 5,900 runs
   *  (2026-11-30). Every stage reads the one snapshot taken first, so the room and the roster never disagree. */
  private async paint(spent: (ms: number) => void): Promise<void> {
    let since = performance.now();
    const turn = async (): Promise<boolean> => {
      spent(performance.now() - since);
      // A timer, not setImmediate: the stage after an immediate runs before the loop's timers do, so two stages ran as one block.
      await new Promise((resume) => setTimeout(resume, 0));
      since = performance.now();
      return WorkplacePanel.current === this; // closed meanwhile: nothing more to paint
    };
    const frame = this.frame();
    if (!await turn()) return;
    if (!this.warmed) {
      // The first frame reads every speaking run's transcript tail and every definition cold: 300 ms in one block on
      // opening (tester round 2). A dry run of the room names what it will read; it is read first, in slices.
      const asked = new Set<string>(frame.runs.filter((run) => run.status === "running").map((run) => run.run_id));
      const definitions = new Set<string>();
      this.state(frame, (runId) => { asked.add(runId); return []; }, (path) => { if (path) definitions.add(path); return []; });
      if (!await turn()) return;
      let slice = performance.now();
      for (const read of [...[...asked].map((runId) => () => recentActivity(runId, STEP_WINDOW)),
                          ...[...definitions].map((path) => () => WorkplacePanel.facultiesOfDefinition(path))]) {
        read();
        if (performance.now() - slice > 8) {
          if (!await turn()) return;
          slice = performance.now();
        }
      }
      if (!await turn()) return;
      this.warmed = true;
    }
    const state = this.state(frame);
    if (!await turn()) return;
    // Once the document is up, push the new scene into it instead of replacing it. This is the
    // difference between a slideshow and something you can watch: the engine keeps each body's
    // position and facing across the update, so a worker whose room changed WALKS there rather
    // than appearing in it.
    if (this.mounted) {
      const html = renderScene(state, this.log);
      if (html !== null) {
        void this.panel.webview.postMessage({ type: "team", html, state });
        if (!await turn()) return;
        const rows = this.railOf(frame);
        if (!await turn()) return;
        void this.panel.webview.postMessage({ type: "roster", html: this.rosterHtml(rows) });
        spent(performance.now() - since);
        return;
      }
      // No scene renderer (an old or broken bundle): fall back to rebuilding rather than freezing.
      this.mounted = false;
    }
    const rows = this.railOf(frame);
    if (!await turn()) return;
    try {
      this.panel.webview.html = saysAlive(renderWorkplace(state, nonce(), this.log, {
        style: railStyle(), body: this.rosterHtml(rows), script: railScript(),
      }));
      this.mounted = true;
      // Straight after a rebuild, or the engine sits on the shell's snapshot until the next
      // registry write — which on a quiet team is minutes of a still picture.
      void this.panel.webview.postMessage({ type: "team", html: renderScene(state, this.log), state });
    } catch (err) {
      this.log.appendLine(`workplace render failed: ${err}`);
      this.panel.webview.html = `<!DOCTYPE html><body>${String(err)}</body>`;
      this.mounted = false;
    }
    spent(performance.now() - since);
  }

  /** Follow the registry so the room moves as the team works. Short debounce on purpose: this is
   *  meant to be watched, and a second of lag reads as a frozen picture. */
  private watch(): void {
    this.watcher = onRegistryChange((name) => {
      if (name && !isShownFile(name)) return;
      // One frame pending at a time, started no sooner than four times the last frame's length after it ended: runs writing
      // every few milliseconds never keep the extension host painting back to back (1.4 s frames every 1.5 s, 2026-11-30).
      if (this.timer !== undefined) return;
      const rest = Math.max(150, this.renderedAt + 4 * this.renderMs - performance.now());
      this.timer = setTimeout(() => {
        this.timer = undefined;
        this.render();
      }, rest);
    });
  }

  private dispose(): void {
    releaseColumn("workplace");
    clearTimeout(this.timer);
    this.watcher?.dispose();
    this.watcher = undefined;
    WorkplacePanel.current = undefined;
  }
}

//: How far back to look for the step that says what someone is doing. Enough to see past a run
//: of housekeeping lines, small enough that a busy registry stays cheap to read per refresh.
const STEP_WINDOW = 12;

/** A fresh nonce per render: the CSP admits only scripts carrying it. */
function nonce(): string {
  return Math.random().toString(36).slice(2) + Date.now().toString(36);
}

/** Who held a run, as the room and the roster name it, kept per record while the company is the same: every frame asked it
 *  of each of thousands of runs several times over (2026-11-30). A record that changes is a new object, so it is asked again. */
const identities = new WeakMap<object, { company: string; id: string; label: string }>();

const companyKeys = new WeakMap<object, string>();

function identityOf(run: object, company: ReturnType<typeof companyOf> | undefined): { id: string; label: string } {
  let key = company ? companyKeys.get(company) : "";
  if (key === undefined && company) {
    key = `${company.coordinator.id}\u0000${company.coordinator.title}\u0000${company.binaries.join("\u0000")}`;
    companyKeys.set(company, key);
  }
  key ??= "";
  const known = identities.get(run);
  if (known?.company === key) return known;
  const identity = { company: key, id: roleOf(run as never, company ?? undefined).id, label: agentLabel(run as never, company ?? undefined) };
  identities.set(run, identity);
  return identity;
}
