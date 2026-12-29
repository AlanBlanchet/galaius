"""The hook every coding agent on this computer runs before a shell command: one that deletes a whole project folder, the
home folder or a folder holding projects is refused, and the agent told to ask the person first, then to use the trash, which gives it back.
Emptying the trash is refused too: only the person does it.

A guard against a mistake, read from the command's own text, never run. What is inside a project, build outputs, linked
Git worktrees, temporary folders and anything under a hidden folder (galaius's scratch, caches) pass. A command that
starts a script file is not read further; a path only the shell can compute names none here; what it cannot read passes.

Run as `python -I -S folder_guard.py MACHINE_JSON PROJECTS_DIR` (`guard_argv`), the event on stdin (Claude Code, Codex and Vibe name the same
fields: `tool_input.command`, `cwd`), standard library only like `galaius.hooks.session_stop`. The person's own terminal never runs it."""

import ast
import fnmatch
import glob
import json
import os
import re
import shlex
import shutil
import sys
import tempfile
import warnings
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import NamedTuple

#: A command with none of these, a whole word or any part of one, deletes nothing this hook reads: answered without parsing it.
WHOLE, PARTS = "rm|find|mv", "trash|rmtree|rmSync|rm_rf|remove_tree|rmdirSync|removedirs"
MENTIONS = re.compile(rf"\b(?:{WHOLE})\b|{PARTS}", re.I)
#: The same for `grep -iE`, read in the event's own JSON (`guard_argv`): there a line break or an `&` before a word may be written `\n`, `\u0026`.
#: It may start Python for nothing (another field holds one of the words), never pass over a command `MENTIONS` finds.
GREPPED = rf"(^|[^a-z0-9_]|\\[bfnrt]|\\u[0-9a-f]{{4}})({WHOLE})([^a-z0-9_]|$)|{PARTS}"
REFUSAL = ("Refused, nothing was deleted: this command deletes {} of the person you work for ({}). Ask them first, in plain words: which folder, why, and what "
           "would be lost. {} No other way (a script, a move elsewhere), and never hand them the deletion to do. What is inside a project, build outputs and your own "
           "work folders need no question: name those paths.")
#: How the deletion is done once the person agreed: by this computer's own trash, which gives it back.
AGREED = "Once they say yes: `{}`, and tell them it can be brought back from the trash; if it answers that it cannot (some disks have none), nothing is deleted: tell them so."
TRASHLESS = "Once they say yes, tell them this computer has no trash command (gio, trash-put), so you cannot delete it in a way that can be undone."
#: Emptying the trash, or taking anything out of it for good.
EMPTYING = "Refused, nothing was deleted: this deletes for good what is in the trash of the person you work for ({}), where they can still bring it back. Only they empty it: leave it as it is."
IN_TRASH = "the trash"
#: Where every program leaves what may go at any time.
TEMPORARY = ("/tmp", "/var/tmp", "/dev/shm", tempfile.gettempdir())  # noqa: S108 -- read, never written
#: Folders of one parent a glob or a look at its projects reads at most.
ENTRIES = 2000

SHELLS = {"sh", "bash", "dash", "zsh", "ksh"}
#: Words standing before the command that runs, each with its options that take the next word.
PREFIXES = {"sudo": {"-u", "-g", "-h", "-p", "-C", "-T", "-U"}, "doas": {"-u", "-C"}, "env": {"-u", "-C", "-S"}, "nice": {"-n"}, "ionice": {"-c", "-n", "-p"}, "stdbuf": {"-i", "-o", "-e"},
            "timeout": {"-s", "-k", "--signal", "--kill-after"}, "nohup": set(), "setsid": set(), "exec": {"-a"}, "time": {"-f", "-o"}, "command": set(), "builtin": set(), "busybox": set()}
