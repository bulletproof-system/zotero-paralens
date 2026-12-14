import { log } from "../utils/log";

export const jobsRoot = () =>
  PathUtils.join(PathUtils.profileDir, "paralens-jobs");
const retention = 7 * 24 * 60 * 60 * 1000;
const marker = "paralens-cleanup.json";
const active = new Set<string>();
type Outcome = "complete" | "partial" | "cancelled" | "failed";
const diagnostics = new Set([
  "diagnostics.json",
  "error.json",
  "progress.json",
  "translation-quality.json",
  "mapping-warning.json",
  "partial-warning.json",
  "cleanup-warning.json",
]);
const outputs = new Set(["translated.pdf", "mapping.v1.json", "result.json"]);

export function trackJob(job: string): void {
  active.add(job);
}

function isDirectory(path: string): boolean {
  const file = Zotero.File.pathToFile(path);
  return !file.isSymlink() && file.isDirectory();
}

function isJob(job: string): boolean {
  return (
    PathUtils.parent(job) === jobsRoot() &&
    /^job-[\w-]*$/.test(PathUtils.filename(job)) &&
    isDirectory(job)
  );
}

// Never follow links or recursively remove a directory supplied by a status file.
async function removeTree(path: string): Promise<void> {
  const file = Zotero.File.pathToFile(path);
  if (file.isSymlink()) throw new Error("Unexpected link in job");
  if (file.isDirectory()) {
    for (const child of await IOUtils.getChildren(path)) {
      if (PathUtils.parent(child) !== path)
        throw new Error("Invalid job child");
      await removeTree(child);
    }
  }
  await IOUtils.remove(path, { ignoreAbsent: true });
}

async function jobFiles(job: string): Promise<string[] | undefined> {
  const files = await IOUtils.getChildren(job);
  for (const path of files) {
    const name = PathUtils.filename(path);
    const folder = /^(babeldoc|output)-[\w-]+$/.test(name);
    if (
      PathUtils.parent(path) !== job ||
      !(
        folder ||
        name === marker ||
        diagnostics.has(name) ||
        outputs.has(name) ||
        ["artifact-retention.json", "cancel"].includes(name)
      )
    )
      return;
    const file = Zotero.File.pathToFile(path);
    if (file.isSymlink() || file.isDirectory() !== folder) return;
  }
  return files;
}

async function prune(
  job: string,
  files: string[],
  keepDiagnostics: boolean,
): Promise<void> {
  // Remove the receipt last so a locked file can be retried on next startup.
  for (const child of files) {
    const name = PathUtils.filename(child);
    if (name === marker || (keepDiagnostics && diagnostics.has(name))) continue;
    if (PathUtils.parent(child) !== job) throw new Error("Invalid job child");
    await removeTree(child);
  }
  if (!keepDiagnostics) {
    await IOUtils.remove(PathUtils.join(job, marker), { ignoreAbsent: true });
    await IOUtils.remove(job, { ignoreAbsent: true });
  }
}

async function writeReceipt(job: string, outcome: Outcome): Promise<void> {
  const path = PathUtils.join(job, marker);
  await IOUtils.writeJSON(
    path,
    { schemaVersion: 1, outcome, finished: Date.now() },
    { tmpPath: path + ".tmp" },
  );
}

/** Only the frontend can confirm that both imported attachments were verified. */
export async function finishJob(job: string, outcome: Outcome): Promise<void> {
  try {
    if (!isDirectory(jobsRoot()) || !isJob(job)) return;
    const files = await jobFiles(job);
    if (!files) return;
    await writeReceipt(job, outcome);
    if (outcome !== "failed") await prune(job, files, outcome === "partial");
  } catch {
    log("作业临时文件未能清理；不影响翻译结果");
  } finally {
    active.delete(job);
  }
}

export interface CleanupSummary {
  removed: number;
  skipped: number;
  failed: number;
}

type VerifyImport = (job: string) => Promise<boolean>;

async function cleanOne(
  job: string,
  verifyImport?: VerifyImport,
): Promise<boolean> {
  // Most older results have no receipt and need a manual attachment check.
  if (
    !verifyImport &&
    !(await IOUtils.exists(PathUtils.join(job, marker))) &&
    !(await IOUtils.exists(PathUtils.join(job, "error.json")))
  )
    return false;
  const files = await jobFiles(job);
  if (!files) return false;
  const names = new Set(files.map((path) => PathUtils.filename(path)));
  const published = [...outputs].some((name) => names.has(name));
  const receiptPath = PathUtils.join(job, marker);
  const cutoff = Date.now() - retention;
  if (names.has(marker)) {
    const receipt = (await IOUtils.readJSON(receiptPath)) as {
      schemaVersion: number;
      outcome: Outcome;
      finished: number;
    };
    if (
      receipt?.schemaVersion !== 1 ||
      !Number.isSafeInteger(receipt.finished) ||
      receipt.finished <= 0
    )
      return false;
    switch (receipt.outcome) {
      case "complete":
      case "cancelled":
        break;
      case "partial":
        if (!verifyImport && receipt.finished > cutoff) {
          if (
            published ||
            [...names].some((name) => /^(babeldoc|output)-/.test(name))
          )
            await prune(job, files, true);
          return false;
        }
        break;
      case "failed":
        if (published || (!verifyImport && receipt.finished > cutoff))
          return false;
        break;
      default:
        return false;
    }
  } else if (published) {
    // A worker result alone says nothing about the Zotero import.
    if (
      !verifyImport ||
      !names.has("result.json") ||
      !(await verifyImport(job))
    )
      return false;
  } else if (names.has("error.json")) {
    const errorPath = PathUtils.join(job, "error.json");
    const error = (await IOUtils.readJSON(errorPath)) as {
      schemaVersion: number;
      code: string;
    };
    if (error?.schemaVersion !== 1 || typeof error.code !== "string")
      return false;
    const modified = (await IOUtils.stat(errorPath)).lastModified;
    if (!verifyImport && (!modified || modified > cutoff)) return false;
  } else {
    // A progress file or a cancel request is not proof of worker exit.
    return false;
  }
  if (active.has(job) || !isDirectory(jobsRoot()) || !isJob(job)) return false;
  if (!names.has(marker))
    await writeReceipt(job, published ? "complete" : "failed");
  await prune(job, files, false);
  return true;
}

let sweeping = false;
/** Manual cleanup additionally checks legacy imports and waives the diagnostic grace period. */
export async function cleanJobs(
  verifyImport?: VerifyImport,
): Promise<CleanupSummary> {
  if (sweeping) throw new Error("作业清理正在进行");
  sweeping = true;
  const summary = { removed: 0, skipped: 0, failed: 0 };
  try {
    const root = jobsRoot();
    if (!(await IOUtils.exists(root))) return summary;
    if (!isDirectory(root)) throw new Error("Invalid job root");
    for (const job of await IOUtils.getChildren(root)) {
      try {
        if (
          !active.has(job) &&
          isJob(job) &&
          (await cleanOne(job, verifyImport))
        )
          summary.removed++;
        else summary.skipped++;
      } catch {
        summary.failed++;
      }
    }
    if (summary.failed) log(`有 ${summary.failed} 个作业目录无法清理`);
    return summary;
  } finally {
    sweeping = false;
  }
}
