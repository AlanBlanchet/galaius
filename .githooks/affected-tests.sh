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
set -uo pipefail
BATCH="${PREPUSH_TEST_BATCH:-8}" MEMORY="${PREPUSH_TEST_MEMORY:-4G}"
# shellcheck disable=SC2068
changed="$(git log --name-only --diff-filter=d --format= $@ -- '*.py' | sort -u)"
[ -n "$(git log --name-only --format= $@ | sort -u)" ] || exit 0
# The repository's own rules (folder size, file and module names, source text, topology) are checked by GitHub on every push whatever it changes: a push that
# adds a file past a folder's limit changes no module a test names, and went red there (2026-11-23: galaius/agents held 21 files). They run here every
# time, but test_workplace_motion (a browser, ~100 s), which stays an affected test.
repo_rules="$(ls tests/repo/test_*.py 2>/dev/null | grep -v '/test_workplace_motion\.py$' || true)"
picked="$(printf '%s\n' "$changed" | grep -E '^tests/.*test_[^/]*\.py$' || true)"
picked+=$'\n'"$repo_rules"
for path in $(printf '%s\n' "$changed" | grep -E '^galaius/.*\.py$'); do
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
# the base it ran on, then its test files. A push of that change on a newer base reruns only the repository's rules (they judge
# the whole tree) and any test file new to it, unless the base's move touched one of the change's files, one of those tests, a
# conftest.py or a dependency (pyproject.toml, uv.lock): then everything runs. A single A..B range only; GitHub still runs every test after.
records="$(git rev-parse --path-format=absolute --git-common-dir)/prepush-passed" key=""
if [ "$#" = 1 ] && case "$1" in *...*|-*) false ;; *..*) true ;; *) false ;; esac; then
  base="${1%%..*}" tip="${1##*..}"
  key="$(git diff --binary "$base" "$tip" | git patch-id --stable | cut -d' ' -f1)"
fi
if [ -n "$key" ] && [ -f "$records/$key" ]; then
  passed_on="$(head -1 "$records/$key")"
  if git cat-file -e "$passed_on^{commit}" 2>/dev/null; then
    moved="$(git diff --name-only "$passed_on" "$base" | grep -v '^$' || true)"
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
      echo "pre-push: this change passed $(( ${#all_files[@]} - ${#files[@]} )) of its test file(s) here on ${passed_on:0:8}; the base moved without touching them: not rerun" >&2
    fi
  fi
fi
[ -z "${PREPUSH_LIST_ONLY:-}" ] || { [ "${#files[@]}" = 0 ] || printf '%s\n' "${files[@]}"; exit 0; }   # what a push would run, for tests/repo/test_prepush_scan.py
[ "${#files[@]}" -gt 0 ] || exit 0
echo "pre-push: ${#files[@]} test file(s) touched by this push, run here first (Linux, batches of ${BATCH}):" >&2

# The batches start when this computer is quiet: its tests have per-test time bounds (90 s, a cold console child, an ffmpeg clip) a
# computer loaded by the agents running on it breaks (2026-11-19: load average 13 to 107 on 12 cores, a different test red on
# every push, each passing alone). Waits while the 1-minute load average is over PREPUSH_QUIET_LOAD (default: the core count)
# for at most PREPUSH_QUIET_SECONDS (default 1200) once per push, then runs anyway; no /proc/loadavg (not Linux): no wait.
quiet() {
  [ -r /proc/loadavg ] || return 0
  local limit="${PREPUSH_QUIET_LOAD:-$(nproc 2>/dev/null || echo 4)}" until=$((SECONDS + ${PREPUSH_QUIET_SECONDS:-1200})) load told=0
  case "$limit" in ''|*[!0-9.]*) echo "pre-push: PREPUSH_QUIET_LOAD=$limit is no number: not waiting" >&2; return 0;; esac
  while read -r load _ < /proc/loadavg && awk -v current="$load" -v wanted="$limit" 'BEGIN { exit !(current > wanted) }' && [ "$SECONDS" -lt "$until" ]; do
    [ "$told" = 0 ] && echo "pre-push: waiting for this computer to be quiet (load average $load, wanted under $limit; at most ${PREPUSH_QUIET_SECONDS:-1200} s)" >&2
    told=1; sleep $(( until - SECONDS < 15 ? until - SECONDS : 15 ))
  done
}

pytest_batch() {  # files...: one pytest process, as GitHub runs it
  # A per-test bound of 300 s here (GitHub keeps pyproject's 90 s): its thread timeout ends the whole batch process, and a computer
  # loaded by the agents on it makes a healthy 11 s test take over 90 s (2026-11-20: 4 pushes lost to it).
  local test=(uv run --frozen -q pytest -m "not integration" -q -rfE -p no:cacheprovider -o timeout="${PREPUSH_TEST_TIMEOUT:-300}" "$@")
  if command -v systemd-run >/dev/null && systemctl --user show-environment >/dev/null 2>&1; then
    systemd-run --user --quiet --wait --pipe --collect --slice=galaius-agents.slice -p MemoryMax="$MEMORY" \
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
failed=0
# Once for the whole push (a wait per batch would add up to nine times its bound), and only for tests with time bounds: the
# repository's rules alone (a re-push after a rebase) start at once.
[ -z "$(printf '%s\n' "${files[@]}" | grep -vFx -f <(printf '%s\n' "$repo_rules") || true)" ] || quiet
for ((start = 0; start < ${#files[@]}; start += BATCH)); do
  pytest_batch "${files[@]:start:BATCH}" >&2 || failed=1
done
if [ "$failed" = 0 ]; then
  if [ -n "$key" ] && mkdir -p "$records"; then
    find "$records" -type f -mtime +14 -delete 2>/dev/null
    { git rev-parse "$base"; printf '%s\n' "${all_files[@]}"; } > "$records/$key.$$" && mv "$records/$key.$$" "$records/$key"
  fi
  exit 0
fi
echo "pre-push: a test this push touches fails here; it would fail GitHub's checks too. Fix it, then push." >&2
exit 1
