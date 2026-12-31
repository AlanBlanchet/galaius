#!/usr/bin/env bash
# The tests a push to public main touches, run here on this computer before GitHub runs them on three systems:
# each test file the commits change, and each one naming a module they change (`galaius.a.b`, or `from galaius.a
# import b`). A red push to main holds every galaius slice until a fix lands (two reached CI red on 2026-11-17, one
# failing on Linux and macOS alike), and costs the owner a failure mail. Free and local; a Windows-only behaviour
# still needs a Windows run.
#   affected-tests.sh RANGE...   (git log range arguments; exit 1 when one of those tests fails)
# Run as GitHub runs them: on a systemd computer each batch is a transient user service (`systemd-run --user`), so no
# agent run's scope, variables or login reach a test's own child processes (an agent's scope above a test's
# subprocess made galaius read that run's identity: a false red on a green tree), with its own memory ceiling
# (PREPUSH_TEST_MEMORY, 4G) inside the agents' slice; elsewhere the pushing agent's variables are stripped. The locale is
# GitHub's too (C.UTF-8, English): a pusher's own language (LANG=fr_FR.UTF-8) made tests asserting English sentences fail.
# The test files go in parts of PREPUSH_TEST_BATCH (4), PREPUSH_TEST_JOBS (4) parts side by side: a part mostly sleeps (0.3 of a
# core), and 13 parts one after the other took an hour (2026-12-20). A part red beside the others is run once more alone before
# it counts; each part's pass is kept at once, so a push cut short goes on from the parts that passed.
# The JOBS places are the computer's, not the push's: two pushes at once ran eight parts, 2.4 GB of what every agent here shares, and the agents
# waited over an hour for that memory. A part of either takes the next free place (flock; freed as its shell ends).
set -uo pipefail
BATCH="${PREPUSH_TEST_BATCH:-4}" JOBS="${PREPUSH_TEST_JOBS:-4}" MEMORY="${PREPUSH_TEST_MEMORY:-4G}"
for count in "$BATCH" "$JOBS"; do
  case "$count" in ''|*[!0-9]*|0*) echo "pre-push: PREPUSH_TEST_BATCH=$BATCH and PREPUSH_TEST_JOBS=$JOBS must be whole numbers above 0" >&2; exit 1;; esac
done
# shellcheck disable=SC2068
changed="$(git log --name-only --diff-filter=d --format= $@ -- '*.py' | sort -u)"
[ -n "$(git log --name-only --format= $@ | sort -u)" ] || exit 0
# Before any test: a name Windows' own `os`, `signal` or `socket` lacks, which no test here can meet (2026-12-31: main red twice).
windows="$({ printf '%s\n' "$changed" | grep -E '^galaius/.*\.py$' || true; } | xargs -r python3 "$(dirname "$0")/windows_names.py")" || { printf 'pre-push: %s\n' "$windows" >&2; exit 1; }
# The repository's own rules (folder size, file and module names, source text, topology) are checked by GitHub on every push whatever it changes: a push that
# adds a file past a folder's limit changes no module a test names, and went red there (2026-11-23: galaius/agents held 21 files). They run here every
# time, but test_workplace_motion (a browser, ~100 s), which stays an affected test.
repo_rules="$(ls tests/repo/test_*.py 2>/dev/null | grep -v '/test_workplace_motion\.py$' || true)"
picked="$(printf '%s\n' "$changed" | grep -E '^tests/.*test_[^/]*\.py$' || true)"
picked+=$'\n'"$repo_rules"
# What an agent is told of each tool is kept in two generated lists, read by a test that names no tool's module: a tool's words changed without
# them went red on GitHub (2026-12-29).
if printf '%s\n' "$changed" | grep '^galaius/server/tools/' >/dev/null; then picked+=$'\n'"tests/server/test_tool_catalog.py"; fi
# A module whose comments alone changed runs what it ran before: it names no test (2026-12-30: one comment of the settings brought 40 test files).
same_code() {  # path, range: the file reads the same to Python on both sides of the range
  [ "$#" = 2 ] && case "$2" in *...*) false ;; *..*) true ;; *) false ;; esac || return 1
  python3 - "$1" "${2%%..*}" "${2##*..}" 2>/dev/null <<'PYTHON'
