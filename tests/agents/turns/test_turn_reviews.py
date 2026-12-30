"""A coordinator's answer to the person gets its reflection from the runtime, once, when the answer ended with its agents
back, waking no one; what the answer still owes is on the coordinator's next turn, the durable rows go to the prompts'
owner (`galaius.agents.turns.reviews`; 2026-10-21: the step lived only as prompt text and was skipped on nearly every turn)."""

import json
import time
import uuid

import pytest

from galaius.agents.turns import handback
from galaius.agents.catalog import relations
from galaius.agents.turns import reviews as turn_reviews
from galaius.agents import registry as reg
from galaius.config.settings import TurnReview, TurnReviews
from tests.support import register_run

MAIN = str(uuid.UUID(int=21 << 96))
REFLECTION = str(uuid.UUID(int=22 << 96))
REFLECTION_ONLY = TurnReviews(reviews=TurnReviews().reviews[:1])
REPORT = "Done right: …\n## DURABLE CHANGE\n- D1 hook: refuse kill by pattern\n## REDO\n- R1 rerun the visual check"


def _ended(run_id: str, *, report: str = "", **rest) -> None:
    if reg.get_run(run_id) is None:
        register_run(run_id, **rest)
    reg.raw_events_path(run_id).write_text("".join(json.dumps(line) + "\n" for line in (
        {"type": "system", "subtype": "init", "session_id": "s"},
        {"type": "result", "subtype": "success", "is_error": False, "session_id": "s", "stop_reason": "end_turn", "result": report})))
    reg.finish(run_id, exit_code=0, first=0)
    reg._merge_record_locked(run_id, {"status": "done", "finished_at": time.time()})


@pytest.fixture
def asked(monkeypatch) -> list[dict[str, str]]:
    """Each spawn the watcher asks, its reflection taken by run REFLECTION (started under MAIN)."""
    calls: list[dict[str, str]] = []
    run = turn_reviews.subprocess.run      # the one `subprocess` module: every other program still runs (the shell's PATH)

    def spawn(argv, **options):
        if "spawn" not in argv:
            return run(argv, **options)
        options, tail = {}, argv[argv.index("spawn") + 1:]
        while tail:      # `--task=<words>` is one argument (see the test below), the others a pair
            name, joined, value = tail.pop(0).partition("=")
            options[name] = value if joined else tail.pop(0)
        calls.append(options)
        if reg.get_run(REFLECTION) is None:
            register_run(REFLECTION, agent="reflection", name="reflection", parent_run_id=MAIN)
        return turn_reviews.subprocess.CompletedProcess(argv, 0, f"{REFLECTION}\n", "")

    monkeypatch.setattr(turn_reviews.subprocess, "run", spawn)
    return calls


@pytest.mark.parametrize("opened", ["his-message", "his-words-started-it", "an-agents-message", "a-step-started-it"])
def test_a_coordinators_answer_to_the_person_is_reflected_on_once_waking_no_one(asked, opened):
    """A start opens an answer to him only when the web said he wrote it (2026-12-21: a rewrite asked as a workflow step
    started a coordinator on the PC, and its prompt was reviewed as his message)."""
    watch = turn_reviews.TurnReviewWatch(started=time.time() - 1)
    started = opened in ("his-words-started-it", "a-step-started-it")
    register_run(MAIN, agent="main", name="main", task="You rewrite a draft for the person who will read it.", asked_by=() if started else (str(uuid.uuid4()),))
    if opened == "his-words-started-it":
        reg._update_fields(MAIN, {"own_task": "ajoute le mode sombre"})
    if not started:
        reg.record_message_event(from_run=reg.PERSON_SENDER if opened == "his-message" else str(uuid.uuid4()), to_run=MAIN, text="ajoute le mode sombre")
    _ended(MAIN)
    watch.tick(REFLECTION_ONLY)
    watch.tick(REFLECTION_ONLY)   # the next look: already asked
    if opened in ("an-agents-message", "a-step-started-it"):   # no answer to the person
        assert asked == []
        return
    [spawn] = asked
    assert (spawn["--agent"], spawn["--parent-run-id"]) == ("reflection", MAIN)
    assert str(reg.events_path(MAIN)) in spawn["--task"] and "DURABLE CHANGE" in spawn["--task"] and "REDO" in spawn["--task"]
    _ended(REFLECTION, report=REPORT)
    assert MAIN not in relations.owed(reg.get_run(REFLECTION)) and handback.hand_back(REFLECTION) == []   # wakes no one


