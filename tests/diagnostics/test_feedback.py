"""report_issue records a report privately on this computer by default and never touches GitHub; only
a call that says the person asked (`public=True`) files a public issue: gh when authed, else a prefilled
issue link, else a local file + link. And it must NEVER raise — reporting a bug can't itself blow up."""

import pytest

import galaius.diagnostics.feedback as fb
from galaius.host.private_files import PRIVATE_FILES


@pytest.fixture(autouse=True)
def no_real_browser(monkeypatch, tmp_path):
    """Tests must never open an actual browser tab; pretend no browser is available unless
    a test installs its own capture. Returns the real opener for tests that exercise it.
    Nor do they read this computer's own list of private words."""
    monkeypatch.setattr(fb, "PRIVATE_TERMS", tmp_path / "private-terms")
    real = getattr(fb, "_open_browser", None)
    monkeypatch.setattr(fb, "_open_browser", lambda url: False, raising=False)
    return real


class _Ok:
    returncode = 0
    stdout = "https://github.com/AlanBlanchet/galaius/issues/42\n"


def test_files_github_issue_when_gh_available(monkeypatch):
    monkeypatch.setattr(fb.shutil, "which", lambda c: "/usr/bin/gh")
    monkeypatch.setattr(fb.subprocess, "run", lambda *a, **k: _Ok())
    out = fb.report("click times out on a canvas", "steps to reproduce…", "bug", public=True)
    assert "issues/42" in out


def test_kind_prefixes_title_and_appends_env_footer(monkeypatch):
    captured: dict = {}

    def fake_run(cmd, **k):
        captured["cmd"] = cmd
        return _Ok()

    monkeypatch.setattr(fb.shutil, "which", lambda c: "/usr/bin/gh")
    monkeypatch.setattr(fb.subprocess, "run", fake_run)
    fb.report("missing select_option", "would help", "limitation", public=True)
    cmd = captured["cmd"]
    assert cmd[cmd.index("--title") + 1].startswith("[limitation] ")
    body = cmd[cmd.index("--body") + 1]
    assert "galaius" in body and "Python" in body  # auto footer, no caller effort


def test_invalid_kind_becomes_feedback(monkeypatch):
    captured: dict = {}

    def fake_run(cmd, **k):
        captured["cmd"] = cmd
        return _Ok()

    monkeypatch.setattr(fb.shutil, "which", lambda c: "/usr/bin/gh")
    monkeypatch.setattr(fb.subprocess, "run", fake_run)
    fb.report("note", "body", "not-a-kind", public=True)
    assert captured["cmd"][captured["cmd"].index("--title") + 1].startswith("[feedback] ")


def test_falls_back_to_local_file_without_gh(monkeypatch, tmp_path):
    monkeypatch.setattr(fb.shutil, "which", lambda c: None)  # no gh
    monkeypatch.setattr(fb, "FEEDBACK_DIR", tmp_path / "feedback")
    out = fb.report("offline bug", "body text", public=True)
    files = list((tmp_path / "feedback").glob("*.md"))
    assert "Saved feedback locally" in out and len(files) == 1
    assert "offline bug" in files[0].read_text()


def test_never_raises_even_when_everything_fails(monkeypatch, tmp_path):
    monkeypatch.setattr(fb.shutil, "which", lambda c: "/usr/bin/gh")
    monkeypatch.setattr(fb.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(OSError("boom")))
    monkeypatch.setattr(fb, "FEEDBACK_DIR", tmp_path / "feedback")
    out = fb.report("x", "y", public=True)  # gh raises → local fallback still works
    assert "Saved feedback locally" in out


def test_gh_failure_reason_reaches_the_caller(monkeypatch, tmp_path):
    """A report that falls back must say WHY gh failed — a bare 'couldn't file to GitHub'
    leaves the agent (and the maintainer reading logs) nothing to act on. Seen in the wild:
    a real report fell back with no reason recorded."""

    class _Denied:
        returncode = 1
        stdout = ""
        stderr = "HTTP 403: Resource not accessible by integration"

    monkeypatch.setattr(fb.shutil, "which", lambda c: "/usr/bin/gh")
    monkeypatch.setattr(fb.subprocess, "run", lambda *a, **k: _Denied())
    monkeypatch.setattr(fb, "FEEDBACK_DIR", tmp_path / "feedback")
    out = fb.report("t", "b", public=True)
    assert "403" in out


def test_gh_never_inherits_stdin(monkeypatch, tmp_path):
    """In an MCP server, the parent's stdin IS the protocol pipe. gh must get DEVNULL —
    a child that reads inherited stdin can block until the timeout (then silently fall
    back) or, worse, swallow protocol bytes."""
    captured: dict = {}

    def fake_run(cmd, **k):
        captured.update(k)
        return _Ok()

    monkeypatch.setattr(fb.shutil, "which", lambda c: "/usr/bin/gh")
    monkeypatch.setattr(fb.subprocess, "run", fake_run)
    fb.report("t", "b", public=True)
    assert captured.get("stdin") == fb.subprocess.DEVNULL


