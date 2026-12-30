/* The extension's own handler for a webview whose page stopped (pageAlive.ts says how it is known). */
import * as vscode from "vscode";
import { ALIVE, LOOKS_MS, Silence } from "./pageAlive";

/** A webview view or panel, as far as this needs it. */
export interface Shown {
  readonly webview: vscode.Webview;
  readonly visible: boolean;
  readonly onDidDispose: vscode.Event<void>;
}

/** How long after a stopped panel is closed another is opened (ms). VS Code gives a panel of the same kind the process
 *  the last one had for as long as that process stands: opened at once after a page that answers nothing more, the new
 *  panel is in the same stuck process and stays empty (seen in VS Code 1.135). A process left without a page is let go
 *  within moments. */
const OPENS_AFTER_MS = 3_000;

/** Watches `page` until VS Code disposes it. Its page stopped: `close` closes it, then `open` opens another in its place. */
export function pageAgain(page: Shown, close: () => void, open: () => void, log?: vscode.OutputChannel): void {
  const silence = new Silence();
  const hears = page.webview.onDidReceiveMessage((said: { type?: unknown; writing?: unknown } | undefined) => {
    if (said?.type === ALIVE) silence.heard(said.writing === true);
  });
  const looks = setInterval(() => {
    if (!silence.look(Date.now(), page.visible && vscode.window.state.focused)) return;
    log?.appendLine("a page said nothing more for a minute: its webview is made again");
    close();
    setTimeout(open, OPENS_AFTER_MS);
  }, LOOKS_MS);
  page.onDidDispose(() => {
    clearInterval(looks);
    hears.dispose();
  });
}
