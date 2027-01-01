# Changelog

Notable changes to **galaius**. Follows [Semantic Versioning](https://semver.org) and
[Keep a Changelog](https://keepachangelog.com). Releases are cut from `main` (and `release/X.Y`
maintenance branches) — see [RELEASING.md](RELEASING.md).

## Unreleased

- What was under way when your computer stopped goes on when it starts, however long it was off or asleep: the agents at work, the reports
  owed to the agent that asked for them, the messages waiting to be read. A day was counted on the clock, so after a night and a day off nothing
  came back by itself. That day, and a waiting message's two hours, now count only the time your computer is on. What you stopped stays stopped,
  and work left long before the stop is not woken.
- What an agent concludes from its own agents' reports reaches whoever asked it within half an hour (`GALAIUS_AGENT_REPORT_HOLD_MINUTES`), though
  others of them still work; it waited for the last of them, a day and more for a busy director. A report read while its agents still worked no longer
  ends the matter: what comes after is handed too, without the words already given.
- An agent that waits because your computer is short of memory says which program takes it (« a game test: 10.4 GB »), in the list of agents and in
  `galaius doctor`. It said only how little was left.
- A Codex subscription connects from the web when your only computer runs Windows. It was refused as if no computer of yours could be reached.
  On Windows, only a program that must draw its sign-in on a terminal is still refused.
- No agent waits for ever for its place on your computer: past 45 minutes (`GALAIUS_AGENT_WAIT_MAX_MINUTES`) it goes ahead of every priority, the longest
  waiting first. Only a turn your own message opens goes before it. Some waited over six hours while others kept passing them.
- `galaius doctor` reads your limits again: on Python 3.14 two of its looks could block each other as they started, and it said « the limits look failed ».
- An agent that can never start leaves the line ten minutes after the one that asked for it was told why; it stayed there a day.
- The program that shows your agents' work as they do it no longer takes their whole logs in memory when it starts: 2 GB for a dozen long runs, each time.
  It gives way to a fresh one at most once an hour: with many long runs at work it could replace itself every minute.
- Turns waiting on your computer follow the version installed: with many of them at once, the program holding them stayed for hours on the one it had
  started with, and kept a director in line that the new one lets through.
- Galaius uses far less of your computer while your agents work: what it watches (each agent's record, its messages, the conversations started from
  the web, your logins' files) is read again only once its file moved, and an agent busy with a long step while a message waits for it no longer has
  its whole conversation read again to learn that it is busy. The live copy of a conversation follows its new lines alone.
- An agent hands you what it made as its last act (`result_write`): a summary of 60 words at most in your app's language, and its files, each under
  a name for you. One you could not read (an address, code, an id, another language, a file with no name) is refused with why.
- A question says what its pictures ask of you (`ask_owner`, `kind`): pick one, keep several, or accept one thing or have it changed; a news only shows them.
  Pictures that belong to no answer are refused. You can also answer « none of them », or pick one and say what to change, in one answer.
- An agent whose conversation loaded its tools before a call carried a title starts other agents again: its call goes on, the agent called shows its role
  alone, and the answer says how to give a title next time. A title given is still checked.
- Your computer's agent limits (`GALAIUS_AGENT_…` in `config.env`) have one owner, the file: each launch reads them there. A limit you raised used to come
  back down at the next launch, every program already running still carrying the value it had been started with. An environment sets only a limit the
  file does not name. `galaius doctor` says when the agents' share of the processor is not the one you set, and when it holds them back while cores
  stand free.
- An agent's work handed to another model because its own had reached its limit keeps its turn in line: it no longer waits behind everything asked since.
- An agent that only gives work out (a director, a production manager) takes no place on your computer and waits for none: it used to queue behind builds
  while nobody it would have started had been asked yet.
- Memory pauses the agents that use it: past 85 % of the agents' share, a turn that starts no build and no browser (a director, an agent with no shell) goes
  on until 92 % (`GALAIUS_AGENT_MEMORY_SMALL_PERCENT`), as long as your computer itself is not short.
- The server your agents and editors share for galaius's tools gives way to a fresh one once it has grown past 450 MB, whichever way its clients reach it: it
  used to do so only with `native_mcp_relay` on, and could hold over 1 GB of the memory your agents wait for.
- An agent that calls another says what that call is for, in six words at most and in the language of your app (`title`, on `agent_spawn`, `galaius
  agents spawn --title`, and a message that gives new work, `galaius agents send --title` included). The name of that work is no longer read off the
  first line of a task written for the agent: a title in another language, with a file's path, an id or code in it, is refused with what to change,
  and a call with none shows the agent's role alone. Each call keeps its own title when the same agent is called again.
- A question of taste an agent went on without no longer keeps asking you beside an answer that says it is chosen: the agent records the answer it took
  (`decide_for_owner`), so your card can say what was decided and let you change it. Any other question stays yours alone.
- An answer that ends on a question to you, in its text only, no longer leaves its conversation reading « finished »: as the turn of the agent you talk
  to ends (Claude), its closing message is read once by its own small model; when the work waits for you, the agent is sent back to ask it as a question
  with its context and answers to press, or to go on by itself. Conversations already ended are not read again.
- The installed app brings back a page stuck in a script of its own (Linux), after a minute without an answer; a page that is only slow is left alone, and so is
  one holding words you typed that it does not keep.
- The guard against deleting a whole project stays in every Claude settings file it was put in: a second link on the same computer took it out of the first.
  A shell command that names no deletion no longer waits for it.
- A choice among pictures is made by pressing one: an agent that shows you drawings to choose from puts each one as an answer (`ask_owner(criticality="taste")`,
  up to eight, each option with its `picture`), and a message that would make you write a number is refused.
- A thing you asked for that is finished (a document, designs, a video, a report) reaches you as a card with its files, in every conversation, even while
  a colleague still checks it. Agents were told that the chat was enough, and that « finished » was no news.
- The installed app never stays an empty window: when the page's own process ends, the page comes back by itself where you were (Linux). One that keeps
  ending is said, with a press to try again. The files its processes may hold open are raised, which a page left open for days had used up.
- A card about agents that wait comes only when you can do something about it: a usage limit reached, or no model to run them. Agents waiting for a
  place or for memory start again by themselves, and your agents' list says who waits.
- An agent's answer always reaches the conversation that asked for it. A conversation could stay silent though the agents it waited on had finished:
  an answer was held for as long as an agent its writer had asked something earlier still worked, and one whose end was written a few seconds late was
  never handed at all. An answer to a new question now goes at once, and what its writer concludes later goes too. Every five minutes, any answer
  still owed to a conversation you talk to is handed to it, however long ago it ended, each one once. One too old to wake an agent is written in the
  log and said in that agent's conversation.
- A computer's link no longer risks ending when it writes what held it. After 10 s without an answer it writes every thread's stack to a file; the
  Python tool that wrote them reads threads while they run, and could end the program there with a memory fault: the computer then read as offline
  until its service started again. A thread of galaius's own writes the same stacks now, safely, with the date of each stall. One held by a program
  part that lets no thread run is written as that part ends.
- An agent no longer deletes a whole project by a shell command, whichever program it runs on (Claude Code, Codex, a model on your key), in your
  editor's Claude Code sessions too. A command that deletes a project's folder, the home folder or a folder holding projects is refused: the agent asks
  you first, and once you agree it uses the trash, which gives the folder back. It never empties the trash. What is inside a project, build outputs,
  linked worktrees and temporary folders stay free, and so does all you type yourself. It reads the command's own text: a script file, a path only the
  shell can compute, a fenced run and Windows are not covered.
- The agent heading a conversation reads what each director of the project answers for, in that director's own words, and names those in whose subject
  the work sets or changes something. It guessed from their names, and mostly named nobody. Ordinary work (a repair, a test, a small change) names
  nobody. The answer then says who they are, and one message (`agent_send` with `concerns` alone) asks one its word on work already under way. Needs a
  platform that takes a director added to an ask.
- A director asked for its word on a colleague's work is listed under « Opinion asked: » and what was asked, in the app's language. Its line read
  « Your word is asked in the directors' thread », on a French page too.
- An agent telling you a thing for none of the three reasons it may (something only you can do, a risk or a loss for you, a result you asked for) is
  refused in words that name them and say what to do: rewrite it around one, or say nothing. It read « Field required ».
- The directors of a project share one thread, kept by the platform. Work given to a director with `ask` (what is wanted) and `concerns` (the other
  directors it touches), at a start (`agent_spawn`, `galaius agents spawn`) or by message to one already open (`agent_send`, `galaius agents send`), is
  written there. The work starts at once; each director concerned is asked for its word, which reaches the one who has the work as a message. Only work
  nobody can take back waits for them (`hard_to_undo`: money spent, something published or sent, a deletion for good, a client's file): its director then
  starts nobody before they have spoken or ended, and before it said what it decided. One that could not be asked holds nothing and is said. With every place of the computer taken, that word goes after the work in the line. A director reads what it has not read yet when it starts
  and with each message. `directors_say` and `directors_read` stay open to a director started to read only. A platform without the thread changes nothing.
- An agent's first word comes sooner: its program waits for galaius's tool server, and `galaius mcp` loaded the whole client (3.7 s of processor time,
  6 to 11 s on a busy computer) to become a relay to a server that was already listening. It now loads what finds that server (0.4 s); whoever has to
  start one works out the limits it starts under. The first client after a computer starts is answered while that server loads, as the
  native relay did.
- An agent held to a list of tools sees the ones its person gave it, on the project he gave them for: a service on his computer, a provider added by its
  address. Its computer listed them, but its CLI (Claude Code, Codex) is held to its role's exact names and hid every one of them. Its list now opens
  galaius's server whole and denies by name each tool its role does not have; its command line names nothing he gave, and a run given nothing shows none.
- What a run was given is in its tool list at each of the person's messages, given before the conversation or since its first message, and a tool taken
  back is gone at the next one. The next turn's program still starts ahead, on the list last told; once the run is at work what it holds is read again, and
  a list that changed starts another program. « Not told now » is no longer read as « given nothing ». Where a program does start with the message, its turn
  waits for its tools (`agent_mcp_given_wait_seconds`) instead of going without any.
- A conversation started right after its agent was given a tool has it: a start asked from the app reads this computer's tool list again while its folder is
  prepared (two seconds at most), instead of going by one up to fifteen seconds old.
- A critic's read counts for the commits its maker wrote: a branch standing on another maker's unmerged branch no longer inherits that one's reads, whether
  they passed or not, once it holds work of its own (an empty commit or a merge is none). The cap is the same, and a maker's new branch still keeps its count.
- A computer at rest starts fewer programs. A login's program was started two or three times every two minutes to read its usage, used or not: it is
  now asked once, while something can have moved that usage (a run or a session working on it, a limit close or just reopened, a sign-in changed there);
  every 20 minutes otherwise, and at once when the person opens their usage page (`usage_shown`) or a run starts on a login at rest.
- A message read by a conversation open in the editor is settled as read by the computer itself, however far back the conversation holds it: until a page
  looked at that conversation, Claude Code was started every 10 seconds for it, and one read far back could be said unread, or sent again once the editor
  closed. A message that still waits is looked at less and less often, once a minute at most, and at once when anything about it moves.
- A « Bearer » value named in what an agent sends a given tool, or in a line shown on the web, is hidden whether it is written in quotes or not, and the text around it stays whole: a call naming one was refused as one this computer could not clean. It is hidden whole where a JSON writer put a backslash inside it (before a slash, a plus or an equals sign): what followed stayed readable. A text ending on the word « bearer » holds nothing to hide and is no longer refused.
- When a key and the file that holds it are both secrets of this computer, nothing of the file stays readable where a command printed it: the key was masked first and the rest of the file was left. A text nested too deep to be read as JSON no longer makes a step fail to open.
- A secret that is JSON itself (a service account's file kept in a variable) no longer shows where a command printed it whole: a step opened from the web left it readable when the output was that JSON and nothing else.
- A secret that begins with an accented letter is masked where it follows a backslash in a text written for the web; it was left readable there.
- Opening a step no longer takes seconds when a secret holding a quote or an accent shares a common word with the step's text (100 kB took 4 to over 40 s in made-up cases): the text is read once.
- A secret of this computer holding a quote, a backslash, a line end or a letter outside ASCII is masked in what a call of a run was
  given and in the lines a run shows, as JSON writes it there, however many times over. It was masked as it is only, and a run's lines
  were masked of the logins' tokens alone, not of the environment's credentials.
- A guest's agent that waited for a place starts in the guest's closed folder whatever run it names as its parent, and a start put back
  in line keeps the login it noted as it first took its place.
- A call of a run is read whole from the computer that ran it (`AgentStepRequest`): what it was given and what it answered, as its
  program wrote them, found by the instant and the id of its line, a long text in parts. Same rule as a run's lines: only a run the web
  may read there, its lines and texts masked of every secret this runner knows. When the program's own record is gone, the short form
  the run's stream kept is answered and said to be all there is.
- What Codex does on the web is in its runs' record: each search with what it asked and the links it found, each page it opened, each word it looked for in one, as another program's are; so is each call to an MCP
  server. When Codex no longer holds the links of a search, the step says what was asked and no count.
- An agent that waited for a place starts on the login its conversation is on when its turn comes. A conversation moved to another login meanwhile
  had its waiting agents refused for the folder of the login before. Logins are still never mixed.
- An agent asked on another program than its conversation's login is refused when it is asked, with what to do, no longer queued then refused.
- While you work on your computer, an agent no longer clicks or types in an app on your screen: it is told to start the app on a screen of its
  own. It still does when you asked for it there, or when you have been away for five minutes. Acts on the whole screen are as before.
- An app that needs a real graphics card (a game, a 3D editor) can run on a private screen drawn by your computer's card, on Linux: an agent sees
  it and uses it there, and nothing shows on your own screen. One at a time; it closes by itself when the agent is done.
- Looking at a window of your desktop leaves you alone: a screenshot or a recording of an app reads its own picture, even behind other windows,
  and no longer brings it to the front, takes the keyboard or moves the pointer. A minimised window is said to show nothing instead of being opened.
- An agent written to while Galaius reads its model lists again is resumed. Its resume was refused, « nobody passes; best is » an older model or
  « nothing in the catalog is runnable », because the model was chosen from a list half read. A list file that cannot be read keeps the last one read.

- `galaius doctor` says which address refuses this computer's login, since when, why, and when it is tried next, where the program that connects
  writes it down (`~/.galaius/refused/<address>.json`).
- An agent's turn started after the computer's session opened reaches the SSH key agent that session offers. Started at sign-in before the
  session, Galaius kept handing its agents the earlier agent, which held no key: their `git fetch` over SSH was refused until Galaius was started again.
- An agent calls the tools of a server you added by its address and gave it on a project: its run lists them for itself alone, on its own pass, and before a call leaves this computer takes out of its inputs every secret it knows (the run's own secret variables, Galaius's settings, each agent program's sign-in, this computer's token, run passes, and anything shaped like a credential). A call it cannot clean does not leave.
- An agent given a tool sees it from its first message: its tool list was answered before anyone had asked what the run was given, and the agent kept that list, without the tool. Galaius now reads what a run was given as it starts it, and the run's first tool list carries it; a run of an agent that was given nothing waits for nothing. A run started within two minutes of the gift is served it too: Galaius's tool server, shared by every run of the computer, asked whether the agent holds a gift from a list it had read earlier, and served such a run nothing though its start had read the tools.
- A call to a given tool whose inputs name a « Bearer » value leaves without the value, written in quotes or not: it was refused as one this computer could not clean, the mask having taken the quote closing the input.
- After a restart of the computer, Galaius finds its screen again: started at sign-in before the desktop, it never looked twice, so its icon did not
  offer « Screen sharing » and that screen could not be watched until Galaius was started again.
- Desktop app on Linux: a browser tab hands back to the app again. After an update, the desktop said « No Apps Available » for `galaius://open`;
  the updater now also refreshes the desktop's index of apps, and mends a computer already updated.
- A task for a role that already has an idle agent in the conversation goes to that agent, everything it did still in context, instead of a new copy of it. A second one starts when the first is at work, its context is too full, or it is a reviewer that has not read the work: a first look stays another reviewer's, a second look is the same one's. An agent asking for a new one (`fresh`) gets it only for such a reason, or because the one there worked on other files than the task names; the answer says which, and the new run's record keeps it. A new one you ask for in your own terminal always starts.
- The agent heading a conversation (a run of the coordinator's role, or a session opened in an editor) gives work to its directors, and each of them starts its own people. Starting anyone else is refused where the run starts, whether by the tool or in a terminal, and the refusal names the director to start instead: the one over that agent in the project's team, else in the company's chart, else the role that orders checks. Only a director that can itself be started, and can have that agent started, is named; when there is none, the agent heading the conversation starts it. It hands an agent of its own on to a new run only once that one's context is full. A start naming a project the conversation is not in goes by the company's chart. An agent paused on the computer stays closed, by whatever name it is asked for. Leading an agent makes nobody a director: whoever stands under one is still that director's to start. An agent with no director anywhere starts when it leads people, when it is in the project's team, or when the project has none. A community agent is a director's to start too; a community skill is not affected. When the project's team cannot be read, the company's chart decides. The coordinator's card no longer says that any other agent may be called.
- A computer lent to someone opens to their agents only the folders lent, at the level lent, read again at each message. Reading images, video and
  audio is not part of a loan: it would be paid with the owner's keys. A server that does not say what is lent starts nothing.
- A critic's rounds are counted by the work, never by how they are asked: on the branch the asking agent works on (a coordinator names its maker with `--for`), and on
  each branch its report says it « JUDGED ». A commit named in the ask only adds the branch it was written on to those that must be under the limit. A branch
  cut from judged work starts at none once that work passed, no longer after one commit. One cut from the same base, or built beside a slice that
  passed, starts at none; a judged branch renamed or cut again keeps its count. A coordinator that names no maker is counted by those reports alone.
- A branch another maker cut from a branch still there, and wrote on since, starts its own count of critic rounds: the rounds that judged the branch it stands on no longer refuse it a critic. The same maker's new cut, a branch with nothing written yet, and one whose judged branch was deleted or renamed still count them.
- When the platform's reader says a question is not the person's to answer, the asking agent now reads the reader's reason too: who decides instead.
- A review that says « OK to queue », « OK: », « NOT OK » or « HOLD » has given its verdict: it counts as a round, no longer as one that ended with none. Only « PASS » and « ACCEPTED » say the work passed: « OK », « GO » and « GO WITH … » leave it open, whatever a later line says.
- Screen sharing is turned on by a press on the computer's own screen: « Screen sharing » in Galaius's icon there opens a small window that asks, and `galaius screen on` opens the same one instead of turning it on. An agent's run that asks for it is refused, and while it is up Galaius presses and types nothing on that screen. Its owner can turn it off from the web.
- A computer's owner adds or removes a folder whose scripts Galaius may run from the web, and reads a script whole before allowing it. A script reached through a link is not shown.
- Screen sharing: an unreadable list of trusted devices refuses, and the page and `galaius screen status` say so. Every new device waits for `galaius screen trust` on the computer. Devices already trusted stay so.
- A device you forget with `galaius screen forget` stays forgotten.
- When a file recording what stays closed on a computer goes missing, Galaius refuses what depends on it and names the file. A computer that never had one works as before.
- A file waiting to be sent to Galaius goes up only for the account it was made for. Signed out, it waits up to 7 days for that account.
- `galaius agents page` checks what you open of a step only you can do (an explanation, a link, files) and keeps its files as a news' are, so a tool that writes such a step holds it to the same rules.
- `agent_upload_kbit` is the most your agents upload, no longer what they are held to: under it they follow what the connection carries, so one that is slower is never filled, and moving to another connection is learnt at once.
- An agent you placed others under in a project's team is told whom it leads there and gives them the work first; it may start them even when its own instructions do not name them. Another project keeps its own team.
- With an upload budget set (`agent_upload_kbit`), a run no longer loses its connection (« Connection dropped (ECONNRESET) ») while other programs keep the line full: the whole head of a request leaves at once, each run keeps what its request needs, up to half of what the computer sends, a lost packet is sent again within 3 seconds, and what a closed connection still had to send takes nobody's turn.
- With an upload budget set (`agent_upload_kbit`), a run waiting its turn on a slow line keeps its connection: what opens one never waits, the run silent longest goes first, and a copy no longer takes the line from them.
- A conversation's copy sends only what its files gained since the copy kept on the server, and goes on where it stopped after an update, a restart or a line gone.
- On a connection paid by the byte (a phone's), background copies wait for the usual one, unless you take that conversation on another computer. Read from the system on Linux, Windows and macOS; nothing to set.
- A list asked again and again (your agents' runs) goes up as what changed in it, no longer whole each time.
- Reading a run again no longer writes its whole events file again when nothing in it changed.

- A message the model never answered comes back by itself: when a turn ends on « no response » before the model said or did anything (Claude Code, Codex, Vibe), galaius asks it again with that message, up to four times, further apart each time, and what you wrote meanwhile is answered in the same turn. After the last try the message is said not answered until a later reply covers it. A turn that had begun to say or do something is never run again.
- A file named like a key (`key.txt`, `my_key.json`), one in a folder named for secrets, and one that opens a private key anywhere in it are never kept nor sent to you; before, only the first 4 MiB were read, and the folder was not looked at.
- The desktop app has a second set of screens, drawn by Galaius itself instead of a web page: « Rust screens » in its tray icon's menu shows them at once, « Web screens » goes back, and the app opens on the ones chosen last. The web page stays the first choice. Sign-in, notifications and links are the same with either; what the new screens do not have yet opens on the web page. On a computer that cannot draw them, the web page opens and says so. The Linux package grows from 2.5 to about 14 MB.
- The desktop app's Rust screens hold what still opened the web page: the files of a conversation (documents, sheets, PDF, code) read in the window, prompts and new agents, Actions, Workflows, Community, a run step by step, who opened your data, the company's details, integrations, model keys and access tokens. A key that still opens the web page says so.
- The desktop app opens where you left it, at the size you gave it, and its web screens and Rust screens take the same place: changing from one to the other moves nothing. If the Rust screens are slow to start, the web ones stand in after 3 seconds instead of 8.
- One Galaius icon by the clock instead of two: while the desktop app runs, its icon shows this computer's state and its menu.
- A later version of the desktop app opens as soon as you close its window and open it again. Before, only quitting it from its tray icon did. Starting the app a second time while it runs no longer makes it refuse the version it kept.
- The desktop app remembers a conversation read under all projects as the place to come back to.
- `galaius licences` prints the licences of the software galaius contains; the client program, the desktop installers and the VS Code extension each carry theirs in one file.
- Listing the agents of a computer with a long history takes far less time and memory, in every galaius process that does it. What each ended run reads as is kept in one file beside the records, and its long parts are read from its record when asked. On 8,120 runs: a process's first look 0.9 s instead of 13.6 s, and 45 MB instead of 298 MB. The records themselves are as before.
- On Linux, each agent or editor can reach galaius's tools through the native program, a few MB, and one native server that starts the Python one at the first call it does not answer itself. It drives a caller's browser sessions itself, its own and those it names, shared by the callers that name them: `run_actions` with the common steps, `navigate`, listing and closing sessions; at the first other call on a session the Python server takes the open browser over, its pages as they are, and goes on. It asks the same of a caller as the Python server, and leaves the call to that one when it cannot tell. A Python server past 450 MB hands its clients to a fresh one started beforehand, and leaves once it holds nothing of theirs. `galaius config set native_mcp_relay true`, and `false` to go back. Off by default; read when a client starts.
- On Linux, `galaius agents list`, `events`, `send` and `spawn` can be answered by the native program (the last two by the tool server already running, asked by it), with the same words: on a computer with 8,100 runs a listing takes under half a second of processor time where it took three to twelve, an agent's events a hundredth of a second. Whatever it cannot answer for certain goes to the Python program. `galaius config set native_commands true`, and `false` to go back. Off by default.
- On Linux, what your agents upload can be held to a share of your line, so your own pages and calls find it free: `galaius config set agent_upload_kbit 700` (kilobits a second for all of them together; about three quarters of what your line uploads), and `0` to go back. Your own conversations go first, your agents' next, `git` over https and the copies galaius keeps of a conversation last. They all give way further while the line is full. It holds each agent, and what it runs over https, from its next turn on; nothing it sends is opened or changed. `agent_upload_for` holds some runs only: conversations (with every run started in them), runs and folders, comma-separated, and `copies` for the copies. Off by default.
- The copy galaius keeps of a long conversation, so it can go on on another computer, goes up over a slow line too: its time limit is that of each piece sent, no longer that of 8 MB at once. Before, a conversation of 35 MB over a line of 80 kB a second began again every quarter of an hour and never ended.
- Starting an agent right after an update of galaius takes seconds again on a computer with a long history. An update that read runs' streams differently made the next start read every ended run of the conversation again: 10 GB and over two minutes on 3,400 runs, now under 0.1 GB and six seconds.
- The copy galaius keeps of a conversation, cut by an update, a restart or a line gone, goes on from the part it had reached as soon as the computer is back. Before, it began again an hour later, and its packed file stayed on the computer. Held to the upload budget, it always gets its turn, however busy the agents are.
- An install that takes a newer Playwright than the release carries starts again: one part of the tool server asked for names of Playwright's own that changed.
- On Linux, a computer's link to its server can be held by the native program: it keeps the connection, says the computer is there, waits and tries again, with the Python program behind it for what comes over the link. A Python side that dies is started again while the connection stays. `galaius config set native_machine_link true`, and `false` to go back: the link changes hands by itself at a quiet moment, one holder at a time, and agents at work go on. A native link that dies leaves the link to the Python one for an hour. Its icon in the panel is then the native program's too, the same icon and menu, a few MB instead of some thirty. Off by default; a computer behind a proxy keeps the Python link.
- On Linux, the programs galaius keeps running on a computer (its link to the server, the tool server, the agents' dispatcher) give back the memory they no longer use, looked at each minute. Before, they kept what their largest moment had taken.
- The desktop app on Linux: a file dropped anywhere on the window goes into the message you are writing, as in a browser. Before, the page was given the file's address and no file, so nothing was attached.
- A step of an agent is said by the sentence the agent wrote for it, however long its command is. Before, a command past 300 characters cut that sentence off and the raw command showed instead.
- The two native programs above and below can be tried in one place first: `galaius config set native_for "~/dev/project"` uses them for the runs and the clients working in that folder or below, and a run's id for that run alone; everything else stays on the Python ones. `galaius config set native_for ""` goes back: a turn under way ends where it began, the next message goes to the Python one. A native dispatcher that dies with messages in hand is not started again for an hour, and a client whose native server fails goes on with the Python one.
- On Linux, the process every message to your agents goes through can be the native program for its whole life, a few MB, where the Python one grows to several hundred: `galaius config set agent_native_dispatcher true`, and `false` to go back. Off by default. A dispatcher already running keeps its runs to their end.
- An agent listed at work opens when you press it, and can be written to and stopped, also when the conversation that launched it had gone on in a new run (its context full, another login). Until now only the files of such a run were served; the rest was refused as « not started from the web on this computer ». A conversation started read-only stays read-only in the runs it goes on in and in the agents it launched, whoever writes to them.
- An agent tells you a thing with its files (`tell_owner(files=...)`): up to 20 documents, pictures or sheets of its own working folder, 100 MiB each, open beside its words. A hidden file, a link, a file outside that folder, one naming or holding a secret stops the whole message, and nothing of it is kept. The same news told again passes only with a file or an explanation it did not have, in the first one's place.
- An agent tells you a thing for one of three reasons only, which it has to name (`tell_owner(reason=...)`): something only you can do or decide, a real risk or loss for you, a result you asked to receive. Something going live, progress or an idea is no longer told.
- An agent explains what it tells you (`tell_owner(explanation=...)`): what it is about, what it changes for you, what you have to do, on the news' page under its line; your phone rings with the line alone. A link to the app's bare address, which shows nothing of the news, is refused.
- An agent galaius starts reaches your mail, your drive and your other connectors through galaius alone. The connectors of your account at Claude, ChatGPT or Mistral are switched off in its run, at its first turn and at each one after, a conversation of your editor carried on from the web included; the sessions you open yourself keep them. No settings file turns them back on there, Claude's cloud tasks, which hold them too, are not offered to it, and neither are Claude's messaging plugins (Telegram, Discord, iMessage). Each run calls with a pass of its own, which the server binds once to that run and its role, in place of this computer's token: a run the server gives no pass calls nothing. A server that knows no passes is asked as before.
- An agent running inside the fence, read-only or not, reads the files joined to its message (a PDF, a zip, an office document) and those another agent hands it: its message says where each one is, and the fence shows that run's own files there, read-only. Before, it was given their keys alone and could open none of them.
- A card an agent puts to you or tells you never holds a time estimate, a day (« tomorrow », « by Monday ») or an hour: it is refused with the words quoted, and written again. The times of your own meetings, opening hours, expiries and bills stay, never an estimate beside them; dates stay. A message the writing model could not rewrite is not handed back to its agent while it holds one. An answer's cost is money or what you have to do. An agent working from your editor also tells you in Galaius the result you asked it for.
- A file of any kind you join to a message on the web (a PDF, an office document, code, a zip) reaches the agent whichever way its conversation runs: one open in your editor or an agent CLI is told where the file is on this computer, one started here takes it with `galaius agents send --attached KEY=NAME`; every role that reads files can open what a message hands it (`open_file`), whatever its own tool list. Before, only a conversation started from the web received files, and the others lost them without a word.
- Signing a computer out (`galaius logout`), or signing it in as another account, puts what it kept for the account before out of the next one's reach: the conversations started from the web are no longer listed, read, messaged or stopped by it and those at work are stopped, nor are their files, the projects put here from the web, the coding-agent logins signed in from its pages, the writes waiting for a review, the passkeys that may watch the screen and the functions its workflows call. Nothing of them is deleted: the same account signing in again on that computer finds them back. Screen sharing goes off and error reports not yet sent are dropped. A computer signed in by an earlier version does not know who let it in: unless its server says so as it signs out, what it kept stays closed to every account. While an account is away, nothing it left waiting starts by itself (a message, its agents' reports, an agent waiting in line), and the conversation search finds none of its web conversations; an agent of it that will not stop keeps another account from signing in. Two limits. On a computer an earlier version already signed in to another account, what the account before left there stays open to the one signed in now. And this keeps web accounts apart, not people sharing one system user: an agent allowed outside its fence reads that user's files, these included.
- A file joined to a draft opens from your computer even when the agent that wrote the draft was started in your editor or a terminal: your computer keeps a record of each file a run hands over with a draft, and gives that file alone. A computer linked to an account anew gives none of the files recorded before.
- A file or an image an agent made opens from your computer whichever run of its conversation made it. A conversation started from the web goes on in a new run when its context is full or its login changes, and your computer refused the files of those later runs.
- Each turn of an agent opens naming the language your Galaius app is set to, so the titles and lines it writes for you are in it. The server tells this computer when it connects and when you change it.
- An agent's report reaches the run that asked it at the next look even when that look fell in the moment between the agent's end and its turn's message being closed: the report is handed at the look after, and the run stays named as owed it meanwhile. Before, nothing looked at it again until another agent's end. An agent read as cut after its end (set aside for a place) stops being named at the next look, a hand-back still gathering included.
- A run whose agent just ended says so at once: that agent's record names the runs its report is on its way to, in the same write as its end, until the report is queued to them. A list of agents at work can keep such a run's line through those seconds. Before, nothing said a report was coming until this computer's next look, up to 10 s later, and the run read as not at work meanwhile.
- A computer whose conversations launched more runs than its list holds (200) now hands the rest on beside the list, 20 a minute at most, the newest first, so each one's copy can be taken off the computer. Before, the agents inside a long conversation were never brought up at all. A computer whose galaius starts again (an upgrade, a reboot) goes on from the page it was handing, its place kept in a file beside its runs file; before, each start began again at the newest and a long history's oldest runs were never reached.
- A review of an answer (reflection, frustration analysis) is asked only for words you wrote: a conversation's first message counts when the web says you typed it, never the prompt of a step a workflow ran on your PC (a rewrite of a draft was reviewed as your message).
- VS Code: the tool server the extension offers the editor's own tool list starts. It runs the galaius installed on this computer (the one an upgrade keeps current), and with none installed the published source through `uvx`. Before, it asked `uvx` for a `v<extension version>` tag the repository never cut, so the install failed at its git step and the server never started.
- A coordinator's answer is reviewed (reflection, frustration analysis) only for what you wrote, and the review is handed your words as you wrote them. A run that took over from another is never taken for one you started: its brief is the runtime's, not yours. A review's report wakes no one, even when it waited for a place or its coordinator or itself was replaced meanwhile: its open rows are on the coordinator's next turn. (A review's report could open a new coordinator turn, which ended, and was reviewed again: seven coordinators in half an hour, one acting on a message you never wrote.)
- An agent that had answered is never read as cut because a note came after its answer: only a turn begun since makes it cut.
- A question an agent puts to you is one you can answer: never about its own tests, guards, copies or checks, never the same thing twice in a conversation (the next run of it gets your answer, or your silence, handed back), one language per card, one short line under each answer saying what happens for you, and read cold by a small model before it shows when your server offers one. A run that takes over inherits the waiting card instead of asking again, and your answer reaches it.
- `ask_owner` says what silence means: a card you do not answer decides nothing, and its act stays not done.
- An agent asking for another on a model its role's rule does not rank is refused by the call itself: `galaius agents spawn --model` exits 2 with the reason and prints no id, the `agent_spawn` tool answers the same error, delegations and community agents included. Before, with every place taken, the call printed an id and exited 0, and the line refused the model minutes later.
- A message sent from the web to a conversation open in your editor goes into that very conversation, instead of being refused: a hook in Claude's own settings hands it to the session at its next step, once, and it can be taken back until then. It is handed under your heading only when the server says you typed it; anything else says it was passed on. No second process ever resumes a session your editor holds.
- A model out of usage never stops an agent: the next one down takes over. A role's quality floor (`aa.intelligence >= 93%`) is its first choice, not a wall: with every model clearing it used up, the best one under it starts at once, its price caps, capabilities and program clauses kept, and the run says which model it came down from. « You've hit your Fable limit » holds that family alone, never the login's other models; a model an account is not served leaves that login's list. A cut run has one successor at most, and a message sent to it reaches that one; it reads `handed`, not `replied`, until that run's model answered. A start already paused goes on as soon as one of its logins answers.
- An agent woken by a message (yours, a child's report, another session's) goes on itself while its own program has a model on any of your logins: another program ranked above the model it runs on no longer replaces it, and a model a program does not list for your account is never moved to. When another program does take over, the new run is told what you already read, and the run it replaces reads done, not cut.
- A start waiting in line across an update is launched by the version installed when its turn comes, never by the one it was asked under. An entry of the line written by another version is left as it was; the version before an update no longer marks it failed and drops its task.
- A coordinator you talk to in your own editor or terminal calls the roles a coordinator run calls. An agent CLI's conversation you opened yourself (Linux with systemd: its process lives in a desktop app's, a terminal's or a login's scope) asks as the coordinator role where a role names its callers; before, it asked as no one and such a role refused it (« an agent outside galaius's runs may not call … »). An agent CLI started by a service, a `systemd-run` unit or in any other scope (a task's, tmux's, a container's) is still no one, and so is every one on a system without systemd.
- A role that names its callers is never started below a run of its own: two roles naming each other could call back and forth without end. The one above is asked instead.
- The critic round cap holds however a maker asks. A critic asked again after it answered is the next round even within one long turn of the maker (one maker got six ux and six visual rounds on one slice, the count read two), and a fresh maker on the same branch, handed nothing, inherits the rounds already spent on it (the branch is read from the linked git worktree its CLI last worked in). Critics asked together before any of them answers are still one round.
- An entry that only seems to match no longer starts: a start weighs the task it is started on, and the entry passes only with the central sub-task and 60% of all of them covered, each cover quoted from its text (a labelling tool scored 1/4 for « UI spacing review » and still started). Our own skills and roles are reported for librarian only for a need they cover; for another one they show « not for this need ». A community search waits 30 s for the server's public searches instead of 5, retries a timeout or a 502, and says in one line when the server gave no answer, never a traceback.
- An entry is judged on what it says, not only how it says it. Each judge lists its concrete claims (a value, a threshold, an API, a command) by line and checks each against the source governing it (WCAG, a platform's guidelines, a library's docs); a claim one judge contradicts goes to the other with that source, and a claim both contradict refuses the entry, printed with its source (a well-written skill asking for 24 px touch targets at most scored 6/6 on form and could start). An entry neither piloted nor judged correct starts only once piloted. Community prompts are judged the same way (never started), and `galaius agents assess` judges named entries, our own skills (`skill:<name>`) and roles (`role:<name>`, or `--own` for all): ours below threshold are listed for review, never refused.
- `galaius agents pilot` pilots build skills too: on a domain whose tasks are builds, our role builds each page with and without the skill, each page graded as it renders in a headless browser (one probe per known defect, the judges for wording), `--max-usd` capping the arms' spend. An entry refused for the pilot's task is passed over and the others go on; a pilot verdict refuses only needs of its own kind (a failed review pilot no longer refuses a build need).
- A peer call (`agents spawn --machine` and the others) whose runner closes before answering, as a restart does, is said in one line, never a traceback; for a start, that line says it may have gone through, to check before sending it again.
- Linux: a native program (`rust/front`) answers `--version` and does the waiting of `agents wait`, holds a queued spawn's place and keeps a dispatcher at rest, so none of them holds a Python process. Each computer builds it itself, from the commit its signed release names, when it has cargo and a C compiler; without it, or switched off (`native_build`, `GALAIUS_FRONT=off`), everything runs in Python.
- A login one agent start confirmed is believed by the next for 5 minutes while the CLI's sign-in files stand unchanged, instead of two
  `claude auth status` per start. Experimental and off by default, Linux: with `GALAIUS_PRELOADED=1` this computer's running service keeps a
  process with the CLI already loaded and `galaius agents spawn` runs in a fork of it; that fork does not yet see its caller's process
  ancestry or settings exactly as its own process would.
- Agents start sooner. A start works from the catalog, tool list and switch rule on disk while the server's last answer for them still covers the moment
  (this computer's running service renews them every 15 s; with none, an answer covers 5 s), so it asks the server nothing: a change made on the web
  reaches new starts at the next renewal. A change this computer writes to its workspace is read again at once. On Linux `galaius agents spawn` returns
  as soon as the run is on record with its agent's process up; the look for a vendor's quota refusal, and the next ranked model after one, run on after
  it, and a start failing then marks the run failed and reports back to the run that asked. Benchmark scores are matched through one index at load
  (147 ms to 4 ms on every command). Measured on one PC (load 7, five starts of one small task): agent process up 8.3 s to 3.5 s, run id printed
  15.9 s to 3.6 s.
- Agent runs: one model walk (`galaius.agents.limits.walk`) decides where every turn runs: a launch, a resume, a refusal in the middle of work, an overloaded API and a lost
  login all take the first row of the role's table that nothing shuts (a usage window, a model pool, an overload, a lost sign-in; each a shut entry with its reason and the instant
  it can be asked again), on the first login of his that can run it, else the next program of the table; a request is never refused for what this computer remembers.
  A vendor 529 shuts that model from its first refusal, whoever sent the turn; a cut run comes back at once where a unit can run and otherwise when the first one reopens,
  never left to a person after a count of backoffs; a lost login no longer waits for a sign-in while another login or row answers. This computer reports its shut entries beside its usage.
- An agent sees what it captures: `screenshot` (page, element, window, screen, `target="file:<path>"`) and each `run_actions` screenshot step now return the picture to the calling model by default, with the same text as before; no `query` and no model call is needed to look. `query=` still asks the configured vision model, and `return_image=false` keeps the text alone. The picture handed over is at most 1280 px wide (`GALAIUS_SCREENSHOT_MAX_WIDTH`; a call's `max_width` wins) and 2048 px tall, with a note mapping its points back to the capture; the saved file and the vision model get the full capture. A recording's sampled frames are sized the same way. A run whose model takes no image input gets the text and is told so.
- `report_issue` (and `galaius report`) records a report in a private file on this computer and says where; it no longer files a public GitHub issue or returns an issue link unless the call says the person asked (`public=True` / `--public`).
- Browser tool: `press` is accepted in `run_actions` (the schema refused it) and holds a finger on a touch context: trusted touchstart / touchmove / touchend through CDP (Chromium; Firefox / WebKit contexts only tap and say so), and at 0.5 s without a move the trusted `contextmenu` a phone raises on a long press, the touch ending cancelled so no click follows (`long_press=false` keeps the bare touch sequence). `move_to` / `move_at` drag or cancel while held, `capture` (+ `path`, `query`) returns a frame taken before the release, a cut-short hold lifts the touch without a tap. A test walks every action class against the schema union, the announcement and the `run_actions` description. Native windows do not take `press`.
- Agent runs: a run that ended never starts again by itself: a queued message older than 2 h (`agent_message_expiry_hours`) expires and its run's transcript says so, a person's stop always holds. A turn cut by a power-off before it answered is sent again, one that acted is taken as done. An API overload (529, 500, 502, 503) cuts a run and resumes it after a backoff instead of failing it; a process cut comes back by itself only within a day of its end. A run whose tool call only sleeps gives its agent place back. Agent processes start lighter (a dispatcher 131 -> 109 MB).
- Agent efficiency: `galaius conversation slow` adds, per run and per role, the share of tool calls spent on process bookkeeping and whether the run
  started with less than its role's normal (tools, MCP servers, skills, memory notes, read from its `system init` line against the role's runs of
  the last 14 days; no verdict with fewer than 3 peers), a run ended by a vendor error, and a model or effort below the role's rule. `galaius doctor`
  gains an `efficiency` area (start below the role's normal, over 20% bookkeeping, a wait over 15 min for an agent place, a vendor-error end) and a
  finding for spawns waiting over 15 min for a place. `galaius conversation check [--post]` is the same read over the last 6 h; `--post` sends what
  broke to the run his latest web message reached, once per window, and nothing when nothing broke. Thresholds: `EfficiencyLimits`.
- What reads as his frustration (`settings.FRUSTRATION`, used by `galaius conversation messages` and by the turn reviews) knows more of how he writes it: curses beyond the first
  few, « fed up », « sick / tired of », « I'm scared / sad / worried », « big / major problem », « no further errors would be tolerated », « should never be able to … », a slow feel
  (« laggy »), « please just … », « ??? », « 50 times », « plz », « stop fixing », « I don't think you understood », and the French « j'en ai marre », « inadmissible », « pas normal ».
  What dictation appends (`Dictated by voice: …`) and what he pasted (a trace, an indented block, a quoted `>` line, a timestamped log line, a diff's body lines, a prompt) are no part of what it reads; `i hate` and `frustrated` count only said of himself or of a thing (« I hate this », « I'm frustrated »), « should never » only as « should never be able to / happen », and « I don't think you understand », « red flag », « je t'ai pas demandé », « please get working » are read. `galaius conversation messages` also counts his answers to Claude Code's question cards (marked `/card`), read from the sessions' own files.
  `galaius conversation messages` also counts his answers to Claude Code's question cards (marked `/card`), read from the sessions' own files.
- `galaius conversation messages` reads what he typed in editor and terminal sessions of Claude Code and Codex too, from the conversation index `galaius agents
  search` builds (his prompts only, credentials masked, a headless agent session never his), marked by where he typed it (`web`, `claude`, `codex`), with
  the project, `!` for what reads as frustration, and per day and per project how many and how many frustrated. `--source web|editor`, `--project`, and the
  index is brought up to date for up to 20 s first (`--no-refresh` skips it).
- A fenced run shows the libraries its PC preloads (`LD_PRELOAD`, read-only at their own path): no shell it opens begins with the loader's « cannot be preloaded » line. A run listing (`galaius conversation`, `galaius run`) reads `done` for a run whose process ended cleanly and `starting` for one coming back for a held message, in the minutes before the registry settles it; `gone` stays for one whose process vanished with no clean ending.
- `galaius conversation messages` lists what he typed in the web app lately (time, conversation, the run it reached, his words; `!` and
  `--frustrated` for what reads as frustration: his wording, several « ! », an ask he already made), and `galaius conversation slow` says where the time of each run
  went, from its transcript: parked between turns, waiting (on agents, deploys, CI, timers), tools, model, idle, `dark` (no run wrote for
  15 min: the computer off, or everyone waiting on him) and the time a spawned run was queued before it started, per run, role and
  conversation, with the longest runs first; a tool call still open counts to now, and what is waiting on him (a question he has not answered) is told apart. Same engine, same filters, `--json`.
- `galaius doctor` now answers « what is wrong with this PC and its app » in about a second of its own work: the link to the app (what the tray
  icon shows, the app's last answer to a hello, the last trouble from the journal), the app's build and whether it answers, galaius user units
  that failed or loop (with the unit's own last line), failed spawns and agent memory, limits in force, and CI of main through `gh`. Findings
  first; an area that cannot be looked at says why; the exit code is the number of findings; `--json`. The earlier setup check (command,
  providers, Playwright, desktop, model selection) is `galaius doctor --environment` (`--fix` implies it).
- `galaius run <id>` describes one run from its record: status and process, the model it got and why (candidates, what was passed over, a
  limit that refused it), how it was cut or stopped, parents and children, the messages its queue holds with their errors, its last report,
  and whether a commit that report names is reachable from the build the app serves. No id: the run asking. `--json`.
- The run machinery repairs itself when its own code breaks or the PC restarts. A message to an ended run whose resume raises a bug of
  galaius's own (an attribute missing, a wrong type) goes at once to a fresh run of its role carrying the message and the ended run's
  last report, each recording the other (`relaunched_from`, `replaced_by`); the hand-back watch tries a failing hand-back with growing
  pauses and reports it once, not at every look. A queued spawn survives a reboot: its place in line is kept and its waiter started
  again by the machine service, up to three times. A close saying DONE on a commit that no remote holds, after a child of the run passed
  it, is refused at the end of the turn.
- `galaius conversation` reads what ran without a script over the run records: `recent` (a conversation's runs as a tree: status, role, model,
  login, length, spend, last words or the limit that cut it), `last` (a run's last report and how it ended), `stats` (counts, tokens and
  spend by status / role / model / login, runs cut by a limit, `--live`: places taken, who waits, the agents' memory) and `limits` (each
  login's usage windows, pools, what this PC passes over). One query engine, filters as options (`--conversation`, `--since`, `--role`,
  `--status`, `--model`, `--login`, `--cut`, `--all`), `--json` for programs; local files only, ~0.7 s over 5,000 records. A run asking reads
  its own conversation. `galaius agents list` no longer refuses a conversation whose root run has no session id (« Session identity
  required »), lists the last 24 h by default (`--since all` for more), and past 20 s says where it is stuck instead of hanging.
- A stopped conversation whose subscription login cannot take its next turn (usage window shut, sign-in lost, or its model refused
  there, a model family's weekly pool included) resumes on another subscription login that can, session carried, same model;
  with none, the next ranked model on its own login. What the vendor refused is kept in one typed record per login
  (`quota-usage.json`, replacing `quota-cooldowns.json` and `quota-paused.json`; remembered refusals do not carry over).
  A turn cut by one login's window resumes at once on his other login. When every model of its provider is shut on every login,
  its waiting message goes to a successor run on another installed provider (the same walk a spawn takes across providers), the session
  itself never crossing providers.
- Projects put on a computer from the web live in galaius's own folder: `~/.galaius/projects` (Windows `%USERPROFILE%\.galaius\projects`),
  no longer the visible `~/galaius/projects`. At connect each project there moves, one folder at a time, with its conversations; a
  folder in use, a link, a hidden name or a name already taken stays where it is and moves at a later connect (`galaius machine projects-move`
  prints the plan first). Every other file of `~/.galaius` (keys, logins, run records) stays outside an agent's view.
- A spawn waiting for a place is held by a lean process (`galaius.agents.spawn_wait`, ~20 MB) instead of a full galaius
  one (~100-300 MB each); only the next in line starts the full waiter. Measured with 6 queued spawns: 600 MB → 183-222 MB.
- The `galaius` package sits at the repository root (`galaius/`), no `src/` folder; the wheel and
  every module path are unchanged.
- Relayed agent messages open with `[Galaius agent provenance]`; readers accept any
  `[<name> agent provenance]` header, so transcripts written before still read as before.
- Windows: saved keys are sealed under a new DPAPI entropy; run `galaius login` once after upgrading.
- `galaius migrate` and the installers' move of a pre-0.44 install are removed, as 0.44.0
  announced. A computer still holding the former install folder installs galaius fresh and signs in again.
- `galaius` is grouped into domain packages (no source folder over 20 files); every module path
  changed (`galaius.<domain>.<module>`), the `galaius` command and MCP server names did not.
- Windows: the PC program no longer opens console windows. Every program a galaius process with no
  console window starts gets none either (`galaius.host.windowless`), and its Python children run
  under a hidden console that what they start shares (a script step's own git, an agent CLI).
- `galaius login` never asks anything in the terminal (no server address, no agent question, no
  `--yes` any more). `galaius login --detach`, what the install lines run, opens the approval page
  in the browser, hands the waiting to a background process (its output in `login.log`) and ends on
  « Installed: continue in your browser » (« Installé : continuez dans votre navigateur » in French: the install's
  language, Windows' display language or the first set of LC_ALL / LC_MESSAGES / LANG), then how long the code lives.
- `galaius login` asks nothing after the web approval: the computer goes online at once (waiting
  up to a minute for the server to see it) and its agent settings are set on its page on the web
  (agents stay off until then; `--agents`, `--agent-folder`… still set them ahead).
- A computer that does not come online says why, in the terminal and on its page: its background
  service could not start, stopped (with its last log lines or Windows Task Scheduler result),
  cannot reach the server, or crashed (`POST /v1/machine/problem`, galaius-core `MachineProblem`).
- macOS: a launchd agent keeps the computer connected from login (not yet run on a real Mac).

## 0.44.2 — 2026-10-07

- `galaius migrate` no longer stops on `uv` or `login-server` held by both folders: the installer
  recreates them first, so galaius's copy is kept and the former one deleted.

## 0.44.1 — 2026-10-07

- `galaius migrate` moves the former folders' entries into a galaius folder the installer already
  started (its `login-server`, its uv); only a name both hold is left for the person.

## 0.44.0 — 2026-10-07

- Renamed the product to galaius: the package, the `galaius` command, the `galaius` MCP server (tools
  `mcp__galaius__*`), `GALAIUS_*` settings, `~/.galaius` and the `galaius-core` dependency.
- `galaius migrate` (run by the installers) moves a computer's former install once: its folders,
  `config.env` keys, background service, MCP registrations, former command and VS Code
  extension. It is removed in the next release.

## 0.43.0 — 2026-09-14

- Rank each agent's criteria across providers, then select the first locally available candidate. Record skipped candidates and their reasons.
- Preserve provider permissions when choosing Best available in VS Code; show one ordered model ranking.
- Enforce Claude role tool availability on initial and resumed turns, including per-run tool exclusions.
- Carry pinned server prompts and mesh configuration through the same provider launch contract. Refuse tool policies an adapter cannot enforce.

## 0.42.0 — 2026-09-13

- Share portable tool preferences through the signed-in account, with revision checks and verified caches across CLI, TUI and VS Code.
- Restore server-owned prompts and agent configuration into disposable local projections.
- Scope launched-agent listings to the current conversation and report missing ownership explicitly.
- Validate provider permission modes before model policy resolution; preserve actionable CLI errors.
- Report recording artifact paths, requested and measured frame rates, and browser reload effects through typed results.
- Correct shared extension field colors and spacing; preserve unsaved settings on conflicts or disconnects.
- Install reviewed local wheels into separate runtime directories without restarting existing sessions.

## [Unreleased]

### Added

- **`click` takes a `button`** — `"left"` (default), `"right"`, or `"middle"`, on both the browser and
  desktop/nested surfaces. A context menu gated on `Qt.MouseButton.RightButton` was previously
  unreachable through `run_actions` (#91).
- **`resize` action** for desktop/nested windows — check a layout at an exact width after launch
  instead of shelling out to `xdotool windowsize` (#84). Browser targets keep using `emulate_device`.
- **`launch_app(replace=True)`** (the default) stops whatever was launched into the sandbox before
  starting the new app, and refuses to launch a command that is already running. Pass `replace=False`
  to run two apps side by side (#92, #87).
- **`target="nested:wid:<id>"`** — a drift-proof sandbox window handle, printed next to every title.
  A title target silently followed whichever same-titled window was topmost (#87).
- **A bare `wait_for`** (a `timeout` with no `selector`/`text`) is now a pause rather than a validation
  error, and works on desktop targets too. It was the single most common `run_actions` failure in real
  client logs.

### Fixed

- **The sandbox actually contains what it launches.** Wayland/session variables are scrubbed and
  Qt/GTK/SDL pinned to X11, so an app can no longer render onto the host compositor and simply never
  appear (#85); URL openers (`xdg-open`, `sensible-browser`, `gio open`, …) are shimmed onto the
  child's `PATH`, so a sandboxed app can no longer navigate your real browser window — `$BROWSER`
  alone did not stop this, because `xdg-open` resolves the desktop mime association first (#83).
- **A raw `x,y` click is literal.** It was being snapped to a cached element's centre, so after a
  layout change the click landed somewhere other than the pixel asked for and was reported under an
  unrelated widget's name. Coordinates are now reported as acted on, with a stale-detection warning
  when refs predate a layout change (#81, #88).
- **A wheel can no longer resize or kill the window it scrolls.** Window geometry is a post-condition
  of `scroll` and is restored if the wheel changed it; a window that dies under the wheel reports a
  named cause with the app's own output instead of a later mystery empty sandbox. Wheel clicks go out
  as one ordered, delayed sequence rather than racing processes (#82, #88, #90).
- **A dropped desktop `type_text` reports FAILED** instead of "typed N chars". galaius already
  verified the text never appeared and retried; it discarded that verdict (#93).
- **Browser sessions self-recover from zero tabs**, naming whether the browser died or another caller
  closed the last tab on the shared session (#89).
- **Recording a window larger than the sandbox works.** x11grab cannot grab past the screen, so an app
  whose minimum size exceeds the display (gnome-calculator) failed to record outright; the region is
  now clipped to the screen.
- **Sandbox failures explain themselves** — a dead nested X server decodes its exit signal (SIGKILL is
  named as an outside kill, typically the host OOM-killer) and carries the last app's output (#84).
- **uinput device creation is verified from sysfs, not `xinput`**, which only ever saw XWayland's own
  devices — so the check failed on Wayland hosts where the device was fine (#79).
- **Video verdicts state their sampling floor.** Frames are sampled at `video.fps`, so an effect
  shorter than one interval reads as simultaneous; a real 100 ms stagger was reported flatly absent.
  The floor is now part of the answer, pointing at `document.getAnimations()` for CSS timing (#86).

## [0.11.0] — 2026-06-26

### Changed

- **Stable refs within a session (#35).** A DOM `ref` (`eN`) no longer renumbers on every scan: a
  node that survives a re-render KEEPS its ref, and only genuinely new nodes get the next number from
  a session-monotonic counter (reset only when the session closes). So a ref captured before an SPA
  re-render still points at the same node — and because a number is never reused, refs stay unique
  without the old clear-every-scan (this also subsumes the #29 collision fix).

### Fixed

- **`hover` settles CSS transitions before returning (#49).** A `:hover` effect already latches into
  a capture (verified live — the state applies and persists across calls); the reported "no visual
  change" was a screenshot taken MID-transition (a `duration-500` read at t≈0 → `transform: none`).
  `hover` now waits (bounded) for finite CSS transitions/animations to finish, so an immediate
  screenshot shows the final hovered state — without blocking on infinite (spinner) animations.

## [0.10.0] — 2026-06-26

### Added

- **`verify_ui(requirements, …)` — requirement-anchored acceptance.** The complement to `review_ui`'s
  open-ended discovery: hand it the literal checklist a freeform critique glosses ("the coin pill shows
  a GOLD coin, not a flame"; "the bottom nav has exactly 4 tabs") and it returns one PASS/FAIL per
  requirement, each naming the exact element + the observed value as evidence. Presence isn't enough —
  the form/color/count/state must match (the presence-but-wrong-form defect freeform critique misses).
  Captures like review_ui (incl. `target="file:<path>"` and a `reference` design to judge against).
  Completes the judge → measure → verify trio (review_ui discovers, measure_ui quantifies, verify_ui
  accepts). Closes #46.

## [0.9.0] — 2026-06-26

### Added

- **`measure_ui` — deterministic pixel measurement (no VLM).** Real usage showed agents never
  trusted the model's prose verdict — they ran their own WCAG contrast calculator on raw pixels. This
  makes that a primitive: `region="x,y,w,h"` → the two-colour WCAG contrast ratio (with AA/AAA
  PASS/FAIL) + dominant colours + the largest uniform "empty" band; `point="x,y"` → the exact hex
  colour. No model call → no false confidence, fully reproducible, zero spend. Backstops `review_ui`
  (the VLM flags a suspect, `measure_ui` confirms the number). Closes #45.
- **`target="file:<path>"`** on `screenshot` / `review_ui` / `measure_ui` — analyze or measure an
  EXISTING image file instead of capturing (an artifact produced out-of-band). Closes the #44
  capability gap.

### Fixed

- **`screenshot(path=…)` no longer silently clobbers an existing file and mis-describes it.** `path`
  is an output sink; capturing over an existing file now says "overwrote existing file" in the result,
  and analyzing a file has a first-class path (`target="file:…"`) that never writes. Fixes #44.
- **Idle session auto-close no longer logs the agent out.** A session closed by the idle reaper
  (`GALAIUS_SESSION_IDLE_TTL`) stashes its `storage_state` (cookies/localStorage + url) and restores
  it on the next use — idle browsers still free their CPU/RAM, but a returning agent keeps its login.
  Fixes #36.

## [0.8.0] — 2026-06-24

### Added

- **`transcribe` — audio understanding + speech-to-text.** Point it at a local audio/media file
  (mp3/wav/m4a/webm/ogg/flac, or the audio track of mp4/mov — e.g. a clip from `download_asset` or a
  `record(path=…)`) and get the transcript back; with a `query` it answers about the audio instead.
  Understanding is *acoustic* (it hears tone/speakers/music) when the audio model can take audio in
  chat (Gemini, gpt-4o-audio), and transcript-based with a transcription-only model (Whisper,
  gpt-4o-transcribe). Routes through litellm's transcription endpoint (`litellm.atranscription`).
- **`audio` model role + `MMAU` benchmark.** New `audio.model` setting / `GALAIUS_AUDIO_MODEL`
  (auto-resolves to the best available audio model, Whisper as the transcription fallback). MMAU is
  the headline audio-understanding benchmark (the audio analogue of MMMU/Video-MME); transcription
  quality is ranked by Word Error Rate on the HF Open ASR Leaderboard.
- **`MLVU` benchmark** — long-form (3 min–2 hr) video understanding, the complement to Video-MME.

### Fixed

- **The `video` role no longer mirrors the image list.** It used to offer *every* vision model
  (Claude, GPT) even though those don't take video; litellm's `supports_video_input` flag never
  populates, so native-video capability is now a curated family table (Gemini / Qwen-VL / InternVL /
  Amazon Nova) — the video picker, recommendations and default are genuinely video-capable. galaius
  still drives a non-native model for a recording by sampling frames, so nothing regresses (the video
  chain falls back to a frame-sampled VLM when no native-video model is keyed).

## [0.7.0] — 2026-06-24

### Added

- **`review_ui` — a first-class UI critique.** Captures any target (browser / desktop window /
  screen / nested sandbox) and returns a STRUCTURED, severity-ranked list of what's *wrong* — low
  contrast/unreadable text, overflow/clipping, truncation, misalignment, broken/empty/error states,
  occluded (black) regions, tiny tap targets, off-theme colors — so an agent can JUDGE a UI without
  hand-writing a vision prompt (real usage showed agents re-typing the same elaborate "flag every
  low-contrast / overflow element" query dozens of times, and most never judging at all). Findings
  are machine-readable (`severity/category` + location + fix). A `reference` image switches it to a
  divergence review (build vs. target — wrong accent, missing nav), which judges against the actual
  reference instead of a generic ideal — the failure mode behind confident-but-wrong "looks good"
  verdicts. The rubric deliberately scores intrinsic, observable defects, not subjective taste.

### Added

- **Phone/tablet-shaped sandbox displays** (#37/#42 cluster). `launch_app` takes `device="phone"`
  (412x915) / `"tablet"` / `"desktop"`, or `size="WxH"`, so a mobile app gets a correctly-shaped
  nested display instead of the 1280x800 desktop default it looked wrong in. The launched window is
  fitted to fill the display (a Flutter app otherwise mapped as a 10x10 speck in the corner), and
  asking for a new size transparently respawns the shared sandbox. Verified driving the real app at
  phone size — renders portrait, filling the frame.
- **Key chords on the Linux uinput backend.** `key("ctrl+a")` now holds modifiers and taps the final
  key (previously the local backend only handled a single key and raised on a chord); the chord
  grammar is shared with the macOS/Windows backend.

### Fixed

- **Nested capture is no longer a frame stale** (#40/#41). A nested window is grabbed by its live
  screen region (`maim -g`) instead of its backing pixmap (`maim -i <wid>`), which under software GL
  kept the PREVIOUS screen's pixels after an in-app navigation — so `screenshot` lagged a frame
  behind `get_interactive_elements`. Both now reflect what's actually on screen.

### Added

- **Idle browser sessions auto-close** so a long-lived MCP server (one per open editor window)
  stops accumulating Chromium instances that linger — and CPU-spin on a left-open page — for the
  whole life of the client. A background reaper closes any session whose browser has been idle past
  `GALAIUS_SESSION_IDLE_TTL` (default **900s**; `0` disables); it re-opens lazily on next use (a
  non-default session starts fresh — cookies/login aren't preserved across the close). `list_sessions`
  now shows each session's idle time and the auto-close policy. The reaper also tears down a dead
  nested sandbox so no `<defunct>` Xephyr lingers.

### Fixed

- **A browser `ref` now survives between tool calls** (#34). A `ref` handed out by
  `get_interactive_elements` / `get_page_state` / `screenshot` failed with "Element N not found"
  the moment it was used in a *separate* later `run_actions` call — even with no navigation or
  re-render. Cause: a tab-less scan registered the element map under key `None` while `run_actions`
  read it under the hardcoded tab `0` (`None != 0`), so the lookup always missed. The element map
  now keys on the active tab consistently, `run_actions` starts on the active tab, and a ref also
  resolves directly against the live `data-galaius-ref` attribute (which persists across calls) —
  so a ref clicks even if the server-side map was cleared. Refs are now a first-class cross-call
  handle, no re-annotate-every-call workaround needed.

### Added

- **`target="screen"` desktop automation now works on macOS and Windows** (#24). The PortableBackend
  is wired through the MCP tool surface: `screenshot`, `run_actions`, `get_interactive_elements`
  with `target="screen"` capture + drive the real desktop on macOS/Windows (not just Linux).
  `list_desktop_windows` reports the screen target there; window-title targets and the `launch_app`
  nested sandbox stay Linux-only with a clear, actionable message. The whole path is verified on the
  **macos-latest + windows-latest CI runners** — capture, pointer round-trip, and the
  `target="screen"` tool resolution all pass on the real GUI sessions (3/3 on both, and a dedicated
  CI step shows the per-test result). The cross-platform goal: browser everywhere, plus real
  screen-level desktop automation everywhere.

## [0.3.6] — 2026-06-18

### Added

- **Cross-platform desktop backend for macOS/Windows** (#24). `PortableBackend` drives the real
  desktop via `mss` (screen capture) + `pynput` (pointer/keyboard) — OS-native underneath (Quartz /
  Win32 / Xlib) — so `target="screen"` automation has a real backend on macOS and Windows, not just
  Linux. `select_desktop_backend` picks it for `local` off Linux (Linux keeps the deeper
  uinput/X11 `LocalBackend`; the `nested` Xephyr sandbox stays Linux-only).
- **The macOS/Windows path is now tested on real runners.** `tests/desktop/backend/test_portable_backend.py`
  exercises capture + pointer round-trip on the **macos-latest and windows-latest** CI matrix (the
  genuine GUI sessions), self-skipping on Linux and skipping-with-a-diagnostic when a host denies
  Screen-Recording/Accessibility — so there's a reproducible mac/win desktop test, not an
  unverifiable claim. (MCP-tool exposure of mac/win desktop targets follows once CI confirms the
  backend on those runners.)

## [0.3.5] — 2026-06-18

### Fixed

- **The nested sandbox no longer dies under concurrent galaius servers** (#33). The Xephyr/Xvfb
  display number was hardcoded to `:99`, so several MCP servers (a user can have many) fought over
  it and the loser's display died seconds after `launch_app`, taking the launched app's windows
  with it. The sandbox now starts on the first FREE display (probing the X lock/socket) and retries
  the next free one on a startup race, reaping a failed server so no `<defunct>` Xephyr lingers.
  When a launch still maps no window, `launch_app` reports the X server's health/exit output instead
  of only the generic Qt-helper targets. Verified: two concurrent sandboxes now take distinct live
  displays.

### Added

- **`double_click` and `select_text` actions** (#32). `double_click` selects a word / fires a real
  dblclick (two `click`s don't coalesce); `select_text` makes a real DOM Selection in an element —
  so a selection-gated control (a Lexical/Payload inline toolbar, a colour swatch) can be actuated,
  which `drag` (HTML5 drag-and-drop) couldn't. Verified live in a contenteditable.

## [0.3.4] — 2026-06-18

### Fixed

- **Qt/menu popups are captured** (#31). A `QComboBox` drop-down (and any menu/tooltip) opens as a
  separate override-redirect window that a per-window `maim -i` never included, so the capture
  showed the control still collapsed. The nested capture now composites mapped override-redirect
  windows overlapping the target (a screen-region grab anchored at the window origin). Verified live
  driving a real PySide6 `QComboBox` in the sandbox.
- **Flutter blurred bars no longer render as a black strip** (#28). A Flutter `BackdropFilter`
  blur (e.g. a `ConvexAppBar` bottom nav) composites to solid black under the sandbox's software GL;
  `launch_app` now detects a Flutter Linux bundle and adds `--enable-software-rendering` (Skia CPU
  raster, no GL), so the bar renders and is tappable. Verified launching the real bundle.
- **Capture/input prefer the rendered window** (#28, #1). When a title matches several top-levels —
  a Flutter app exposes both its app-id window (`com.example.notes`) and the titled one (`notes`),
  one of which can be a transient black helper — window resolution now ranks a rendered window
  above a black one, so capture and clicks never land on the unrendered helper.

### Verified

- **Sandbox Chrome `--app` keyboard input** (#25) confirmed end-to-end on a multi-field login form
  (click field → type; each field receives its text) — the focus-by-resolved-wid + `--sync` fix
  from 0.3.2. Opt-in e2e reproductions added under `tests/test_sandbox_e2e.py`
  (`GALAIUS_LOCAL_E2E=1`).

## [0.3.3] — 2026-06-18

### Fixed

- **`data-galaius-ref` is unique per snapshot** (#29). A re-render could leave a stale ref on a
  surviving node while a new node got the same `eN`, so a click-by-ref hit Playwright's strict-mode
  "resolved to 2 elements". The DOM scan now clears all prior refs first, guaranteeing uniqueness.
- **A multi-match selector click targets the first VISIBLE element** (#29). `:has-text('Annuler')`
  / duplicated link text (breadcrumb mirroring the sidebar) used to click whatever was first in DOM
  order — often a hidden one, so the click silently landed wrong. It now picks the first visible
  match, and a genuinely ambiguous locator returns an actionable "narrow it / use a ref" message
  instead of Playwright's strict-mode dump.
- **Tab-less captures follow the active tab** (#30). After `new_tab` / `switch_tab`, a standalone
  `screenshot` / `get_page_state` / `get_interactive_elements` captured tab 0 instead of the tab the
  agent switched to. The session now tracks an active tab that those tools default to.

### Documentation

- Documented two software-GL/X11 sandbox capture limits and their workarounds (#28, #31): a Flutter
  blurred bar can render as a black strip under software GL, and Qt/menu popups open as separate
  override-redirect windows — capture the whole sandbox screen (`target="nested"`) or drive by
  keyboard. Both tracked under #1.

## [0.3.2] — 2026-06-16

### Fixed

- **Sandbox keyboard input focuses the exact target window** (#25). On the WM-less nested display,
  keyboard focus re-searched by title every keystroke (and without `--sync`), so it could land on a
  hidden helper window (Chrome spawns a 10×10 "clipboard" window) while clicks correctly used the
  resolved window — "clicks work, typing doesn't". Keyboard input now focuses the window's resolved
  `wid` (the same one click/scroll act on) with `--sync`. Verified driving a real Chrome `--app`
  window in a nested display (text + key presses land in the focused field).
- **Inline `screenshot` actions honour `path`** (#27). A `screenshot` action inside `run_actions`
  silently dropped its `path` (the field didn't exist), so the PNG was never written and agents had
  to make a separate standalone call that re-captured a now-changed page. The inline action now
  writes `path` the same way the standalone screenshot tool does (browser and desktop targets).

## [0.3.1] — 2026-06-16

### Fixed

- **`galaius doctor` / `galaius status` no longer print Linux-only advice on macOS/Windows.** They
  used to report `maim=MISSING (apt install maim)` and `/dev/uinput NOT writable — add a udev rule`
  on any OS, which reads as "broken" to a colleague whose browser automation is actually ready. Off
  Linux they now report desktop automation as not-available-here and point at the browser path.

## [0.3.0] — 2026-06-16

### Added

- **Browser automation is now first-class on macOS and Windows.** The MCP server boots on every OS
  and Playwright drives the browser there fully; the OS-agnostic suite runs on the ubuntu/macos/
  windows CI matrix to keep that guarantee. Native desktop control stays Linux/X11, but off Linux
  the desktop tools (`launch_app`, `target=<window>/screen/nested`, `list_desktop_windows`) now
  return **one actionable message** steering to the browser target instead of leaking a low-level
  `evdev`/`maim` error. Tracked for native backends: #24.
- **`emulate_device` action** (#21) — set a browser session to a device profile (a Playwright
  device name like `"iPhone 13"`, or explicit `width`+`height` with optional `device_scale_factor`/
  `is_mobile`/`has_touch`/`user_agent`; `reset=true` restores the default) to verify responsive and
  mobile layouts at true device metrics. Rebuilds the session context, preserving cookies + URL.

### Fixed

- **`evaluate_js` now returns its value** (#22, #23). A function-bodied script — `() => { …; return
  x }`, the shape every `getBoundingClientRect`/`getComputedStyle` read uses — was wrapped in a
  second IIFE that defined the arrow without calling it, so `page.evaluate` returned `undefined`.
  Function scripts now pass through untouched, and the return value is surfaced JSON-serialised as
  the step's primary output (not buried under a change description).
- **Nested-window capture survives a stale window id.** A multi-process app (Chrome) recreates its
  top-level window, so `maim -i <id>` could fail with a non-zero exit between enumeration and
  capture; it now re-resolves the title and retries, falling back to a full nested-screen grab
  rather than erroring.

## [0.2.5] — 2026-06-16

### Changed

- **The VS Code extension no longer silently runs a local checkout.** It used to auto-detect any
  workspace folder whose `pyproject.toml` is galaius's and run *that working tree* via `uv run` —
  so a colleague who merely opened a clone got an unbuilt dev version. Dev mode is now **opt-in
  only** (the `galaius.projectPath` setting or the `GALAIUS_PROJECT_PATH` env var); by default
  everyone gets the published build via `uvx`, **pinned to the extension's own release tag** so the
  server matches the extension version — never `main`/dev HEAD. New `.env.example` documents this
  and the other `GALAIUS_*` overrides (the home for anything machine-specific, kept out of the
  codebase).

### Fixed

- **CI is green across the matrix again** (it had been red on macOS/Windows since v0.2.0, which
  blocked every release tag and the Marketplace publish). The sandbox lifecycle tests spawned
  `sh`/`sleep` and opened `/dev/null` — POSIX-only — so they errored on Windows; they now spawn the
  Python interpreter and use `os.devnull`, so the cross-OS test job passes and the tag/release job
  can run.

### Added

- `npm run package` / `npm run publish` in the extension (build an `galaius-<version>.vsix` or push
  to the Marketplace), and a README section clarifying the two VS Code paths (`galaius install
  vscode` for just the tools, or the extension for the dashboard UI).

## [0.2.4] — 2026-06-15

### Fixed

- **`record()` on a sandbox window no longer returns all-black frames.** Video capture hardcoded
  ffmpeg `x11grab` on `:0` (the real display), so recording a `nested:` window grabbed the wrong
  display while `screenshot()` worked; it now records the window's own nested display. Verified live
  (non-black frames) ([#18](https://github.com/AlanBlanchet/galaius/issues/18)).
- **A screenshot no longer lists element refs from a screen that's no longer shown.** Cached
  interactive-element refs are now surfaced only when the live frame's content signature matches the
  frame they were detected on — after a navigation the stale refs are withheld, so a click can't
  land on a gone target ([#19](https://github.com/AlanBlanchet/galaius/issues/19)). A query
  screenshot also writes its file *after* the VLM call (in a `finally`), so the saved frame is
  exactly the one analysed, even on a VLM error ([#17](https://github.com/AlanBlanchet/galaius/issues/17)).
- **Scroll and drag now reach a Flutter/GTK window.** Scroll raises + focuses the window before
  emitting wheel events (an unfocused toolkit silently drops them), and drag uses a fine,
  float-interpolated, time-spread pointer path instead of a couple of pixel-quantized teleports — so
  the toolkit recognises a drag/fling. Applies to both the real-desktop and sandbox paths
  ([#12](https://github.com/AlanBlanchet/galaius/issues/12),
  [#13](https://github.com/AlanBlanchet/galaius/issues/13)).
- **Sandbox zombie reaping is more aggressive.** Exited apps are now reaped on every capture, not
  only on the next `launch_app`, so a long session can't accumulate `<defunct>` children between
  launches (with the v0.2.2 dead-display respawn, closes the rc=1 root cause)
  ([#11](https://github.com/AlanBlanchet/galaius/issues/11)).
- **The repaint heuristic handles a blur-backed bottom bar better.** The black-strip detector scans
  a band of candidate strip heights (a `ConvexAppBar` is taller than a plain nav bar), the repaint
  nudge resizes by a larger delta (enough to make Skia rebind a blurred layer, not just relayout),
  and up to two nudges are tried before a window is left alone — re-arming once it renders so a later
  navigation that goes black is nudged again ([#14](https://github.com/AlanBlanchet/galaius/issues/14),
  [#15](https://github.com/AlanBlanchet/galaius/issues/15),
  [#16](https://github.com/AlanBlanchet/galaius/issues/16),
  [#20](https://github.com/AlanBlanchet/galaius/issues/20)). A real compositor renders this class
  natively; a sway-headless backend is tracked as the durable fix
  ([#1](https://github.com/AlanBlanchet/galaius/issues/1)).

## [0.2.3] — 2026-06-13

### Changed

- **The sandbox forces software GL, so `launch_app` needs no env tricks.** A nested Xephyr/Xvfb
  display has no usable hardware GL, so a GPU app that tries hardware EGL hit
  `DRI2: failed to create any config` and rendered black — agents had to know to prefix
  `env LIBGL_ALWAYS_SOFTWARE=1`. The sandbox now sets that itself (overridable), so
  `launch_app("<binary>")` renders out of the box. Verified driving a Flutter app with a bare command.

## [0.2.2] — 2026-06-13

### Fixed

- **The sandbox recovers when its display dies mid-session.** A long session can exhaust or kill the
  nested X server (e.g. dozens of GPU apps left running across rebuilds); the cached backend was
  reused regardless, so *every* later `launch_app` — even `xterm` — returned `rc=1` with no way to
  reset. Now a dead/unresponsive display is detected and **respawned automatically** on the next
  `launch_app` (or `screenshot`/`run_actions` against `nested:`), exited apps are reaped so they
  don't pile up, and a `reset_sandbox` tool force-clears everything on demand. A genuine app crash
  now surfaces the app's **own stderr** in the message, so "the app failed" reads differently from
  "the display died" ([#10](https://github.com/AlanBlanchet/galaius/issues/10)).

## [0.2.1] — 2026-06-13

### Fixed

- **Nested sandbox: a Flutter/GL window no longer captures black.** Under software GL
  (`LIBGL_ALWAYS_SOFTWARE=1`) a Flutter/Electron window can present a stale, uninitialised buffer to
  X — the whole frame, or its blurred `BottomNavigationBar`, comes back solid black, hiding (and
  making untappable) the nav. `launch_app` now nudges each new window once (a 2px resize) to force a
  full repaint, which then persists; and capture self-heals — a frame that looks unrendered triggers
  one repaint + recapture. Verified live driving a Flutter app's GPU UI in the sandbox
  ([#7](https://github.com/AlanBlanchet/galaius/issues/7),
  [#8](https://github.com/AlanBlanchet/galaius/issues/8)). A genuinely pure-black/OLED UI (where
  the repaint changes nothing) is nudged at most once, then left alone, so its scroll isn't reset on
  every capture ([#9](https://github.com/AlanBlanchet/galaius/issues/9)).
- **Keyboard input now reaches a sandbox window.** The sandbox has no window manager, so nothing
  held the X input focus and typed text/keys went nowhere; `type`/`key` now focus the target first
  via `windowfocus` (XSetInputFocus), which works WM-less — unlike `windowactivate`, which needs
  `_NET_ACTIVE_WINDOW`, the very error that drove a consumer to drive windows by hand
  ([#6](https://github.com/AlanBlanchet/galaius/issues/6)).

## [0.2.0] — 2026-06-13

### Added

- **Publishing pipeline** — CI publishes the VS Code extension to the Marketplace and Open VSX on
  each new release tag (each self-skips until its token is configured); the CLI installs from
  GitHub via the one-liner or `uv` on macOS, Linux, and Windows.
- **`report_issue` tool** — agents (and users) can send a bug / limitation / feedback about
  galaius itself; it opens a GitHub issue (or saves locally as a fallback). The server tells
  connecting clients this exists.
- **`target="screen"` / `screen:<n>`** — capture and act on the whole virtual desktop or a single
  monitor (enumerated via `list_desktop_windows`), with correct multi-monitor input mapping.
- **Per-step interaction video** — `run_actions(record=True)` captures a frame per step so a video
  model can explain what happened, sampled to a cost bound.
- **`navigate` accepts a `timeout`** (ms) for slow dev servers that compile routes on first hit —
  e.g. `timeout=60000` for a cold Next.js route ([#4](https://github.com/AlanBlanchet/galaius/issues/4)).
- **Target a window by id** — `target="wid:<id>"` (decimal or `0x` hex, shown by
  `list_desktop_windows`) selects exactly when no title is unique ([#5](https://github.com/AlanBlanchet/galaius/issues/5)).
- **Headless / sandboxed app driving** — `launch_app("<cmd>")` runs an app in an isolated display
  the agent owns (Xephyr, or headless Xvfb), then drive it with `target="nested:<title>"` /
  `target="nested"`. Non-intrusive (never touches the user's windows, cursor, or focus) and
  occlusion-proof — for apps that fight the WM or won't screen-grab on the real desktop ([#1](https://github.com/AlanBlanchet/galaius/issues/1)).
- **The server steers agents to the sandbox and reports its version.** Connection instructions now
  tell agents to drive native apps with `launch_app` (never shell out to xdotool) when a window
  fights the WM or screen-grabs black, and carry `galaius vX.Y.Z` — so a stale server (one missing
  the newer tools) is obvious and the fix is "reconnect," not "reimplement with raw shell."

### Changed

- **Window targeting prefers an exact title** and refuses to silently guess: several partial
  matches with no exact one return the candidate list so the agent can disambiguate (`"notes"` vs
  `"notes - Visual Studio Code"`) ([#1](https://github.com/AlanBlanchet/galaius/issues/1)).
- **`list_desktop_windows` offers connector-name screen targets** (`screen:DP-1`) — stable across
  sessions, unlike indices that reorder on display-manager restart ([#1](https://github.com/AlanBlanchet/galaius/issues/1)).

- **Grounding strategy is derived from live model capabilities** (computer-use / GUI-grounding /
  video, read from the model catalog) instead of being hardcoded — native-coordinate models like
  Opus get coordinate grounding, others get a ref list.
- **Shared settings schema** drives both the CLI/TUI config and the VS Code settings UI from one
  source, fixing env-var drift between them.
- **Benchmarks** are categorized (Image / GUI grounding / Video) with a task description and
  best-model ranking sourced from public leaderboards, cached locally with a timestamp.

### Fixed

- **`get_interactive_elements` no longer piles stale annotations from earlier screens onto the
  current one.** The per-window ref cache keyed off the window *title* — constant in single-window
  apps (Flutter/Electron/games) — so it never reset and unioned every detection (8→28 boxes across
  one session, refs pointing at gone elements). It now keys off a screenshot content fingerprint, so
  navigating to a new screen discards the old refs.
- **Sandbox targeting picks the real window.** `target="nested:<title>"` now selects the largest
  visible window of that title — toolkits (Flutter/GTK) map a hidden same-titled helper window, and
  the phantom would win; `list_windows` also reports a just-mapped window so `launch_app`'s poll
  detects an app mid-startup. Verified driving a Flutter app's GPU UI in the sandbox.
- **A moved or backgrounded window is now interactable.** Capture/record raise + activate the
  target window first, so it yields its own pixels instead of whatever buries it — the gap that
  drove a consumer to run `xdotool windowactivate` by hand ([#1](https://github.com/AlanBlanchet/galaius/issues/1)).
- **The client-log scan reports its coverage** and takes multiple roots (`--projects-root`
  repeatable), so the dogfood loop can't silently miss a surface a consumer runs from.
- **VS Code usage panel now live-syncs.** It watches the usage log — which the MCP server writes
  from a separate process — and refreshes instead of freezing at open. It also reads the log under
  the configured `galaius.debug.dir` instead of a hardcoded `~/.galaius`, and that setting now
  maps to the correct `GALAIUS_DEBUG_DIR` (it was wired to the screenshot-dump dir and kept in a
  duplicate env map that defeated the shared settings schema; the extension now uses the schema).
- **`record(target="screen:N")` crashed** asking xdotool for the geometry of a synthetic screen
  window id; it now grabs the monitor's known region directly, like `screenshot`
  ([#3](https://github.com/AlanBlanchet/galaius/issues/3)).
- **VS Code zero-config launch** — the extension now runs galaius from GitHub via `uvx` instead of
  failing to resolve it (the bare name on PyPI was an unrelated package).
- **GPU-surface capture** (Android emulator, games, hardware-accelerated video) now reports a clear
  diagnostic instead of returning a black image.

## [0.1.0] — 2026-06-03

- Initial release: MCP server for browser **and** desktop automation with optional VLM analysis, a
  unified `galaius` CLI + config TUI, and a VS Code extension — usable from any MCP client.

[Unreleased]: https://github.com/AlanBlanchet/galaius/compare/v0.2.5...HEAD
[0.2.5]: https://github.com/AlanBlanchet/galaius/compare/v0.2.4...v0.2.5
[0.2.4]: https://github.com/AlanBlanchet/galaius/compare/v0.2.3...v0.2.4
[0.2.3]: https://github.com/AlanBlanchet/galaius/compare/v0.2.2...v0.2.3
[0.2.2]: https://github.com/AlanBlanchet/galaius/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/AlanBlanchet/galaius/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/AlanBlanchet/galaius/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/AlanBlanchet/galaius/releases/tag/v0.1.0