def test_no_gh_returns_the_prefilled_issue_page_without_opening_it(monkeypatch, tmp_path):
    """Automated reporting returns an actionable URL but leaves navigation to the user."""
    opened: list[str] = []
    monkeypatch.setattr(fb.shutil, "which", lambda c: None)
    monkeypatch.setattr(fb, "_open_browser", lambda url: opened.append(url) or True)
    monkeypatch.setattr(fb, "FEEDBACK_DIR", tmp_path / "feedback")
    out = fb.report("crash on launch", "details here", public=True)
    assert opened == []
    assert f"https://github.com/{fb.REPO}/issues/new?" in out
    assert "crash%20on%20launch" in out
    assert "open" in out.lower() or "submit" in out.lower()


def test_gh_failure_returns_an_explicit_browser_action(monkeypatch, tmp_path):
    """A background report must never launch a browser without an explicit user gesture."""

    class _Denied:
        returncode = 1
        stdout = ""
        stderr = "gh: To get started with GitHub CLI, please run: gh auth login"

    opened: list[str] = []
    monkeypatch.setattr(fb.shutil, "which", lambda c: "/usr/bin/gh")
    monkeypatch.setattr(fb.subprocess, "run", lambda *a, **k: _Denied())
    monkeypatch.setattr(fb, "_open_browser", lambda url: opened.append(url) or True)
    monkeypatch.setattr(fb, "FEEDBACK_DIR", tmp_path / "feedback")
    out = fb.report("t", "b", public=True)
    assert opened == []
    assert f"https://github.com/{fb.REPO}/issues/new?" in out
    assert "open" in out.lower() or "submit" in out.lower()
    assert "gh auth login" in out  # the reason still reaches the caller


def test_fallback_offers_a_prefilled_issue_url(monkeypatch, tmp_path):
    """No gh AND no browser (headless/SSH): the report is saved locally and the message
    still carries the prefilled new-issue URL, so nothing is ever lost."""
    monkeypatch.setattr(fb.shutil, "which", lambda c: None)
    monkeypatch.setattr(fb, "FEEDBACK_DIR", tmp_path / "feedback")
    out = fb.report("crash on launch", "details here", public=True)
    assert f"https://github.com/{fb.REPO}/issues/new?" in out
    assert "crash%20on%20launch" in out
    assert "Saved feedback locally" in out


def test_browser_spawn_never_touches_our_stdio(monkeypatch, no_real_browser):
    """The browser opener runs inside an MCP stdio server: the spawned process must get
    DEVNULL for stdin/stdout/stderr (an inherited pipe = corrupted protocol), detached."""
    captured: dict = {}

    def fake_popen(cmd, **k):
        captured.update(k, cmd=cmd)
        return object()

    monkeypatch.setattr(fb.sys, "platform", "linux")  # pin the xdg-open branch everywhere
    monkeypatch.setattr(fb.shutil, "which", lambda c: f"/usr/bin/{c}")
    monkeypatch.setattr(fb.subprocess, "Popen", fake_popen)
    assert no_real_browser("https://example.com/x") is True
    assert captured["stdin"] == fb.subprocess.DEVNULL
    assert captured["stdout"] == fb.subprocess.DEVNULL
    assert captured["stderr"] == fb.subprocess.DEVNULL
    assert captured.get("start_new_session") is True


@pytest.mark.parametrize("huge", ["x" * 50_000, "\n " * 25_000], ids=["plain", "all-escaped"])
def test_prefilled_url_stays_valid_for_huge_bodies(monkeypatch, tmp_path, huge):
    """GitHub rejects multi-kB URLs; the ENCODED body is capped, and truncation never
    leaves a severed %XX escape — even when every char encodes to three."""
    monkeypatch.setattr(fb.shutil, "which", lambda c: None)
    monkeypatch.setattr(fb, "FEEDBACK_DIR", tmp_path / "feedback")
    out = fb.report("t", huge, public=True)
    url = next(w for w in out.split() if w.startswith("https://") and "/issues/new?" in w)
    assert len(url) < 8000
    assert "%" not in url[-3:] or len(url[url.rindex("%"):]) == 3  # any trailing escape is whole