import ast, subprocess, sys
was, now = (subprocess.run(["git", "show", f"{side}:{sys.argv[1]}"], capture_output=True, check=True).stdout for side in sys.argv[2:])
sys.exit(was == now or ast.dump(ast.parse(was)) != ast.dump(ast.parse(now)))   # the same bytes: main took this part of the change meanwhile
PYTHON
}
for path in $(printf '%s\n' "$changed" | grep -E '^galaius/.*\.py$'); do
  same_code "$path" "$@" && continue
  module="${path%.py}"; module="${module%/__init__}"; module="${module//\//.}"
  parent="${module%.*}" leaf="${module##*.}"
  picked+=$'\n'"$(grep -rlE --include='test_*.py' "\\b${module//./\\.}\\b|from ${parent//./\\.} import [^#]*\\b${leaf}\\b" tests 2>/dev/null)"
done
files=()   # a loop, not `mapfile`: macOS ships bash 3.2
while IFS= read -r file; do
  [ -f "$file" ] && files+=("$file")
done < <(printf '%s\n' "$picked" | grep -v '^$' | sort -u)
[ "${#files[@]}" -gt 0 ] || exit 0
all_files=("${files[@]}")

# A change that passed here once is not retested after a rebase (2026-12-09: a 45 min run lost the race to a moving main eight
# times, each rebase starting it over). A pass is recorded under the change's own `git patch-id` (the same after a clean rebase):
# the base it ran on, then the test files that passed, each part's as soon as it passes (2026-12-20: a push killed by its command's
# one-hour limit at 11 green parts of 13 started over from none). A push of that change on a newer base reruns only the repository's rules (they judge
# the whole tree) and any test file new to it, unless the base's move touched one of the change's files, one of those tests, a
# conftest.py or a dependency (pyproject.toml, uv.lock): then everything runs. CHANGELOG.md counts for nothing there: every change writes in it and no
# test reads it, so main moving by any other change started a whole push over (2026-12-30: 37 min of tests, again). A single A..B range only; GitHub still runs every test after.
records="$(git rev-parse --path-format=absolute --git-common-dir)/prepush-passed" key="" kept="" skipped="" tree=""
if [ "$#" = 1 ] && case "$1" in *...*|-*) false ;; *..*) true ;; *) false ;; esac; then
  base="${1%%..*}" tip="${1##*..}"
  key="$(git diff --binary "$base" "$tip" -- . ':(exclude)CHANGELOG.md' | git patch-id --stable | cut -d' ' -f1)"
  tree="$(git rev-parse --verify --quiet "$tip^{tree}" || true)"
fi
if [ -n "$key" ] && [ -f "$records/$key" ]; then
  passed_on="$(head -1 "$records/$key")"
  if git cat-file -e "$passed_on^{commit}" 2>/dev/null; then
    moved="$(git diff --name-only "$passed_on" "$base" | grep -vE '^(CHANGELOG\.md)?$' || true)"
    own="$( { git diff --name-only "$base" "$tip"; tail -n +2 "$records/$key"; } | grep -v '^$' || true)"
    # A release moves main on every deploy by its own version alone (pyproject.toml, uv.lock): no test's dependency changed.
    was="$(git show "$passed_on:pyproject.toml" 2>/dev/null | grep -m1 '^version = ')" now="$(git show "$base:pyproject.toml" 2>/dev/null | grep -m1 '^version = ')"
    dependencies=""
    for file in pyproject.toml uv.lock; do
      [ "$(git show "$passed_on:$file" 2>/dev/null | awk -v was="$was" -v now="$now" '$0 == was { $0 = now } 1')" = "$(git show "$base:$file" 2>/dev/null)" ] || dependencies="$file"
    done
    if [ -z "$dependencies" ] && ! printf '%s\n' "$moved" | grep -qE '(^|/)conftest\.py$' \
       && [ -z "$(printf '%s\n' "$moved" | grep -Fx -f <(printf '%s\n' "$own") || true)" ]; then
      files=()
      for file in "${all_files[@]}"; do
        if printf '%s\n' "$repo_rules" | grep -qFx "$file" || ! tail -n +2 "$records/$key" | grep -qFx "$file"; then files+=("$file"); fi
      done
      kept="$(tail -n +2 "$records/$key" | grep -vFx -f <(printf '%s\n' "$repo_rules") || true)"
      skipped="pre-push: $(( ${#all_files[@]} - ${#files[@]} )) of this change's test file(s) passed here on ${passed_on:0:8} and nothing they read moved since: not rerun"
    fi
  fi
