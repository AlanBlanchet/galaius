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

const STUCK = "This page no longer responds. Start it again? The text you have not sent will be lost.";
const START_AGAIN = "Start again";
const WAIT = "Wait";

/** Watches `page` until VS Code disposes it. Its page stopped: `close` closes it, then `open` opens another in its place.
 *  Over words he typed that the page does not keep he is asked first, in a notification that takes no focus; « Wait »,
 *  or no answer, leaves the page as it is. */
export function pageAgain(page: Shown, close: () => void, open: () => void, log?: vscode.OutputChannel): void {
  const silence = new Silence();
  let asked = false;
  let gone = false;
  const again = (): void => {
    log?.appendLine("a page said nothing more for a minute: its webview is made again");
    close();
    setTimeout(open, OPENS_AFTER_MS);
  };
  const hears = page.webview.onDidReceiveMessage((said: { type?: unknown; writing?: unknown } | undefined) => {
    if (said?.type === ALIVE) silence.heard(said.writing === true);
  });
  const looks = setInterval(() => {
    const now = Date.now();
    if (asked) return silence.asking(now);
    const look = silence.look(now, page.visible && vscode.window.state.focused);
    if (look === "again") return again();
    if (look !== "ask") return;
    asked = true;
    log?.appendLine("a page said nothing more for a minute over words it does not keep: he is asked");
    void vscode.window.showWarningMessage(STUCK, START_AGAIN, WAIT).then((answer) => {
      asked = false;
      if (answer === START_AGAIN && !gone) again();
    });
  }, LOOKS_MS);
  // A look is never what keeps a process running: a host that has nothing else left to do ends.
  looks.unref?.();
  page.onDidDispose(() => {
    gone = true;
    clearInterval(looks);
    hears.dispose();
  });
}