def test_the_open_rows_reach_the_coordinators_next_card_and_the_durable_ones_the_librarian(asked):
    """He replies while the reflection still runs: the turn his reply starts shows nothing yet; the first card drawn after
    the reflection ended shows its open rows, once."""
    watch = turn_reviews.TurnReviewWatch(started=time.time() - 1)
    register_run(MAIN, agent="main", name="main", asked_by=(str(uuid.uuid4()),))
    reg.record_message_event(from_run=reg.PERSON_SENDER, to_run=MAIN, text="ajoute le mode sombre")
    _ended(MAIN)
    watch.tick(REFLECTION_ONLY)                            # reflection asked, at work
    assert "R1" not in relations.card(reg.get_run(MAIN))       # his reply starts a turn meanwhile
    _ended(REFLECTION, report=REPORT)
    watch.tick(REFLECTION_ONLY)
    assert [(spawn["--agent"], spawn["--parent-run-id"]) for spawn in asked] == [("reflection", MAIN), ("librarian", MAIN)]
    assert "D1 hook: refuse kill by pattern" in asked[-1]["--task"] and "R1" not in asked[-1]["--task"]
    _ended(MAIN)                                               # that turn ends after the reflection did
    card = relations.card(reg.get_run(MAIN))                   # the next one
    assert "R1 rerun the visual check" in card and "D1" not in card
    # a narrow ask of his (« did you commit / push everything? ») is no order to build or send what the rows name (2026-11-19)
    assert "(his message a narrow ask → record fixes only, the rest one `unasked:` line each, nothing built or sent; else do them now)" in card
    assert "R1 rerun" not in relations.card(reg.get_run(MAIN))  # never again


