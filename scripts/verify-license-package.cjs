const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const Zip = require("adm-zip");
const root = path.resolve(__dirname, "..");
const archive = new Zip(path.join(root, ".scaffold/build/zotero-paralens.xpi"));
const materials = [
  "LICENSE",
  "THIRD_PARTY_NOTICES.md",
  "licenses/zotero-plugin-toolkit-LICENSE.txt",
  "licenses/BabelDOC-0.8.1-LICENSE.txt",
  "docs/source-distribution.md",
];
const packaged = archive
  .getEntries()
  .filter(({ entryName }) =>
    /(?:^|\/)(?:[^/]*LICENSE(?:\.txt)?|THIRD_PARTY_NOTICES\.md|DEPENDENCIES\.json|source-distribution\.md)$/i.test(
      entryName,
    ),
  )
  .map(({ entryName }) => entryName);
assert.deepEqual(
  packaged.sort(),
  materials.slice().sort(),
  "Unexpected or missing XPI license materials",
);
for (const file of materials) {
  assert.deepEqual(
    archive.readFile(file),
    fs.readFileSync(path.join(root, file)),
    "Modified XPI resource: " + file,
  );
}
for (const entry of archive.getEntries()) {
  const components = entry.entryName.split("/");
  assert.ok(
    !components.some(
      (name) =>
        name === ".env" ||
        name.startsWith(".env.") ||
        [
          ".venv",
          "node_modules",
          "logins.json",
          "key4.db",
          "zotero.sqlite",
        ].includes(name),
    ),
    "Private/runtime file in XPI: " + entry.entryName,
  );
}
console.log(
  "Verified static license materials and source instructions in XPI.",
);
