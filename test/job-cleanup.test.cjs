const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const { lstatSync } = require("node:fs");
const path = require("node:path");
const os = require("node:os");
const { createHash } = require("node:crypto");
const { buildSync } = require("esbuild");
const outfile = path.resolve(".scaffold/job-cleanup-test.cjs");
buildSync({
  stdin: {
    contents: `export * from "./src/backend/jobCleanup"; export * from "./src/mapping/store";`,
    resolveDir: process.cwd(),
  },
  bundle: true,
  platform: "node",
  outfile,
});
const {
  finishJob,
  trackJob,
  cleanJobs,
  jobsRoot,
  legacyImportVerifier,
} = require(outfile);
const day = 86400000;
const sha = (data) => createHash("sha256").update(data).digest("hex");
const writeJSON = (file, value) => fs.writeFile(file, JSON.stringify(value));
async function setup(t) {
  const profileDir = await fs.mkdtemp(
    path.join(os.tmpdir(), "paralens-clean-"),
  );
  t.after(() => fs.rm(profileDir, { recursive: true, force: true }));
  global.PathUtils = {
    profileDir,
    join: path.join,
    parent: path.dirname,
    filename: path.basename,
  };
  global.Zotero = {
    File: {
      pathToFile: (file) => ({
        isSymlink: () => lstatSync(file).isSymbolicLink(),
        isDirectory: () => lstatSync(file).isDirectory(),
      }),
    },
  };
  global.IOUtils = {
    exists: (file) =>
      fs.access(file).then(
        () => true,
        () => false,
      ),
    getChildren: async (dir) =>
      (await fs.readdir(dir)).map((name) => path.join(dir, name)),
    readJSON: async (file) => JSON.parse(await fs.readFile(file, "utf8")),
    writeJSON,
    stat: async (file) => ({ lastModified: (await fs.stat(file)).mtimeMs }),
    computeHexDigest: async (file) => sha(await fs.readFile(file)),
    remove: async (file) =>
      (await fs.lstat(file)).isDirectory() ? fs.rmdir(file) : fs.unlink(file),
  };
  return async (name, files = {}) => {
    const job = path.join(jobsRoot(), name);
    await fs.mkdir(job, { recursive: true });
    for (const [key, value] of Object.entries(files))
      await writeJSON(path.join(job, key), value);
    return job;
  };
}

test("startup expires only terminal failures and partial diagnostics after seven days", async (t) => {
  const make = await setup(t);
  assert.equal((await cleanJobs()).removed, 0);
  const receipt = (outcome, age) => ({
    "paralens-cleanup.json": {
      schemaVersion: 1,
      outcome,
      finished: Date.now() - age * day,
    },
  });
  const error = {
    "error.json": { schemaVersion: 1, code: "translation_failed" },
  };
  const old = await make("job-old", error);
  const then = new Date(Date.now() - 8 * day);
  await fs.utimes(path.join(old, "error.json"), then, then);
  await make("job-recent", error);
  await make("job-failed", receipt("failed", 7));
  await make("job-partial", receipt("partial", 8));
  await make("job-fresh", receipt("partial", 6));
  await make("job-import", {
    ...receipt("failed", 8),
    "translated.pdf": "only copy",
  });
  await make("job-unmarked", {
    "result.json": {},
    "translated.pdf": "only copy",
  });
  await make("job-running", { "progress.json": {}, cancel: "" });
  await make("job-unknown", {
    ...receipt("failed", 9),
    "notes.txt": "private",
  });
  await make("not-a-job", receipt("complete", 10));
  const active = await make("job-active", receipt("complete", 8));
  trackJob(active);
  assert.deepEqual(await cleanJobs(), { removed: 3, skipped: 8, failed: 0 });
  assert.deepEqual(await cleanJobs(async () => false), {
    removed: 2,
    skipped: 6,
    failed: 0,
  });
  assert.deepEqual((await fs.readdir(jobsRoot())).sort(), [
    "job-active",
    "job-import",
    "job-running",
    "job-unknown",
    "job-unmarked",
    "not-a-job",
  ]);
  await finishJob(active, "cancelled");
});

