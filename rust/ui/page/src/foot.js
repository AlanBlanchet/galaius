// The page's program, once its words are shown; then the copy kept on the device.
{
  const page = document.documentElement, screen = document.getElementById("screen"), { keep, version, script, program, worker, scope, today, facts } = screen.dataset;
  const field = document.querySelector("textarea"), scroll = document.getElementById("scroll");
  const tag = () => (document.cookie.match(/(?:^|; )galaius_copies=([^;]*)/) || [])[1] || "";
  // A phone's keyboard takes its room from the page, not over it.
  if (window.visualViewport) visualViewport.onresize = () => { page.style.setProperty("--high", `${visualViewport.height}px`); scrollTo(0, 0); };
  // A browser that does not grow a box with its words.
  if (field && !CSS.supports("field-sizing", "content")) {
    const grow = () => { field.style.height = "0"; field.style.height = `${field.scrollHeight}px`; };
    field.addEventListener("input", grow);
    field.addEventListener("written", grow);
  }
  // He signed out, or someone else signed in, elsewhere: his words leave this page too.
  const leavesHim = () => {
    if (page.hidden || !keep || tag() === keep) return;
    page.hidden = true;
    caches.delete("galaius-pages").catch(() => {}).then(() => location.reload());
  };
  for (const [on, what] of [[window, "focus"], [window, "pageshow"], [document, "visibilitychange"]]) on.addEventListener(what, leavesHim);
  setInterval(leavesHim, 2000);
  // What he presses before the program listens is pressed again once it does: the last press, or his message to send.
  let early = null;
  const presses = ({ target }) => { early = target.closest?.("[data-p]") ?? early; };
  const enters = (event) => {
    if (event.target !== field || event.key !== "Enter" || event.shiftKey || event.isComposing) return;
    event.preventDefault();
    early = screen.querySelector('[data-p^="send"]');
  };
  screen.addEventListener("click", presses);
  screen.addEventListener("keydown", enters);
  const pause = (time) => new Promise((done) => setTimeout(done, time));
  // He pressed something that leaves this page: its own reads stop then, and nothing is wrong with it.
  let leaving = 0;
  const leaves = () => { leaving = Date.now(); };
  addEventListener("beforeunload", leaves);
  document.addEventListener("click", ({ target }) => target.closest?.("a[href]") && leaves(), true);
  // The program does not start. With no network the words stay, and it waits; once the server answers, the page is asked
  // again, once, with what he typed; then the page before it.
  const lost = async () => {
    do await pause(1000); while (Date.now() - leaving < 10000 || !(await fetch(script).catch(() => null)));
    if (keep && field?.value) try { localStorage.setItem(`galaius-draft ${keep} ${JSON.parse(facts).run}`, field.value); } catch {}
    const said = `galaius-lost ${version}`, again = !sessionStorage.getItem(said);
    sessionStorage.setItem(said, "1");
    await Promise.all(["galaius-pages", "galaius-files"].map((kept) => caches.delete(kept))).catch(() => {});
    if (again) location.reload(); else location.replace(today);
  };
  const keeps = async () => {
    const workers = navigator.serviceWorker;
    if (!keep || !worker || !workers) return;
    let next = false;
    const still = () => scroll.scrollTop > -24 && !field?.value && getSelection().isCollapsed && !document.getElementById("over").firstChild && !document.getElementById("joined").firstChild;
    workers.onmessage = ({ data, ports }) => {
      if (data?.kind === "still") ports[0].postMessage(tag());
      if (data?.kind === "version" && data.version !== version) next = true;
    };
    document.addEventListener("visibilitychange", () => { if (next && document.hidden && still()) location.reload(); });
    await workers.register(worker, { scope, updateViaCache: "none" });
    const { active } = await workers.ready;
    // Kept only as the one who is signed in now.
    active.postMessage({ kind: "keep", tag: tag(), version });
  };
  requestAnimationFrame(() => setTimeout(async () => {
    try {
      const code = await import(script);
      await code.default({ module_or_path: program });
      performance.mark("ready");
      screen.removeEventListener("click", presses);
      screen.removeEventListener("keydown", enters);
      early?.click();
      sessionStorage.removeItem(`galaius-lost ${version}`);
      sessionStorage.removeItem(`galaius-again ${location.pathname}`);
    } catch (why) {
      console.error(why);
      return lost();
    }
    keeps().catch(() => {});
  }));
}