@pytest.mark.parametrize(("earlier", "said", "frustrated"), [
    ((), "I got and error for exceeding characters... why are you putting these shit limits everywhere ?...", True),
    (("add a dark mode",), "I asked for dark mode yesterday, dark mode please", True),                             # raised again
    (("Garde le panneau des agents ouvert",), "Le panneau des agents se ferme encore, garde-le ouvert", True),         # in French too
    ((), "Ça ne marche toujours pas", True),
    ((), "Encore raté !! Regarde le panneau !", True),
    ((), "if a != b and c != d: return ![img](a.png) ![img](b.png)", False),                                       # code, never « ! »
    # phrasings the rule once read as none (it knew a few curses and « still not working »)
    ((), "The list always feels laggy and slow. So big problem on the phone layout", True),
    ((), "keep going until everything is stable. No more errors will be tolerated", True),
    ((), "This is crap, it should always be working. If the first model is down it should fall back.", True),
    ((), "go check the latest conversation in the online app... I'm fed up", True),
    ((), "Please think it through.... I'm scared by the ugly things you're ready to do to make it work.", True),
    ((), "Je n\u2019en peux plus, c\u2019est nul, j\u2019en ai marre", True),
    ((), "we should never be able to put outselves in these situations...", True),
    # the tester's misses and false alarms (2026-11-26): what he writes without a curse, and what is not his
    ((), "hein ? Pourquoi tu me sors un mail ??? ", True),
    ((), "asked for like 50 times", True),
    ((), "plz fix, says this pc is offline in galaius", True),
    ((), "I don\u2019t think you understood what I want", True),
    ((), "stop fixing limits everywhere", True),
    ((), "it keeps saying slow connection, loading infinitely", True),
    ((), "see:\nTraceback (most recent call last):\n  File \"a.py\", line 3, in run\nRuntimeError: terrible state\n2026-11-24 10:00:01 stupid retry\nthanks", False),   # pasted, not his
    ((), "the agent report says it had a real problem with the build", False),
    # tester 4ce0a5f1 (2026-11-26): pasted code and quotes that are no complaint, mentions that are no feeling, and what he wrote that read as none
    ((), "see this diff:\n--- a/x.py\n+++ b/x.py\n@@ -1,2 +1,2 @@\n+    # this should never happen\n-    old = 1\nit applies?", False),
    ((), "the trace:\n    raise RuntimeError('this is terrible')\nwhat now?", False),
    ((), "> why is it failing\nthat is the line from the log", False),
    ((), "The design should never put the user in a dead end", False),
    ((), "a big problem for the cache layer is the eviction", False),
    ((), "I hate the word sensitivity in that field of the service", False),
    ((), "the frustrated users topic needs a page", False),
    ((), "- first point\n- second point: ok", False),
    ((), "foutu le merdier cette appli", True),
    ((), "Red flag: it says everything is fine", True),
    ((), "I still don't very much like the agents tab on the side", True),
    ((), "I really don't like this", True),
    ((), "je t'ai pas demand\u00e9 \u00e7a", True),
    ((), "please get working", True),
    ((), "I don't think you understand what I want", True),
    ((), "Loading things in the app is still very very long", True),
    ((), "I still don't have the background when I start the app", True),
    ((), "It still asks me for the key, we're on galaius", True),
    ((), "I hate this loading screen", True),
    (("I want to collapse the agent tasks back easily and see the shared project fix",), "I will scroll the tasks again, and see them. Dicté à la voix : mots peut-être mal transcrits, déduis le sens voulu.", False),
    (("I still do not have the background in the app and the scroll is bad",), "The other user still doesn't have the conversations, please look", False),             # « have still »: no ask raised again
    (("what did I ask before about the library? Dictated by voice: words may be misheard; infer what was meant.",),
     "Could you tell me what I asked? Dictated by voice: words may be misheard; infer what was meant.", False),                  # the dictation's own words are no raise
    ((), "the function should never return None; add a test for it", False),                                      # design talk, not him complaining
    ((), "Go ahead and list the flaws of the current system, in the meantime I will read the code", False),
    ((), "Could you also check that we use the cost graph to pick the model automatically ?", False),
    ((), "please don't use the UI, tell me what to do instead, you should have access through profiles, no ?", False),
    ((), "Please fix what needs fixing, then let the online version do the rest since it has more integrations, right ?", False),
    (("Ajoute le mode sombre au panneau des agents",), "Now export the invoices as CSV", False),
    (("build the agents panel with a list of runs",), "the agents panel looks good, now add filters to the runs list", False),  # a follow-up
    (("translate the invoice email to French",), "now translate the invoice email to German too", False),
])
def test_an_answer_to_a_frustrated_message_also_gets_its_frustration_analysis(asked, earlier, said, frustrated):
    register_run(MAIN, agent="main", name="main", asked_by=(str(uuid.uuid4()),))
    for text in earlier:
        reg.record_message_event(from_run=reg.PERSON_SENDER, to_run=MAIN, text=text)
    watch = turn_reviews.TurnReviewWatch(started=time.time())
    time.sleep(0.01)
    reg.record_message_event(from_run=reg.PERSON_SENDER, to_run=MAIN, text=said)
    _ended(MAIN)
    watch.tick(TurnReviews())
    watch.tick(TurnReviews())
    assert [spawn["--agent"] for spawn in asked] == ["reflection", *(["frustration-analyzer"] if frustrated else [])]
    if frustrated:
        assert "frustration" in asked[-1]["--task"] and "DURABLE CHANGE" in asked[-1]["--task"]


SECOND = str(uuid.UUID(int=23 << 96))


def _handed_on(monkeypatch) -> None:
    """MAIN answered him; an agent's report then made SECOND take over from it, its brief that report, and SECOND ended."""
    _ended(MAIN)
    register_run(SECOND, agent="main", name="main", task="[Galaius: reports from reflection] why is it still broken !! read them; no reply")
    assert relations.succeed(MAIN, SECOND)
    time.sleep(0.01)