test("a locked output keeps its cleanup receipt and is retried without touching links", async (t) => {
  const make = await setup(t);
  const job = await make("job-", { "translated.pdf": "copy" });
  const remove = IOUtils.remove;
  IOUtils.remove = async () => {
    throw Error("file in use");
  };
  await finishJob(job, "complete");
  assert.ok(await IOUtils.exists(path.join(job, "paralens-cleanup.json")));
  IOUtils.remove = remove;
  const outside = path.join(global.PathUtils.profileDir, "outside");
  await fs.mkdir(outside);
  await writeJSON(path.join(outside, "keep.json"), {});
  await fs.symlink(outside, path.join(jobsRoot(), "job-link"), "junction");
  const linked = await make("job-inner", {
    "error.json": { schemaVersion: 1, code: "storage_failure" },
  });
  await fs.symlink(outside, path.join(linked, "output-link"), "junction");
  assert.deepEqual(await cleanJobs(async () => false), {
    removed: 1,
    skipped: 2,
    failed: 0,
  });
  assert.ok(await IOUtils.exists(path.join(outside, "keep.json")));
});

test("manual cleanup requires the exact stored legacy mapping and both matching PDFs", async (t) => {
  const make = await setup(t);
  const pdf = path.join(global.PathUtils.profileDir, "stored.pdf");
  const mapping = path.join(global.PathUtils.profileDir, "stored.json");
  const target = {
    isPDFAttachment: () => true,
    isStoredFileAttachment: () => true,
    getFilePathAsync: async () => pdf,
  };
  const attachment = {
    isAttachment: () => true,
    isStoredFileAttachment: () => true,
    hasTag: () => true,
    getFilePathAsync: async () => mapping,
  };
  Zotero.Items = {
    getByLibraryAndKeyAsync: async () => target,
    getAll: async () => [attachment],
  };
  const task = {
    state: "completed",
    libraryID: 1,
    sourceKey: "SOURCE01",
    targetKey: "TARGET01",
  };
  const doc = { sha256: sha("pdf"), pageCount: 1 };
  const draft = {
    schemaVersion: 1,
    source: doc,
    target: doc,
    segments: [
      {
        id: "one",
        level: "paragraph",
        status: "failed",
        source: [],
        target: [],
      },
    ],
    provenance: {
      backend: "test",
      createdAt: new Date().toISOString(),
      adapterVersion: "1",
    },
  };
  const stored = {
    ...draft,
    completion: "complete",
    source: { ...doc, attachmentKey: task.sourceKey },
    target: { ...doc, attachmentKey: task.targetKey },
  };
  const job = await make("job-legacy", { "mapping.v1.json": draft });
  const translatedPdfPath = path.join(job, "translated.pdf");
  await fs.writeFile(translatedPdfPath, "pdf");
  await writeJSON(path.join(job, "result.json"), {
    translatedPdfPath,
    mappingDraftPath: path.join(job, "mapping.v1.json"),
  });
  const run = () => cleanJobs(legacyImportVerifier([task]));
  await fs.writeFile(pdf, "different");
  await writeJSON(mapping, stored);
  assert.equal((await run()).skipped, 1);
  await fs.writeFile(pdf, "pdf");
  await writeJSON(mapping, { ...stored, completion: "partial" });
  assert.equal((await run()).skipped, 1);
  await writeJSON(mapping, stored);
  assert.deepEqual(await run(), { removed: 1, skipped: 0, failed: 0 });
  assert.equal(await fs.readFile(pdf, "utf8"), "pdf");
  assert.deepEqual(await IOUtils.readJSON(mapping), stored);
});

test("partial cleanup drops nested working files but leaves diagnostics and skips unexpected files", async (t) => {
  const make = await setup(t);
  const job = await make("job-nested", {
    "diagnostics.json": {},
    "translated.pdf": "copy",
    "mapping.v1.json": {},
    "artifact-retention.json": {},
  });
  for (const dir of ["babeldoc-data", "output-dir"]) {
    const nested = path.join(job, dir, "nested");
    await fs.mkdir(nested, { recursive: true });
    await fs.writeFile(path.join(nested, "payload"), Buffer.alloc(1024 * 1024));
  }
  await finishJob(job, "partial");
  assert.deepEqual((await fs.readdir(job)).sort(), [
    "diagnostics.json",
    "paralens-cleanup.json",
  ]);
  const unknown = await make("job-extra", {
    "untouched.txt": "keep",
    "translated.pdf": "copy",
  });
  await finishJob(unknown, "complete");
  assert.ok(await IOUtils.exists(path.join(unknown, "untouched.txt")));
  assert.ok(await IOUtils.exists(path.join(unknown, "translated.pdf")));
});
