// Prints, one per line, every top-level package folder in the image's node_modules (scoped packages as @scope/name).
// Run INSIDE the image (working directory /opt/sandbox); the output is docker/node-package-names.txt.
// Left out: hidden folders and .bin (not packages) and folders without a package.json (not importable packages).
const fs = require("fs");
const path = require("path");
const root = path.join(process.cwd(), "node_modules");
const found = [];
for (const entry of fs.readdirSync(root, { withFileTypes: true })) {
  if (entry.name.startsWith(".") || !(entry.isDirectory() || entry.isSymbolicLink())) continue;
  if (entry.name.startsWith("@")) {
    for (const inner of fs.readdirSync(path.join(root, entry.name), { withFileTypes: true })) {
      if (!inner.name.startsWith(".") && fs.existsSync(path.join(root, entry.name, inner.name, "package.json"))) found.push(`${entry.name}/${inner.name}`);
    }
  } else if (fs.existsSync(path.join(root, entry.name, "package.json"))) {
    found.push(entry.name);
  }
}
console.log(found.sort().join("\n"));
