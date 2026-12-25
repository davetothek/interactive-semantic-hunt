// Copy the editing rules of ish into the build, so the package holds them.
// The one source of each file is in the Python package of this checkout.
// The arguments name other folders: the source, then the destination.

const fs = require("node:fs");
const path = require("node:path");

const [
  from = path.join(__dirname, "..", "..", "..", "src", "ish", "interfaces", "assets"),
  into = path.join(__dirname, "..", "out", "assets"),
] = process.argv.slice(2);

fs.mkdirSync(into, { recursive: true });
for (const name of ["editing.js", "editing_field.js"]) {
  const source = path.join(from, name);
  if (!fs.existsSync(source)) {
    console.error(`assets: ${source} is missing. Build from a checkout of ish.`);
    process.exit(1);
  }
  fs.copyFileSync(source, path.join(into, name));
}
