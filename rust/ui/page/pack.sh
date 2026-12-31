#!/usr/bin/env bash
# pack.sh OUT: what a server needs to serve the screens as pages, built into OUT:
#   galaius-page   what writes a page out: JSON in, HTML out, no file, no network (static: any Linux of this processor runs it)
#   page.js, page_bg.wasm   the program a conversation's page starts once its words are shown, each also compressed (.br)
#   places.js, places_bg.wasm   the same for the pages of a project's lists: a page downloads the program of its own screens only
#   worker.js      what keeps a page on a device; letters.woff2   its letters
# A program is built with the standard library for its size and without the words of a panic, which nobody reads in a page:
# 189 kB compressed become 155. That takes the sources of the standard library (rustup component add rust-src) and what the
# compiler still calls unstable, hence RUSTC_BOOTSTRAP: the compiler is the one rust-toolchain.toml pins.
# It fails when a program is larger than a phone should download (LIMIT). Needs node, and wasm-bindgen (the version of
# Cargo.lock) and wasm-opt: in PATH, or named by WASM_BINDGEN and WASM_OPT. CARGO_ARGS goes to both builds (« -j2 »).
set -euo pipefail
LIMIT=160000
out=$(realpath -m "${1:?pack.sh OUT}")
here=$(cd "$(dirname "$0")" && pwd)
cd "$here/.."
native=${PAGE_TARGET:-x86_64-unknown-linux-musl}
target=$(cargo metadata --format-version 1 --no-deps | node -pe 'JSON.parse(require("fs").readFileSync(0)).target_directory')
mkdir -p "$out"
rm -f "$out"/{galaius-page,{page,places}.js,{page,places}.js.br,{page,places}_bg.wasm,{page,places}_bg.wasm.br,worker.js,letters.woff2}

node --test "$here/kept.test.mjs" >&2

# program NAME SCREENS: the program of those screens (page/Cargo.toml « features ») under that name.
program() {
  # shellcheck disable=SC2086
  RUSTC_BOOTSTRAP=1 RUSTFLAGS="-Zunstable-options -Cpanic=immediate-abort -Zfmt-debug=none -Zlocation-detail=none" \
    cargo build ${CARGO_ARGS:-} --locked -p galaius-page --lib --profile page --target wasm32-unknown-unknown \
    --no-default-features --features "$2" -Zbuild-std=std,panic_abort -Zbuild-std-features=optimize_for_size
  "${WASM_BINDGEN:-wasm-bindgen}" --target web --no-typescript --out-dir "$out" --out-name "$1" "$target/wasm32-unknown-unknown/page/galaius_page.wasm"
  # Functions stay apart: joined into one, they compress less.
  "${WASM_OPT:-wasm-opt}" --flatten --rereloop -Oz -Oz --converge --one-caller-inline-max-function-size=0 --strip-debug --strip-producers --enable-bulk-memory --enable-nontrapping-float-to-int \
    --enable-sign-ext --enable-mutable-globals --enable-reference-types --enable-multivalue -o "$out/$1_bg.wasm" "$out/$1_bg.wasm"
}
program page talk
program places lists
# shellcheck disable=SC2086
cargo build ${CARGO_ARGS:-} --locked -p galaius-page --bin galaius-page --release --target "$native"

install -m 755 "$target/$native/release/galaius-page" "$out/galaius-page"
install -m 644 "$here/src/worker.js" "$here/letters.woff2" "$out/"

node - "$out" "$LIMIT" <<'JS'
const { brotliCompressSync, constants } = require("zlib"), fs = require("fs"), [, , out, limit] = process.argv;
let large = false;
for (const program of ["page", "places"]) {
  let whole = 0;
  for (const name of [`${program}.js`, `${program}_bg.wasm`]) {
    const small = brotliCompressSync(fs.readFileSync(`${out}/${name}`), { params: { [constants.BROTLI_PARAM_QUALITY]: 11 } });
    fs.writeFileSync(`${out}/${name}.br`, small);
    whole += small.length;
  }
  console.log(`${program}: ${whole} bytes compressed, at most ${limit}`);
  large ||= whole > Number(limit);
}
if (large) process.exit(1);
JS
