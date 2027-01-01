/* A webview whose page stopped (its process ended, its script never ends) draws nothing more and says nothing, and VS Code
 * leaves it as it is: a panel that stays dead in front of him. So every page of the extension says it is alive every few
 * seconds (`saysAlive` puts those lines in its document), and the extension makes the webview again once a page that had
 * said so has been silent for a minute in front of him (`Silence`; wired in pageAgain.ts).
 *
 * Writing a page's document again does not bring it back: the frame VS Code would hand it to runs in the process that
 * stopped (seen in VS Code 1.135: the panel stays flat grey). The webview itself is made again: a panel is closed and
 * another opened; a side-bar view is VS Code's to make, which it does when the view's `when` key goes off and on.
 *
 * No `vscode` import here: these two are plain, and tested as such. */

/** The message a living page sends. */
export const ALIVE = "galaius-alive";
/** How often a page says it, and how often the extension looks (ms). */
export const LOOKS_MS = 5_000;
/** How late a look may come and still count (ms): later, the extension's own loop was not served either, and its look
 *  says nothing of the page. */
export const LATE_MS = 1_000;
/** How long a page has to be silent in front of him before it is made again (ms). A busy computer makes a page many
 *  seconds late without it being stopped. */
export const SILENT_MS = 60_000;

/** What the page runs before anything else of its own. It takes VS Code's door once and hands the same one to the page's
 *  script (VS Code gives it out only once). `writing`: a text area he typed in holds words found nowhere in the state
 *  the page keeps (`setState`): making the page again would lose them. */
const SCRIPT = `(()=>{const api=acquireVsCodeApi();window.acquireVsCodeApi=()=>api;const typed=new Set();
addEventListener("input",event=>{if(event.isTrusted&&event.target instanceof HTMLTextAreaElement)typed.add(event.target)},true);
const writing=()=>{let kept="";try{kept=JSON.stringify(api.getState()??null)}catch{}for(const box of typed){const text=box.isConnected?box.value.trim():"";if(!text)typed.delete(box);else if(!kept.includes(JSON.stringify(text).slice(1,-1)))return true}return false};
const say=()=>api.postMessage({type:${JSON.stringify(ALIVE)},writing:writing()});say();setInterval(say,${LOOKS_MS})})();`;

/** `html` with those lines before its first script, under the document's own nonce. A document without a script says
 *  nothing and is never made again. */
export function saysAlive(html: string): string {
  const first = html.search(/<script[\s>]/i);
  if (first < 0) return html;
  const nonce = /'nonce-([^']+)'/.exec(html)?.[1];
  return `${html.slice(0, first)}<script${nonce ? ` nonce="${nonce}"` : ""}>${SCRIPT}</script>\n${html.slice(first)}`;
}

/** What a look at a page finds. */
export type Look = "wait" | "again" | "ask";

/** How long a page has been silent in front of him. */
export class Silence {
  private silent: number | undefined;
  private looked: number | undefined;
  private writing = false;

  /** The page said it is alive. */
  heard(writing: boolean): void {
    this.silent = 0;
    this.writing = writing;
  }

  /** One look, every `LOOKS_MS`. `watched`: the page is in front of him (shown, in the window he is in). « again »: make
   *  the webview again, and once more each minute it stays silent after that (the webview was not made again). « ask »:
   *  it holds words he is writing that the page does not keep, so he is asked first, and again only after as long of the
   *  same. Never a page that has not said it is alive once (its lines did not run: nothing is known of it). */
  look(now: number, watched: boolean): Look {
    const since = this.looked === undefined ? Infinity : now - this.looked;
    this.looked = now;
    if (this.silent === undefined) return "wait";
    if (!watched) {
      this.silent = 0;
      return "wait";
    }
    if (since <= LOOKS_MS + LATE_MS) this.silent += since;
    if (this.silent < SILENT_MS) return "wait";
    this.silent = 0;
    return this.writing ? "ask" : "again";
  }

  /** He is being asked about it: nothing counts until he has answered. */
  asking(now: number): void {
    this.looked = now;
    if (this.silent !== undefined) this.silent = 0;
  }
}