KEYWORDS = {"do", "then", "else", "elif", "if", "while", "until", "!", "{"}
#: What moves a folder to the trash (free: it can be brought back), in the order it is offered; `gio` takes `trash` first.
TRASH = ("gio", "trash-put", "trash", "gvfs-trash")
#: What empties the trash, whole or in part.
EMPTIES = {"trash-empty", "trash-rm"}
#: `find`'s tests that keep most of a folder: a deletion behind one of them clears files out of a project, not the project.
NARROWS = re.compile(r"-(?:i?name|i?path|i?wholename|i?regex|i?lname|[acm](?:time|min)|[acm]?newer.*|size|empty|perm|user|group|links|samefile|inum)$")
#: What removes a tree in one line of another language, its path read when it is written out.
INLINE = re.compile(r"(?:rmSync|rmdirSync|\brm|rm_rf|rm_r|remove_tree|rmtree|removeSync|remove_dir_all)\s*\(?\s*(['\"])([^'\"$`]+)\1")


class Piece(NamedTuple):
    """Part of a word: `bare` text is globbed and split at its braces, `bare` and `double` have their variables read, `code` is what `$(…)` runs."""

    text: str
    how: str


Word = tuple[Piece, ...]


class Line(NamedTuple):
    """One command: its words, the operator that ended the one before it, what its here-documents say."""

    words: list[Word]
    after: str
    bodies: list[str]


def _closing(text: str, at: int) -> int:
    """The end of the `$(…)` whose content starts at `at`."""
    depth, quote = 1, ""
    while at < len(text):
        char = text[at]
        if char == "\\" and quote != "'":
            at += 1
        elif quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char in "()":
            depth += 1 if char == "(" else -1
            if not depth:
                return at
        at += 1
    return len(text)


def lines(text: str) -> list[Line]:
    """`text` as a POSIX shell cuts it: quotes, escapes, comments, operators and here-documents."""
    found: list[Line] = []
    words: list[Word] = []
    word: list[Piece] = []
    bodies: list[str] = []
    waiting: list[tuple[str, bool, list[str]]] = []
    after, at, started, heredoc = "", 0, False, ""

    def put(said: str, how: str) -> None:
        nonlocal started
        started = True
        if word and word[-1].how == how and how != "code":
            word[-1] = Piece(word[-1].text + said, how)
        else:
            word.append(Piece(said, how))

    def close() -> None:
        nonlocal started, heredoc
        if started and heredoc:
            waiting.append(("".join(piece.text for piece in word), heredoc == "<<-", bodies))
            heredoc = ""
        elif started:
            words.append(tuple(word))
        word.clear()
        started = False

    def end(operator: str) -> None:
        nonlocal after, words, bodies
        close()
        if words or operator in ("(", ")"):
            found.append(Line(words, after, bodies))
            words, bodies = [], []
        after = operator

    while at < len(text):
        char = text[at]
        if char == "\\":
            if text[at + 1:at + 2] != "\n":
                put(text[at + 1:at + 2], "single")
            at += 2
        elif char == "'":
            stop = text.find("'", at + 1)
            stop = len(text) if stop < 0 else stop
            put(text[at + 1:stop], "single")
            at = stop + 1
        elif char == '"':
            at += 1
            put("", "double")
            while at < len(text) and text[at] != '"':
                if text[at] == "\\" and text[at + 1:at + 2] in ('"', "\\", "$", "`", "\n"):
                    put("" if text[at + 1] == "\n" else text[at + 1], "single")
                    at += 2
                elif text.startswith("$(", at) and not text.startswith("$((", at):
                    stop = _closing(text, at + 2)
                    put(text[at + 2:stop], "code")
                    at = stop + 1
                elif text[at] == "`":
                    stop = text.find("`", at + 1)
                    stop = len(text) if stop < 0 else stop
                    put(text[at + 1:stop], "code")
                    at = stop + 1
                else:
                    put(text[at], "double")
                    at += 1
            at += 1
        elif text.startswith("$(", at) and not text.startswith("$((", at):
            stop = _closing(text, at + 2)
            put(text[at + 2:stop], "code")
            at = stop + 1
        elif char == "`":
            stop = text.find("`", at + 1)
            stop = len(text) if stop < 0 else stop
            put(text[at + 1:stop], "code")
            at = stop + 1
        elif text.startswith("${", at) and (stop := text.find("}", at)) > 0:
            put(text[at:stop + 1], "bare")
            at = stop + 1
        elif char == "#" and not started:
            stop = text.find("\n", at)
            at = len(text) if stop < 0 else stop
        elif text.startswith("<<<", at):
            close()
            at += 3
        elif text.startswith("<<", at):
            close()
            heredoc = "<<-" if text.startswith("<<-", at) else "<<"
            at += len(heredoc)
        elif char in "<>" or char == "&" and text[at + 1:at + 2] == ">":   # a redirection: its target is no operand
            if started and word[-1].text.isdigit() and len(word) == 1:
                word.clear()
                started = False
            close()
            at += len(re.match(r"&?[<>]{1,2}[|&]?", text[at:])[0])
            aimed = re.compile(r"[ \t]*(?:'[^']*'|\"[^\"]*\"|\\.|[^\s;&|()'\"\\])*").match(text, at)
            at = aimed.end()
        elif char == "\n":
            end(";")
            at += 1
            while waiting:
                mark, tabs, into = waiting.pop(0)
                body: list[str] = []
                while at < len(text):
                    stop = text.find("\n", at)
                    stop = len(text) if stop < 0 else stop
                    said, at = text[at:stop], stop + 1
                    if (said.lstrip("\t") if tabs else said) == mark:
                        break
                    body.append(said)
                into.append("\n".join(body))
        elif char in ";&|()":
            operator = re.match(r"&&|\|\||\|&|;;&?|;&|[;&|()]", text[at:])[0]
            end(operator)
            at += len(operator)
        elif char in " \t\r":
            close()
            at += 1
        else:
            put(char, "bare")
            at += 1
    end("")
    return found