@pytest.mark.parametrize("he_wrote", [False, True], ids=["an-agents-report-opened-it", "his-message-opened-it"])
def test_a_run_that_took_over_is_reviewed_only_for_words_of_his_and_with_them(asked, monkeypatch, he_wrote: bool) -> None:
    """2026-12-21: seven coordinators in half an hour, each replaced at the report of the review of the one before; each one's brief,
    written by the runtime, was handed to the next review as « his message », and the last acted on it."""
    register_run(MAIN, agent="main", name="main")
    watch = turn_reviews.TurnReviewWatch(started=time.time() - 1)
    reg.record_message_event(from_run=reg.PERSON_SENDER, to_run=MAIN, text="ajoute le mode sombre")
    _ended(MAIN)
    watch.tick(REFLECTION_ONLY)
    assert len(asked) == 1 and "ajoute le mode sombre" in asked[0]["--task"], "the review is handed his own words"
    if he_wrote:
        reg.record_message_event(from_run=reg.PERSON_SENDER, to_run=MAIN, text="mets-le aussi sur le telephone")
    _handed_on(monkeypatch)
    _ended(SECOND)
    for _ in range(2):
        watch.tick(TurnReviews())
    since = [(spawn["--agent"], spawn["--parent-run-id"]) for spawn in asked[1:] if spawn["--parent-run-id"] == SECOND]
    assert since == ([("reflection", SECOND)] if he_wrote else [])
    if he_wrote:
        assert "mets-le aussi sur le telephone" in asked[-1]["--task"] and "still broken" not in asked[-1]["--task"]


@pytest.mark.parametrize(("wrote", "reviews"), [
    ({}, ["reflection", "frustration-analyzer"]),                                    # from his terminal, or a sender that does not say who wrote it
    ({"by": "person"}, ["reflection", "frustration-analyzer"]),
    ({"by": "person", "own": "ajoute le mode sombre"}, ["reflection"]),              # the frustration wording is in what his server put around his words
    ({"by": "program"}, []),                                                         # a prompt his server sends as him: no words of his
], ids=["unmarked", "he-typed-it", "his-words-carried", "a-program-wrote-it"])
def test_a_message_sent_as_him_is_read_for_the_words_he_wrote(asked, wrote, reviews) -> None:
    """2026-12-22: wording quoted from a prompt galaius itself sends read as his frustration, and started the analysts."""
    watch = turn_reviews.TurnReviewWatch(started=time.time() - 1)
    register_run(MAIN, agent="main", name="main", asked_by=(str(uuid.uuid4()),))
    reg.record_message_event(from_run=reg.PERSON_SENDER, to_run=MAIN, text="why is it still broken !!\najoute le mode sombre", **wrote)
    _ended(MAIN)
    for _ in range(2):
        watch.tick(TurnReviews())
    assert [spawn["--agent"] for spawn in asked] == reviews
    assert all(("still broken" in spawn["--task"]) is ("own" not in wrote) for spawn in asked)


@pytest.mark.parametrize("he_asks_too", [False, True], ids=["the-runtimes-ask-alone", "the-coordinator-asks-it-after"])
def test_a_review_that_waited_for_a_place_wakes_no_one_either(monkeypatch, he_asks_too: bool) -> None:
    """2026-12-21: with every place taken the review had no record yet when it was asked: read as refused, never marked, and its report
    woke the coordinator hours after his last message."""
    monkeypatch.setattr(turn_reviews.subprocess, "run", lambda argv, **_: turn_reviews.subprocess.CompletedProcess(argv, 0, f"en file\n{REFLECTION}\n", ""))
    monkeypatch.setattr(reg, "in_line", lambda run_id: run_id == REFLECTION)
    watch = turn_reviews.TurnReviewWatch(started=time.time() - 1)
    register_run(MAIN, agent="main", name="main", asked_by=(str(uuid.uuid4()),))
    reg.record_message_event(from_run=reg.PERSON_SENDER, to_run=MAIN, text="ajoute le mode sombre")
    _ended(MAIN)
    watch.tick(REFLECTION_ONLY)
    register_run(REFLECTION, agent="reflection", name="reflection", parent_run_id=MAIN)   # its place came
    if he_asks_too:
        time.sleep(0.01)
        reg.record_message_event(from_run=MAIN, to_run=REFLECTION, text="look at the second half too")
    _ended(REFLECTION, report=REPORT)
    assert (MAIN in relations.owed(reg.get_run(REFLECTION))) is he_asks_too
    if not he_asks_too:
        assert handback.hand_back(REFLECTION) == []
        assert "R1 rerun the visual check" in relations.card(reg.get_run(MAIN)), "read on the turn he opens next"


