// Before a word is painted. A page kept on this device is of one sign-in: another one's, or none, and it is not read.
{
  const page = document.documentElement, keep = document.currentScript.dataset.keep, now = (document.cookie.match(/(?:^|; )galaius_copies=([^;]*)/) || [])[1] || "";
  try {
    page.dataset.theme = localStorage.getItem("galaius:theme") === "dark" ? "dark" : "light";
    // What another sign-in typed and did not send.
    for (const key of Object.keys(localStorage)) if (key.startsWith("galaius-draft ") && !(keep && key.startsWith(`galaius-draft ${keep} `))) localStorage.removeItem(key);
  } catch {}
  if (keep && keep !== now) {
    page.hidden = true;
    stop();
    const last = `galaius-again ${location.pathname}`, again = !sessionStorage.getItem(last);
    sessionStorage.setItem(last, "1");
    caches.delete("galaius-pages").catch(() => {}).then(() => again ? location.reload() : location.replace(new URL("../", location.href)));
  }
}