class Projects:
    """Which folders are whole projects, or hold some, on this computer."""

    def __init__(self, machine: Path | None = None, projects: Path | None = None) -> None:
        self.home = Path(os.path.realpath(os.path.expanduser("~")))
        self.projects = None if projects is None else Path(os.path.realpath(projects))
        self.temporary = {Path(os.path.realpath(folder)) for folder in TEMPORARY}
        kept = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
        #: The person's trash in their home; a disk beside it keeps its own (`_trashed`).
        self.trash = tuple(Path(os.path.realpath(folder)) for folder in (os.path.join(kept, "Trash"), os.path.expanduser("~/.Trash")))
        named: list[Path] = []
        self.working: Path | None = None
        try:
            held = json.loads(machine.read_text(encoding="utf-8")) if machine is not None else {}
            self.working = Path(os.path.realpath(held["working_directory"]))
            named = [Path(os.path.realpath(self.working / name)) for name in held.get("agent_roots") or ()]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass   # a computer not linked to a workspace, or a run whose fence hides it: its folders are read from the disk alone
        if self.working in (self.home, *self.home.parents):
            self.working = None   # everything he has: its folders are his documents, not projects
        self.named = [folder for folder in named if folder != self.home]

    @staticmethod
    def _children(folder: Path) -> list[Path]:
        try:
            with os.scandir(folder) as entries:
                return [Path(entry.path) for _, entry in zip(range(ENTRIES), entries) if not entry.name.startswith(".") and entry.is_dir(follow_symlinks=False)]
        except OSError:
            return []

    @staticmethod
    def _repository(folder: Path) -> bool:
        """`folder` keeps a repository's history: a linked worktree's `.git` is a file, its history elsewhere."""
        return (folder / ".git").is_dir()

    def _linked(self, folder: Path) -> bool:
        """`folder` is a linked Git worktree, an agent's place to work: its history is its repository's."""
        return (folder / ".git").is_file()

    def _own(self, folder: Path) -> bool:
        """An agent's own place: temporary, or under a hidden folder that is not the one holding the projects."""
        if any(place == folder or place in folder.parents for place in self.temporary):
            return True
        base = next((base for base in (self.projects, self.home) if base is not None and base in folder.parents), None)
        return any(part.startswith(".") for part in (folder.relative_to(base) if base else folder).parts)

    def _inside(self, folder: Path) -> bool:
        """`folder` lies in a project: one of the projects folder, or a repository."""
        for parent in folder.parents:
            if parent == self.home or parent in self.home.parents:
                return False
            if parent.parent == self.projects or (parent / ".git").exists():
                return True
        return False

    def known(self) -> Iterator[Path]:
        """Every project folder this computer names, or keeps where its projects are."""
        yield from self.named
        for holder in (self.projects, self.working):
            if holder is not None:
                yield from (child for child in self._children(holder) if self.said(child) is not None)

    def trashed(self, path: Path) -> bool:
        """`path` (a file or a folder) is the trash, in it, or, below the home, a folder holding it: `~/.local/share/Trash`, `/media/disk/.Trash-1000`."""
        return any(path == trash or trash in path.parents or path in trash.parents and self.home in path.parents and trash.is_dir() for trash in self.trash) \
            or any(re.fullmatch(r"\.Trash(-\d+)?", part) for part in path.parts)

    def said(self, folder: Path) -> str | None:
        """What deleting `folder` (as it resolves) would take from the person, None when it is free to delete."""
        if self.trashed(folder):
            return IN_TRASH
        if folder == self.home or folder in self.home.parents:
            return "the home folder"
        if folder in self.named or folder.parent == self.projects:
            return "a whole project folder"
        if any(folder == each or folder in each.parents for each in (*self.named, self.projects, self.working) if each is not None):
            return "a folder holding projects"
        if self._own(folder) or self._linked(folder):
            return None
        if folder.parent == self.working:
            return "a whole project folder"
        if self._inside(folder):
            return None
        if self._repository(folder):
            return "a whole project folder"
        return "a folder holding projects" if sum(map(self._repository, self._children(folder))) > 1 else None

    def under(self, folder: Path, names: list[str]) -> Path | None:
        """A project at or below `folder` whose name matches one of `names` (any, when there is none)."""
        return next((each for each in self.known() if (each == folder or folder in each.parents)
                     and (not names or any(fnmatch.fnmatch(each.name.lower(), name.lower()) for name in names))), None)


