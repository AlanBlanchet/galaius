# Sourced by the tracked hooks. This repository is PUBLIC: the private-material denylist (one
# case-insensitive ERE per line, `#` comments) lives in <git-common-dir>/info/private-terms, a file
# git never tracks, so the list itself never reaches the public repository.

# The denylist as one alternation; empty (with a warning) when this checkout has no list. Fails when the list is there and
# cannot be read (a link to a file that is gone, a line that is no pattern): nothing would be checked.
private_terms() {
    local file terms
    file="$(git rev-parse --path-format=absolute --git-common-dir)/info/private-terms"
    if [ ! -e "$file" ] && [ ! -L "$file" ]; then
        echo "[hook] WARN: $file is missing; private-term scan skipped" >&2
        return 0
    fi
    if [ ! -f "$file" ] || [ ! -r "$file" ]; then
        echo "[hook] FAIL: $file cannot be read; nothing was checked against it" >&2
        return 1
    fi
    terms="$(grep -aEv '^[[:space:]]*(#|$)' "$file" | paste -sd '|' -)" || true
    if [ "$(printf 'x\n' | grep -aciE "$terms" 2>/dev/null)" = "" ]; then
        echo "[hook] FAIL: $file holds a line that is no pattern; nothing was checked against it" >&2
        return 1
    fi
    printf '%s\n' "$terms"
}

# The lines of stdin matching the denylist (nothing when the list is empty).
private_hits() {
    local terms="$1"
    [ -n "$terms" ] || { cat >/dev/null; return 0; }
    # Read twice: in the reader's own language (an accented word in any case), then byte by byte, since a line holding a byte that
    # is no text matches nothing there on macOS.
    local text
    text="$(cat)"
    { printf '%s\n' "$text" | grep -aiE "$terms"; printf '%s\n' "$text" | LC_ALL=C grep -aiE "$terms"; } 2>/dev/null \
        | LC_ALL=C sort -u | head -5 | LC_ALL=C cut -c1-160 || true
}

# The text written in base64 inside the added diff lines of stdin (encoded.py). Fails when no Python here can read it.
encoded_text() {
    local python
    for python in python3 python; do
        "$python" -c '' >/dev/null 2>&1 && { LC_ALL=C sed 's/^+//' | "$python" -I "$(dirname "$0")/encoded.py"; return; }
    done
    echo "[hook] FAIL: no Python here to read encoded text with" >&2
    return 1
}