def test_cli_report_command_sends_through_feedback(monkeypatch, capsys):
    """`galaius report` is the shell-accessible twin of the MCP report_issue tool, so any
    agent with a terminal can file feedback without an MCP connection."""
    from galaius.cli.commands import feedback as cli_feedback

    sent: dict = {}

    def fake_report(title, body, kind="bug", public=False):
        sent.update(title=title, body=body, kind=kind, public=public)
        return "Reported to galaius — https://github.com/AlanBlanchet/galaius/issues/7"

    monkeypatch.setattr(fb, "report", fake_report)
    cli_feedback.report("emulator black", "frames are black", kind="limitation")
    assert sent == {"title": "emulator black", "body": "frames are black", "kind": "limitation", "public": False}
    assert "issues/7" in capsys.readouterr().out
    cli_feedback.report("emulator black", "frames are black", public=True)
    assert sent["public"] is True


def test_footer_survives_platform_platform_raising(monkeypatch):
    """report()'s env footer must never crash the report: platform.platform() can shell out
    internally and raise (the macOS-under-mocked-subprocess case that reddened CI), so _footer
    falls back to os.uname-backed pieces. Regression for the cross-OS CI failure."""
    import platform as _pl

    import galaius.diagnostics.feedback as fb

    monkeypatch.setattr(_pl, "platform", lambda *a, **k: (_ for _ in ()).throw(AttributeError("boom")))
    footer = fb._footer()
    assert "reported via report_issue" in footer and "galaius" in footer


@pytest.mark.parametrize(
    "a, b, expected",
    [
        ("0.19.2", "0.19.3", True),
        ("0.19.3", "0.19.3", False),
        ("0.19.3", "0.19.2", False),
        ("0.19.9", "0.19.10", True),   # numeric, not lexicographic ('9' > '1' as strings)
        ("0.2.5", "0.19.0", True),
        ("nonsense", "0.19.0", False),  # unparseable → never warns
    ],
)
def test_version_lt_compares_numerically(a, b, expected):
    assert fb._version_lt(a, b) is expected


def test_stale_warning_fires_when_the_reporting_process_is_behind(monkeypatch):
    # A long-lived MCP server froze __version__ at an older startup; the install has since advanced.
    monkeypatch.setattr("galaius.__version__", "0.19.0")
    monkeypatch.setattr("galaius.installed_version", lambda: "0.19.3")
    banner = fb._stale_warning()
    assert "0.19.0" in banner and "0.19.3" in banner and "may already be fixed" in banner


def test_stale_warning_silent_on_a_current_process(monkeypatch):
    # A fresh process: __version__ == the live installed metadata → no false banner.
    monkeypatch.setattr("galaius.__version__", "0.19.3")
    monkeypatch.setattr("galaius.installed_version", lambda: "0.19.3")
    assert fb._stale_warning() == ""


def test_report_prepends_the_stale_banner(monkeypatch):
    monkeypatch.setattr("galaius.__version__", "0.19.0")
    monkeypatch.setattr("galaius.installed_version", lambda: "0.19.3")
    captured: dict = {}

    def fake_run(cmd, **k):
        captured["cmd"] = cmd
        return _Ok()

    monkeypatch.setattr(fb.shutil, "which", lambda c: "/usr/bin/gh")
    monkeypatch.setattr(fb.subprocess, "run", fake_run)
    fb.report("clicks dropped after N actions", "repro steps", "bug", public=True)
    body = captured["cmd"][captured["cmd"].index("--body") + 1]
    assert body.lstrip().startswith(">") and "may already be fixed" in body  # banner leads the body


@pytest.mark.parametrize(
    ("title", "body"),
    [
        ("crash near the Sample-Private host", "steps"),  # title, any case
        ("crash", "seen while zz-hidden-term was running"),  # body
        ("crash", "path ~/src/SAMPLE_PRIVATE/app"),  # second regex line
    ],
)
def test_a_report_naming_a_listed_private_term_is_refused_before_any_delivery(monkeypatch, tmp_path, title, body):
    """The tracker is public: nothing that names material the user lists as private (one regex per
    line in the untracked private-terms file) may leave, neither filed, nor saved, nor as a link."""
    terms = tmp_path / "private-terms"
    terms.write_text("# private\nsample[-_]private\nzz-hidden-term\n")
    monkeypatch.setattr(fb, "PRIVATE_TERMS", terms)
    monkeypatch.setattr(fb, "FEEDBACK_DIR", tmp_path / "feedback")
    monkeypatch.setattr(fb.shutil, "which", lambda c: "/usr/bin/gh")
    monkeypatch.setattr(fb.subprocess, "run", lambda *a, **k: pytest.fail("a private report reached gh"))
    out = fb.report(title, body, "bug", public=True)
    assert out.startswith("Not reported") and str(terms) in out and "github.com" not in out
    assert not (tmp_path / "feedback").exists()