class Reader:
    """A command read in order, as the shell would: where it stands, what its variables hold, what it deletes."""

    def __init__(self, projects: Projects, here: Path | None, names: dict[str, list[str] | None] | None = None, depth: int = 0) -> None:
        self.projects, self.here, self.before, self.depth = projects, here, here, depth
        #: What the command itself gave each name: its values (a loop gives several), None when only the shell can tell.
        self.names: dict[str, list[str] | None] = dict(names or {})
        #: Whether a name nothing here set is known to be empty: not once a file was sourced or a line evaluated.
        self.sure = True

    # -- words ---------------------------------------------------------------------------------------------------------

    def _values(self, name: str) -> list[str] | None:
        if name in self.names:
            return self.names[name]
        if name == "PWD":
            return None if self.here is None else [str(self.here)]
        if name == "OLDPWD":
            return None if self.before is None else [str(self.before)]
        if name in os.environ:
            return [os.environ[name]]
        return [""] if self.sure and not name.isdigit() else None

    def _read(self, text: str) -> list[str] | None:
        """`text` with its variables read, once per value one holds; None when one cannot be."""
        out, last = [""], 0
        for found in re.finditer(r"\$(?:(\w+)|\{(\w+)\}|\{[^}]*\}|[@*#?$!-])", text):
            values = self._values(found[1] or found[2]) if found[1] or found[2] else None
            if values is None:
                return None
            out = [left + text[last:found.start()] + value for left in out for value in values][:ENTRIES]
            last = found.end()
        return [left + text[last:] for left in out]

    def expanded(self, word: Word) -> list[tuple[str, str]]:
        """What `word` becomes, each with the pattern a glob reads (what was quoted escaped in it); [] when only the shell can tell."""
        out: list[tuple[str, str]] = [("", "")]
        for index, piece in enumerate(word):
            if piece.how == "code":
                if piece.text.strip() not in ("pwd", "pwd -P") or self.here is None:
                    return []
                values: list[str] | None = [str(self.here)]
            else:
                values = [piece.text] if piece.how == "single" else self._read(piece.text)
            if values is None:
                return []
            if piece.how != "bare":
                out = [(plain + value, pattern + glob.escape(value)) for plain, pattern in out for value in values]
                continue
            texts = [each for value in values for each in self._braces(value)]
            if index == 0:
                texts = [os.path.expanduser(each) if each.startswith("~") else each for each in texts]
            out = [(plain + each, pattern + each) for plain, pattern in out for each in texts]
        return out[:ENTRIES]

    @classmethod
    def _braces(cls, text: str) -> list[str]:
        found = re.search(r"(?<!\$)\{([^{}]*,[^{}]*)\}", text)
        return [text] if found is None else [each for part in found[1].split(",") for each in cls._braces(text[:found.start()] + part + text[found.end():])][:ENTRIES]

    def text(self, word: Word) -> str:
        """`word` as one text, "" when only the shell can tell."""
        return next((plain for plain, _ in self.expanded(word)), "")

    # -- folders -------------------------------------------------------------------------------------------------------

    def _at(self, said: str) -> Path | None:
        """The folder `said` names: a link followed only where `rm` follows it (above the last name, or past a final `/`)."""
        if not said or not os.path.isabs(said) and self.here is None:
            return None
        path = said if os.path.isabs(said) else os.path.join(str(self.here), said)
        bare = path.rstrip("/")
        if not said.endswith("/") and os.path.basename(bare) not in ("", ".", "..") and os.path.islink(bare):
            return None
        return Path(os.path.realpath(path))

    def folders(self, words: Iterable[Word]) -> Iterator[Path]:
        """Every folder `words` name as what a recursive deletion takes, `folder/*` being the folder, and every file they name in the trash."""
        for word in words:
            for plain, pattern in self.expanded(word):
                whole = re.fullmatch(r"(.*?)/*\*", pattern, re.S)
                if whole and not glob.has_magic(whole[1]) and (pattern == "*" or pattern[len(whole[1]):].startswith("/")):
                    names = [f"{plain[:len(plain) - 1].rstrip('/') or ('/' if plain.startswith('/') else '.')}/"]
                elif glob.has_magic(pattern) and (self.here is not None or os.path.isabs(pattern)):
                    rooted = pattern if os.path.isabs(pattern) else os.path.join(glob.escape(str(self.here)), pattern)
                    names = [each for _, each in zip(range(ENTRIES), glob.iglob(rooted))]
                else:
                    names = [plain]
                for name in names:
                    if (folder := self._at(name)) is not None and (folder.is_dir() or folder.exists() and self.projects.trashed(folder)):
                        yield folder

    # -- commands ------------------------------------------------------------------------------------------------------

    def refused(self, text: str) -> tuple[str, Path] | None:
        """What `text` would delete that is a project's or his, and which folder."""
        if self.depth > 4 or not MENTIONS.search(text):
            return None
        opened: list[tuple[Path | None, Path | None]] = []
        before: list[Word] = []
        for line in lines(text):
            if line.after == "(":
                opened.append((self.here, self.before))
            elif line.after == ")" and opened:
                self.here, self.before = opened.pop()
            for word in line.words:
                for piece in word:
                    if piece.how == "code" and (found := Reader(self.projects, self.here, self.names, self.depth + 1).refused(piece.text)):
                        return found
            command = self._command(line.words)
            if found := self._judged(command, line, before if line.after in ("|", "|&") else []):
                return found
            before = command
        return None

    def _command(self, words: list[Word]) -> list[Word]:
        """The command `words` run, past keywords, assignments (kept) and the programs that only start another."""
        words = list(words)
        while words:
            first = self.text(words[0])
            if first in KEYWORDS or not first and self.expanded(words[0]):
                words = words[1:]
            elif first == "for" and len(words) > 2:
                values = [self.expanded(word) for word in words[3:]]
                self.names[self.text(words[1])] = None if not all(values) else [
                    each for word in values for plain, pattern in word
                    for each in ((found for _, found in zip(range(ENTRIES), glob.iglob(pattern if os.path.isabs(pattern) else os.path.join(glob.escape(str(self.here or "")), pattern))))
                                 if glob.has_magic(pattern) else (plain,))]
                return []
            elif (given := re.match(r"([A-Za-z_]\w*)=", words[0][0].text if words[0] else "")) and words[0][0].how == "bare":
                value = (Piece(words[0][0].text[given.end():], "bare"), *words[0][1:])
                self.names[given[1]] = [plain for plain, _ in self.expanded(value)] or None
                words = words[1:]
            elif first in ("export", "declare", "local", "readonly", "typeset"):
                words = words[1:]
            elif (program := os.path.basename(first)) in PREFIXES:
                words = words[1:]
                while words and (option := self.text(words[0])).startswith("-") and option != "-":
                    words = words[2 if option in PREFIXES[program] else 1:]
                if program == "timeout":
                    words = words[1:]
            else:
                return words
        return []

    def _judged(self, command: list[Word], line: Line, before: list[Word]) -> tuple[str, Path] | None:
        if not command:
            return None
        program, words = os.path.basename(self.text(command[0])), command[1:]
        said = [self.text(word) for word in words]
        if program in ("cd", "pushd", "popd"):
            self._enter(program, [word for word, text in zip(words, said) if text not in ("-P", "-L", "--")])
        elif program in ("source", ".", "eval"):
            self.sure = False
            if program == "eval":
                return Reader(self.projects, self.here, self.names, self.depth + 1).refused(" ".join(said))
        elif program in ("read", "mapfile", "readarray"):
            self.names.update(dict.fromkeys(filter(str.isidentifier, said)))
        elif program in (*SHELLS, "su"):
            code = next((said[index + 1] for index, option in enumerate(said[:-1]) if re.fullmatch(r"-[a-z]*c|--command", option)), None)
            texts = [code] if code is not None else line.bodies if all(option.startswith("-") for option in said) else []
            return next(filter(None, (Reader(self.projects, self.here, self.names, self.depth + 1).refused(text) for text in texts)), None)
        elif program == "rm":
            return self._removed(words, said)
        elif program == "find":
            return self._found(words, said)
        elif program == "xargs":
            return self._piped(words, before)
        elif program in EMPTIES or program in TRASH and (program != "gio" or "trash" in said) and any(re.fullmatch(r"--empty|-e", text) for text in said) \
                or program == "gio" and said[:1] == ["remove"] and any(text.startswith("trash:") for text in said):
            return IN_TRASH, self.projects.trash[0]
        elif program == "mv":
            return self._moved(words, said)
        elif re.fullmatch(r"python[\d.]*|node|perl|ruby|bun|deno", program):
            code = next((said[index + 1] for index, option in enumerate(said[:-1]) if re.fullmatch(r"-[A-Za-z]*[ce]|-p|--eval|eval", option)), None)
            return self._inline(program, code if code is not None else "\n".join(line.bodies) if all(option.startswith("-") for option in said) else "")
        return None

    def _enter(self, program: str, words: list[Word]) -> None:
        if program == "popd" or words and self.text(words[0]) == "-":
            self.here, self.before = self.before, self.here
            return
        name = self.text(words[0]) if words else str(self.projects.home)
        path = None if not name or not os.path.isabs(name) and self.here is None else Path(os.path.normpath(os.path.join(str(self.here or ""), name)))
        self.here, self.before = path, self.here

    def _first(self, words: Iterable[Word]) -> tuple[str, Path] | None:
        for folder in self.folders(words):
            if (said := self.projects.said(folder)) is not None:
                return said, folder
        return None

    @staticmethod
    def _operands(words: list[Word], said: list[str]) -> tuple[list[Word], list[str]]:
        """(what a command acts on, its options): everything after `--` is acted on."""
        end = said.index("--") if "--" in said else len(said)
        return ([word for word, text in zip(words[:end], said[:end]) if not text.startswith("-") or text == "-"] + words[end + 1:],
                [text for text in said[:end] if text.startswith("-")])

    @staticmethod
    def _recursive(options: Iterable[str]) -> bool:
        return any(option.startswith("--r") or re.fullmatch(r"-[a-zA-Z]*[rR][a-zA-Z]*", option) for option in options)

    def _removed(self, words: list[Word], said: list[str]) -> tuple[str, Path] | None:
        operands, options = self._operands(words, said)
        found = self._first(operands)   # a file alone is nobody's project, but it may be in the trash
        return found if self._recursive(options) or found is not None and found[0] == IN_TRASH else None

    def _moved(self, words: list[Word], said: list[str]) -> tuple[str, Path] | None:
        """A move by hand into the trash, which does not know where it came from, or into a temporary folder: gone at the next clean-up."""
        operands, _options = self._operands(words, said)
        into = next((words[index + 1] for index, text in enumerate(said[:-1]) if text in ("-t", "--target-directory")), None)
        target, moved = (into, [word for word in operands if word is not into]) if into is not None else (operands[-1], operands[:-1]) if len(operands) > 1 else (None, [])
        place = None if target is None else self._at(self.text(target))
        if place is None or not (self.projects.trashed(place) or "trash" in str(place).lower() or any(folder == place or folder in place.parents for folder in self.projects.temporary)):
            return None
        return self._first(moved)

    def _found(self, words: list[Word], said: list[str], removes: bool = False) -> tuple[str, Path] | None:
        """`find`'s own deletion; `removes`: what it prints is handed to `rm -r`."""
        start = next((index for index, text in enumerate(said) if text.startswith("-") and text not in ("-H", "-L", "-P") or text in ("(", "!")), len(said))
        tests = said[start:]
        acts = next((index for index, text in enumerate(tests) if text in ("-exec", "-execdir", "-ok", "-okdir")), None)
        ran = tests[acts + 1:] if acts is not None else []
        trees = removes or bool(ran) and os.path.basename(ran[0]) == "rm" and self._recursive(ran)
        if not trees and "-delete" not in tests and not (ran and os.path.basename(ran[0]) == "rm"):
            return None
        tests = tests if acts is None else tests[:acts]
        names = [tests[index + 1] for index, text in enumerate(tests[:-1]) if text in ("-name", "-iname")]
        for folder in self.folders([word for word, text in zip(words[:start], said) if text not in ("-H", "-L", "-P")] or [(Piece(".", "bare"),)]):
            if (whole := self.projects.said(folder)) is not None and (whole == IN_TRASH or not any(map(NARROWS.match, tests))):
                return whole, folder
            if trees and (each := self.projects.under(folder, names)) is not None:
                return "a whole project folder", each
        return None

    def _piped(self, words: list[Word], before: list[Word]) -> tuple[str, Path] | None:
        """`… | xargs rm -r`: what the command before it prints, when it is written there."""
        while words and (option := self.text(words[0])).startswith("-"):
            words = words[2 if option in ("-I", "-n", "-P", "-L", "-d", "-s", "-a", "-E") else 1:]
        said = [self.text(word) for word in words]
        if not before or not said or os.path.basename(said[0]) != "rm" or not self._recursive(said[1:]):
            return None
        printer, printed = os.path.basename(self.text(before[0])), before[1:]
        if printer == "find":
            return self._found(printed, [self.text(word) for word in printed], removes=True)
        if printer in ("echo", "printf", "ls"):
            return self._first([tuple(Piece(part, "single") for part in [text]) for word in printed for plain, _ in self.expanded(word) for text in plain.replace("\\n", " ").split() if not text.startswith("-")])
        return None

    def _inline(self, program: str, code: str) -> tuple[str, Path] | None:
        named = _python(code) if program.startswith("python") else [found[2] for found in INLINE.finditer(code)]
        return self._first([(Piece(name, "single"),) for name in named])


