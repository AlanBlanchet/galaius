// The licences of what the packaged extension carries that is not ours, in NOTICES.txt at its top: the art packs of `media/`
// and the npm packages its bundles hold, each with its own licence text. Run by `npm run compile`, after the bundles.
// A package with no licence text, or under a licence that asks for more than its notice, stops the build.
const fs = require("fs");
const path = require("path");

const root = path.resolve(__dirname, "..");
const NOTICE_ONLY = ["0BSD", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "CC0-1.0", "ISC", "MIT"];
const LICENCE = /^(licen[cs]e|copying|notice)([-_.].*)?$/i;

/** The packages in the bundles (esbuild's own account of each), and those the package would ship as they are. */
function packages(folder, bundles, lock) {
  const held = new Set(Object.entries(lock.packages).filter(([at, about]) => at.startsWith("node_modules/") && !about.dev).map(([at]) => at));
  for (const bundle of bundles) {
    for (const input of Object.keys(bundle.inputs)) {
      const at = input.match(/^(.*node_modules\/(?:@[^/]+\/)?[^/]+)\//);
      if (at) held.add(at[1]);
    }
  }
  return [...held].sort().map((at) => {
    const about = JSON.parse(fs.readFileSync(path.join(folder, at, "package.json"), "utf8"));
    const texts = fs.readdirSync(path.join(folder, at)).filter((name) => LICENCE.test(name)).sort();
    if (!texts.length) throw new Error(`${about.name} ${about.version} ships no licence text: it cannot be in the extension`);
    if (!NOTICE_ONLY.includes(about.license)) throw new Error(`${about.name} ${about.version}: licence ${about.license} asks for more than its notice, or was never judged`);
    return { name: `${about.name} ${about.version}`, licence: about.license, source: `https://www.npmjs.com/package/${about.name}/v/${about.version}`,
      text: texts.map((name) => fs.readFileSync(path.join(folder, at, name), "utf8").trim()).join("\n\n") };
  });
}

/** The art packs, each by the licence file kept beside its pictures. */
function art(folder) {
  return fs.readdirSync(folder).filter((name) => LICENCE.test(name)).sort().map((name) => {
    const text = fs.readFileSync(path.join(folder, name), "utf8").replace(/\r\n/g, "\n").trim();
    if (!text.includes("Creative Commons Zero")) throw new Error(`${name}: a licence never judged`);
    return { name: name.replace(/^LICENSE-|\.txt$/g, "").replace(/-/g, " "), licence: "CC0-1.0", source: "", text };
  });
}

function notices(held) {
  const listed = held.map(({ name, licence, source }) => [name, `    Licence: ${licence}`, ...(source ? [`    Source: ${source}`] : [])].join("\n"));
  const rule = "=".repeat(80);
  return ["Galaius for VS Code: the work of others it contains, and their licences.", ...listed,
    ...held.map(({ name, text }) => `${rule}\nLicence of: ${name}\n${rule}\n\n${text}`)].join("\n\n") + "\n";
}

const bundles = ["webview", "workplace"].map((name) => JSON.parse(fs.readFileSync(path.join(root, "out", `${name}.meta.json`), "utf8")));
const lock = JSON.parse(fs.readFileSync(path.join(root, "package-lock.json"), "utf8"));
const held = [...packages(root, bundles, lock), ...art(path.join(root, "media", "world"))];
fs.writeFileSync(path.join(root, "NOTICES.txt"), notices(held));
console.log(`NOTICES.txt: ${held.length} notices`);