@pytest.mark.parametrize("state", ["dead-link", "folder", "not-text", "no-list"])
def test_a_public_report_leaves_only_once_the_private_terms_list_was_read(monkeypatch, tmp_path, state):
    """A list that is there and cannot be read checked nothing: the report stays. No list at all is an ordinary computer."""
    terms = tmp_path / "private-terms"
    if state == "dead-link":
        try:
            terms.symlink_to(tmp_path / "gone")
        except OSError:
            pytest.skip("this account may not create links")
    elif state == "folder":
        terms.mkdir()
    elif state == "not-text":
        terms.write_bytes(b"\xff\xfe")
    monkeypatch.setattr(fb, "PRIVATE_TERMS", terms)
    monkeypatch.setattr(fb, "FEEDBACK_DIR", tmp_path / "feedback")
    monkeypatch.setattr(fb.shutil, "which", lambda c: "/usr/bin/gh")
    monkeypatch.setattr(fb.subprocess, "run", lambda *a, **k: _Ok() if state == "no-list" else pytest.fail("an unchecked report reached gh"))
    out = fb.report("click times out", "steps", "bug", public=True)
    if state == "no-list":
        assert "issues/42" in out
    else:
        assert out.startswith("Not reported") and "cannot be read" in out and str(terms) in out and "github.com" not in out


def test_a_clean_report_still_files_when_a_private_terms_list_exists(monkeypatch, tmp_path):
    terms = tmp_path / "private-terms"
    terms.write_text("sample[-_]private\n")
    monkeypatch.setattr(fb, "PRIVATE_TERMS", terms)
    monkeypatch.setattr(fb.shutil, "which", lambda c: "/usr/bin/gh")
    monkeypatch.setattr(fb.subprocess, "run", lambda *a, **k: _Ok())
    assert "issues/42" in fb.report("click times out", "steps", "bug", public=True)


def _forbid_github(monkeypatch):
    """Any route to GitHub fails the test: gh, the browser, an issue link."""
    monkeypatch.setattr(fb.shutil, "which", lambda c: pytest.fail(f"looked for {c}"))
    monkeypatch.setattr(fb.subprocess, "run", lambda *a, **k: pytest.fail("a default report reached gh"))
    monkeypatch.setattr(fb.subprocess, "Popen", lambda *a, **k: pytest.fail("a default report spawned a process"))
    monkeypatch.setattr(fb, "_open_browser", lambda url: pytest.fail("a default report opened a browser"))


def test_a_default_report_is_recorded_privately_and_never_reaches_github(monkeypatch, tmp_path):
    """The invariant: a call without `public` never invokes gh, opens a browser or returns a
    github.com issue link; it says where the private record is."""
    _forbid_github(monkeypatch)
    monkeypatch.setattr(fb, "FEEDBACK_DIR", tmp_path / "feedback")
    out = fb.report("click times out", "steps to reproduce", "bug")
    files = list((tmp_path / "feedback").glob("*.md"))
    assert len(files) == 1 and str(files[0]) in out
    assert "github.com" not in out and "issues/new" not in out
    assert "click times out" in files[0].read_text() and "steps to reproduce" in files[0].read_text()
    PRIVATE_FILES.check(files[0])  # owner-only, as each system says it (a mode on POSIX, the ACL on Windows)


def test_a_default_report_naming_private_terms_is_kept_here_not_refused(monkeypatch, tmp_path):
    """The private-terms refusal guards the PUBLIC tracker; a private record may name them."""
    terms = tmp_path / "private-terms"
    terms.write_text("zz-hidden-term\n")
    monkeypatch.setattr(fb, "PRIVATE_TERMS", terms)
    monkeypatch.setattr(fb, "FEEDBACK_DIR", tmp_path / "feedback")
    _forbid_github(monkeypatch)
    out = fb.report("crash", "seen with zz-hidden-term")
    assert not out.startswith("Not reported") and len(list((tmp_path / "feedback").glob("*.md"))) == 1


def test_a_default_report_never_raises_when_the_record_cannot_be_written(monkeypatch, tmp_path):
    _forbid_github(monkeypatch)
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setattr(fb, "FEEDBACK_DIR", blocker / "feedback")  # a parent that is a file
    out = fb.report("t", "b")
    assert "Could not record" in out and "nothing was sent" in out and "github.com" not in out


def test_the_mcp_tool_defaults_to_private_and_forwards_public(monkeypatch):
    """The tool's `public` argument defaults to False and reaches `report` untouched."""
    import asyncio

    from galaius.server.tools import meta

    seen: list[tuple] = []
    monkeypatch.setattr(fb, "report", lambda *args: seen.append(args) or "ok")
    asyncio.run(meta.report_issue("t", "b"))
    asyncio.run(meta.report_issue("t", "b", "bug", True))
    assert [args[3] for args in seen] == [False, True]
    assert "public=True" in (meta.report_issue.__doc__ or "")