def _python(code: str) -> list[str]:
    """The folders `code` hands to `rmtree`, those written out in it."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(code)
    except (SyntaxError, ValueError):
        return []
    held: dict[str, ast.expr] = {node.targets[0].id: node.value for node in ast.walk(tree)
                                 if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)}

    def text(node: ast.expr | None, depth: int = 0) -> str | None:
        if depth > 20 or node is None:
            return None
        if isinstance(node, ast.Constant):
            return node.value if isinstance(node.value, str) else None
        if isinstance(node, ast.Name):
            return text(held.get(node.id), depth + 1)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div | ast.Add):
            left, right = text(node.left, depth + 1), text(node.right, depth + 1)
            return None if left is None or right is None else os.path.join(left, right) if isinstance(node.op, ast.Div) else left + right
        if isinstance(node, ast.Call):
            called = ast.unparse(node.func)
            parts = [text(each, depth + 1) for each in node.args]
            if called.endswith("Path.home"):
                return os.path.expanduser("~")
            if called.endswith(".expanduser") and not parts:
                parts = [text(node.func.value, depth + 1)] if isinstance(node.func, ast.Attribute) else []
            if parts and None not in parts and called.rsplit(".", 1)[-1] in ("Path", "join", "str", "expanduser", "abspath", "realpath", "fspath"):
                return os.path.expanduser(os.path.join(*(part for part in parts if part is not None))) if called.endswith("expanduser") else os.path.join(*(part for part in parts if part is not None))
        return None

    calls = (node for node in ast.walk(tree) if isinstance(node, ast.Call) and ast.unparse(node.func).rsplit(".", 1)[-1] == "rmtree")
    return [name for call in calls if (name := text(call.args[0] if call.args else next((given.value for given in call.keywords if given.arg == "path"), None)))]


def refusal(command: str, here: str | None, projects: Projects) -> str | None:
    """Why `command`, started in `here`, is refused, as its agent reads it; None when it may run."""
    found = Reader(projects, Path(here) if here else None).refused(command)
    if found is None:
        return None
    what, folder = found
    if what == IN_TRASH:
        return EMPTYING.format(folder)
    program = next(filter(shutil.which, TRASH), None)
    return REFUSAL.format(what, folder, TRASHLESS if program is None else AGREED.format(shlex.join([program, *(["trash"] if program == "gio" else []), str(folder)])))


def checked(command: str, here: str | None, machine: str, projects: str) -> str | None:
    """`refusal` on this computer's folders; a command it cannot read is never a reason to stop an agent's work."""
    try:
        return refusal(command, here, Projects(Path(machine), Path(projects))) if MENTIONS.search(command) else None
    except Exception:  # noqa: BLE001 -- as said above
        return None


#: The tools of each program that run a command, as its hook names them: Claude Code's, Codex's, Vibe's.
CLAUDE_TOOLS = "Bash|Monitor|PowerShell"
CODEX_TOOLS = "^Bash$"
VIBE_TOOLS = "re:bash|process_start"
#: Seconds a program waits for this hook before it goes on without it.
SECONDS = 10


def main() -> None:
    try:
        event = json.load(sys.stdin)
        given = event.get("tool_input") or {}
        command = given.get("command") or given.get("cmd") or ""
        command = shlex.join(map(str, command)) if isinstance(command, list) else str(command)
        here = given.get("workdir") or event.get("cwd") or os.getcwd()
    except (ValueError, AttributeError, OSError):   # not an event this hook knows
        return
    if (said := checked(command, here, *sys.argv[1:3])) is None:
        return
    print(json.dumps({"decision": "deny", "reason": said} if event.get("hook_event_name") == "pre_tool" else   # Vibe's form, then Claude Code's and Codex's
                     {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": said}}))


if __name__ == "__main__":
    main()