fi
# The very files that passed here, whatever base they stand on: a pass is recorded under the tested tree too, and a push whose tip has that
# same tree reruns none of its test files, the repository's rules included, for nothing they read moved (2026-12-28: main took one commit of
# a change whose 176 test files had passed in 48 min; the change's patch-id was another one, and all started over on the same bytes). Only a
# test that reads this repository's commits runs again: those are not in the tree.
if [ -n "$tree" ] && [ -f "$records/tree-$tree" ]; then
  again=() same=""
  for file in ${files[@]+"${files[@]}"}; do
    if grep -qFx "$file" "$records/tree-$tree" && ! grep -qE '"git".*REPO.*"(log|rev-list|merge-base|describe)"' "$file"; then same+="$file"$'\n'; else again+=("$file"); fi
  done
  if [ -n "$same" ]; then
    files=(${again[@]+"${again[@]}"})
    kept="$(printf '%s\n%s' "$kept" "$same" | grep -v '^$')"
    skipped+="${skipped:+$'\n'}pre-push: $(printf '%s' "$same" | grep -c '') of this push's test file(s) passed here on these very files (tree ${tree:0:8}): not rerun"
  fi
fi
record() {  # the record of this run: the base, then what stays passed from an earlier run; each part adds its files as it passes
  [ -n "$key" ] && mkdir -p "$records" || return 0
  find "$records" -type f -mtime +14 -delete 2>/dev/null
  { git rev-parse "$base"; [ -z "$kept" ] || printf '%s\n' "$kept"; } > "$records/$key.$$" && mv "$records/$key.$$" "$records/$key"
}
[ -z "${PREPUSH_LIST_ONLY:-}" ] || { [ "${#files[@]}" = 0 ] || printf '%s\n' "${files[@]}"; exit 0; }   # what a push would run, for tests/repo/test_prepush_scan.py
[ "${#files[@]}" -gt 0 ] || { record; echo "$skipped" >&2; exit 0; }
parts=$(( (${#files[@]} + BATCH - 1) / BATCH )) beside=$(( parts < JOBS ? parts : JOBS ))
# How long: the seconds one test file took here last time (each part's own time, over its files), 40 before any (2026-12-20: 104 files
# in 26 parts, 4 at once, 18 min). Said first, with the way past a time limit: a push dies with the command that started it.
pace="$(cat "$records/pace" 2>/dev/null)"
case "$pace" in ''|*[!0-9]*) pace=40;; esac
apart="nohup git push <remote> <commit>:refs/heads/main > push.log 2>&1 &"
! command -v systemd-run >/dev/null || apart="systemd-run --user --unit=push-<name> -p WorkingDirectory=\"\$PWD\" git push <remote> <commit>:refs/heads/main, read with journalctl --user -u push-<name>"
echo "pre-push: ${#files[@]} test file(s) touched by this push run here first, in $parts part(s) of $BATCH, $beside at once: about $(( (${#files[@]} * pace / beside + 59) / 60 )) min. A command with a shorter time limit takes the push down with it: start it apart ($apart); a push cut short goes on from the parts that passed." >&2
[ -z "$skipped" ] || echo "$skipped" >&2

# No wait for a quiet computer any more: the 1-minute load average stays over the core count all day where agents share capped cores
# (2026-12-20: load 20 to 35 on 12 cores while their group used 2.6 of its 6), so every push sat out the wait's whole 20 minutes.
# What it protected (a time-bound test red on a busy computer) is what the second run alone settles.

pytest_batch() {  # files...: one pytest process, as GitHub runs it
  # A per-test bound of 300 s here (GitHub keeps pyproject's 90 s): its thread timeout ends the whole batch process, and a computer
  # loaded by the agents on it makes a healthy 11 s test take over 90 s (2026-11-20: 4 pushes lost to it).
  local test=(uv run --frozen -q pytest -m "not integration" -q -rfE -p no:cacheprovider -o timeout="${PREPUSH_TEST_TIMEOUT:-300}" "$@")
  if command -v systemd-run >/dev/null && systemctl --user show-environment >/dev/null 2>&1; then
    systemd-run --user --quiet --wait --pipe --collect --unit="prepush-$$-${BASHPID:-}$RANDOM" --slice=galaius-agents.slice -p MemoryMax="$MEMORY" \
      -p WorkingDirectory="$PWD" -E PATH="$PATH" -E HOME="$HOME" -E LANG=C.UTF-8 -E LC_ALL=C.UTF-8 -E LANGUAGE=en "${test[@]}" </dev/null
  else
    # shellcheck disable=SC2046
    env $(env | grep -oE '^(GALAIUS|CLAUDE|CODEX|ANTHROPIC)[A-Z0-9_]*' | sed 's/^/-u /') LANG=C.UTF-8 LC_ALL=C.UTF-8 LANGUAGE=en "${test[@]}" </dev/null
  fi
}

# A test building a wheel offline (test_conversation_console) runs the project's own locked `uv` (on the test PATH),
# whose cache GitHub's first build fills with the build backend; here a pruned cache may lack it: one online build
# with that same uv first.
uv run --frozen -q uv build --wheel --quiet --out-dir out/tests/prepush-wheel >/dev/null 2>&1 \
  || echo "pre-push: could not build the wheel (offline?); a wheel test may fail" >&2
rm -rf out/tests/prepush-wheel
record
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
# A part is a service of the user manager: it outlives the push that asked for it. A push cut short (a command's time limit, its run ended)
# ends its own, by their names; left alone they went on beside the push started again.
cut_short() {
  trap '' TERM INT HUP
  # shellcheck disable=SC2046
  kill $(jobs -p) 2>/dev/null
  ! command -v systemctl >/dev/null || systemctl --user stop "prepush-$$-*.service" >/dev/null 2>&1
  exit 143
}
trap cut_short TERM INT HUP

passed() {  # index: its files join the record, in one write (parts end side by side)
  [ -n "$key" ] || return 0
  printf '%s\n' "${files[@]:$1 * BATCH:BATCH}" >> "$records/$key"
  # The tests read this folder: under the tip's tree only while the folder is that tree, no edit nor new file beside it.
  [ "$(git rev-parse 'HEAD^{tree}')" = "$tree" ] && [ -z "$(git --no-optional-locks status --porcelain)" ] || return 0
  printf '%s\n' "${files[@]:$1 * BATCH:BATCH}" >> "$records/tree-$tree"
}

part() {  # index: one part beside the others; its output is shown whole when it is red, its last line when it passed
  local index="$1" began="$SECONDS" told="red: run once more alone when the others have ended"
  if pytest_batch "${files[@]:index * BATCH:BATCH}" > "$work/$index.out" 2>&1; then
    passed "$index"; told="passed"
  else
    cat "$work/$index.out" >&2; touch "$work/$index.red"
  fi
  echo "$(( SECONDS - began ))" > "$work/$index.seconds"
  echo "pre-push: part $(( index + 1 ))/$parts $told in $(( SECONDS - began )) s ($(tail -n 1 "$work/$index.out" | cut -c1-80)); $(ls "$work" | grep -c '\.seconds$') of $parts done, $(( SECONDS / 60 )) min in" >&2
}

place() {  # one of the computer's JOBS places, held on descriptor 9 until it is closed
  command -v flock >/dev/null || return 0
  mkdir -p "$records"
  local number
  while :; do
    for ((number = 1; number <= JOBS; number++)); do
      exec 9>"$records/.place-$number"
      flock -n 9 && return 0
    done
    sleep 1
  done
}

worker() {  # takes the next part nobody took (`mkdir` gives it to one worker only), until none is left
  local index
  for ((index = 0; index < parts; index++)); do
    mkdir "$work/$index.taken" 2>/dev/null || continue
    place
    part "$index"
    exec 9>&-
  done
}

for ((job = 0; job < beside; job++)); do worker & done
wait
failed=0
for ((index = 0; index < parts; index++)); do
  [ -f "$work/$index.red" ] || continue
  echo "pre-push: part $(( index + 1 ))/$parts once more, alone:" >&2
  if pytest_batch "${files[@]:index * BATCH:BATCH}" >&2; then
    passed "$index"; echo "pre-push: part $(( index + 1 ))/$parts passed alone: its red came from running beside the others" >&2
  else
    failed=1
  fi
done
if [ "$failed" = 0 ]; then
  spent="$(cat "$work"/*.seconds | awk '{ total += $1 } END { print total + 0 }')"
  [ -z "$key" ] || echo "$(( spent / ${#files[@]} + 1 ))" > "$records/pace"
  exit 0
fi
echo "pre-push: a test this push touches fails here; it would fail GitHub's checks too. Fix it, then push." >&2
exit 1
