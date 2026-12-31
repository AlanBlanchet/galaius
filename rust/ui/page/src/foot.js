// The page's program, once its words are shown; then the copy kept on the device.
{
  const page = document.documentElement, screen = document.getElementById("screen"), { keep, version, script, program, worker, scope, today, facts } = screen.dataset;
  // The box he writes in is there from the start, or only while something is answered in it.
  const box = () => screen.querySelector("textarea"), scroll = document.getElementById("scroll"), holds = (id) => Boolean(document.getElementById(id)?.firstChild);
  const tag = () => (document.cookie.match(/(?:^|; )galaius_copies=([^;]*)/) || [])[1] || "";
  // A phone's keyboard takes its room from the page, not over it.
  if (window.visualViewport) visualViewport.onresize = () => { page.style.setProperty("--high", `${visualViewport.height}px`); scrollTo(0, 0); };
  // A browser that does not grow a box with its words.
  if (!CSS.supports("field-sizing", "content")) {
    const grow = ({ target }) => { if (target.tagName === "TEXTAREA") { target.style.height = "0"; target.style.height = `${target.scrollHeight}px`; } };
    for (const what of ["input", "written"]) screen.addEventListener(what, grow, true);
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
    if (event.target.tagName !== "TEXTAREA" || event.key !== "Enter" || event.shiftKey || event.isComposing) return;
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
    const { run } = JSON.parse(facts), typed = box()?.value;
    if (keep && run && typed) try { localStorage.setItem(`galaius-draft ${keep} ${run}`, typed); } catch {}
    const said = `galaius-lost ${version}`, again = !sessionStorage.getItem(said);
    sessionStorage.setItem(said, "1");
    await Promise.all(["galaius-pages", "galaius-files"].map((kept) => caches.delete(kept))).catch(() => {});
    if (again) location.reload(); else location.replace(today);
  };
  const keeps = async () => {
    const workers = navigator.serviceWorker;
    if (!keep || !worker || !workers) return;
    let next = false;
    const still = () => Math.abs(scroll.scrollTop) < 24 && !box()?.value && getSelection().isCollapsed && !holds("over") && !holds("joined");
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
  // His voice as a server reads it: a WAV, one channel, 16 kHz, from `starts` to `ends`.
  let ended = () => {};
  globalThis.voice = {
    ends: () => ended(),
    async starts() {
      const sound = await navigator.mediaDevices.getUserMedia({ audio: true }), recorder = new MediaRecorder(sound), parts = [];
      const whole = new Promise((done) => { recorder.onstop = done; });
      recorder.ondataavailable = ({ data }) => parts.push(data);
      ended = () => recorder.state === "inactive" || recorder.stop();
      recorder.start();
      await whole;
      for (const track of sound.getTracks()) track.stop();
      const heard = (await new OfflineAudioContext(1, 1, 16000).decodeAudioData(await new Blob(parts).arrayBuffer())).getChannelData(0);
      const wav = new DataView(new ArrayBuffer(44 + heard.length * 2)), says = (at, words) => [...words].forEach((letter, place) => wav.setUint8(at + place, letter.charCodeAt(0)));
      says(0, "RIFF"); says(8, "WAVEfmt "); says(36, "data");
      for (const [at, value] of [[4, 36 + heard.length * 2], [16, 16], [24, 16000], [28, 32000], [40, heard.length * 2]]) wav.setUint32(at, value, true);
      for (const [at, value] of [[20, 1], [22, 1], [32, 2], [34, 16]]) wav.setUint16(at, value, true);
      heard.forEach((value, at) => wav.setInt16(44 + at * 2, Math.max(-1, Math.min(1, value)) * 32767, true));
      return new Uint8Array(wav.buffer);
    },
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