def test_a_review_another_run_took_over_wakes_no_one_either(asked) -> None:
    """Its model used up, a review goes on in a new run under the same coordinator: that one's report is a review's too."""
    watch = turn_reviews.TurnReviewWatch(started=time.time() - 1)
    register_run(MAIN, agent="main", name="main")
    reg.record_message_event(from_run=reg.PERSON_SENDER, to_run=MAIN, text="ajoute le mode sombre")
    _ended(MAIN)
    watch.tick(REFLECTION_ONLY)
    register_run(SECOND, agent="reflection", name="reflection", parent_run_id=MAIN)
    assert relations.succeed(REFLECTION, SECOND)
    _ended(SECOND, report=REPORT)
    assert relations.owed(reg.get_run(SECOND)) == () and handback.hand_back(SECOND) == []
    assert "R1 rerun the visual check" in relations.card(reg.get_run(MAIN))


def test_a_signal_is_configuration():
    custom = TurnReviews(reviews=(TurnReview(role="frustration-analyzer", ask="{signal}",
                                              signal={"patterns": [r"\bfeu\b"], "exclamations": None}),))
    assert custom.reviews[0].signal.matched("au feu") == "« feu »" and custom.reviews[0].signal.matched("Ça marche !!!") is None


@pytest.mark.parametrize(("after_hook", "durable"), [
    ("The hook does not apply: I read the file this turn.", "D1 hook: refuse kill by pattern"),          # dismissed
    (REPORT.replace("D1 hook: refuse kill by pattern", "D2 hook: read before claiming"), "D2 hook: read before claiming"),  # rewritten
])
def test_a_reviews_report_is_read_past_its_answer_to_a_stop_hook(asked, after_hook, durable):
    """2026-10-22: a frustration analysis answered a Stop hook after its report; that answer was read as the report."""
    watch = turn_reviews.TurnReviewWatch(started=time.time() - 1)
    register_run(MAIN, agent="main", name="main", asked_by=(str(uuid.uuid4()),))
    _ended(MAIN)
    register_run(REFLECTION, agent="reflection", name="reflection", parent_run_id=MAIN)
    said = lambda text: {"type": "assistant", "session_id": "s", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}
    reg.raw_events_path(REFLECTION).write_text("".join(json.dumps(line) + "\n" for line in (
        {"type": "system", "subtype": "init", "session_id": "s"}, said(REPORT),
        {"type": "user", "isSynthetic": True, "session_id": "s", "message": {"role": "user", "content": [{"type": "text", "text": "Stop hook feedback:\nA close line says it works."}]}},
        said(after_hook),
        {"type": "result", "subtype": "success", "is_error": False, "session_id": "s", "stop_reason": "end_turn", "result": after_hook})))
    reg.finish(REFLECTION, exit_code=0, first=0)
    reg._merge_record_locked(REFLECTION, {"status": "done", "finished_at": time.time()})
    turn_reviews.turn_review_marks.update(lambda stored: stored.with_(turn_reviews.Marks(asked={REFLECTION: time.time()})))
    watch.tick(REFLECTION_ONLY)
    assert asked[-1]["--agent"] == "librarian" and durable in asked[-1]["--task"]
    assert "R1 rerun the visual check" in relations.card(reg.get_run(MAIN))


@pytest.mark.parametrize("task", ["- first point\n- second", "--help", "-v"])
def test_an_ask_carries_its_task_as_words_whatever_it_begins_with(task: str) -> None:
    """The spawn reads its task as words: written apart from `--task`, one beginning with a dash was read as an option."""
    from galaius.cli.commands.agents import agents_app

    argv = turn_reviews.Ask(role="tester", parent="p", cwd="/w", task=task).argv()
    _command, bound, *_ = agents_app.parse_args(argv[argv.index("agents") + 1:], exit_on_error=False, print_error=False)
    assert bound.arguments["task"] == task
    assert bound.arguments["title"] == ""   # the runtime's own ask says it gives no title: never refused for a missing one
