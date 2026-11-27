import { execFile } from "node:child_process";
import { createHash } from "node:crypto";
import { constants } from "node:fs";
import { open, realpath, stat } from "node:fs/promises";
import { extname, isAbsolute, relative, resolve, sep } from "node:path";
import { promisify } from "node:util";

const run = promisify(execFile);
const MAX_OUTPUT_BYTES = 256 * 1024;
const TIMEOUT_MS = 10_000;

function insideProject(project, file) {
  const path = relative(project, file);
  return path !== "" && path !== ".." && !path.startsWith(`..${sep}`) && !isAbsolute(path);
}

export async function extractPdfText(path, { cwd, signal, approvedDigest }) {
  const project = await realpath(cwd);
  if (isAbsolute(path) || extname(path).toLowerCase() !== ".pdf") {
    throw new Error("Specify a project-relative .pdf file.");
  }
  const candidate = resolve(project, path);
  if (!insideProject(project, candidate)) {
    throw new Error("PDF path must stay inside the current project.");
  }
  const pdf = await realpath(candidate);
  if (!insideProject(project, pdf)) {
    throw new Error("PDF path must stay inside the current project.");
  }
  if (!(await stat(pdf)).isFile()) {
    throw new Error("Specify a regular PDF file.");
  }
  let approvedBytes;
  if (approvedDigest) {
    const file = await open(candidate, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
    try {
      if (!(await file.stat()).isFile()) {
        throw new Error("Specify a regular PDF file.");
      }
      approvedBytes = await file.readFile();
      if (createHash("sha256").update(approvedBytes).digest("hex") !== approvedDigest) {
        throw new Error("The PDF changed after its acquisition was approved.");
      }
    } finally {
      await file.close();
    }
  }

  try {
    const extraction = run("pdftotext", ["-enc", "UTF-8", approvedBytes ? "-" : pdf, "-"], {
      cwd: project,
      encoding: "utf8",
      killSignal: "SIGKILL",
      maxBuffer: MAX_OUTPUT_BYTES,
      signal,
      timeout: TIMEOUT_MS,
    });
    if (approvedBytes) {
      // Poppler may close stdin early when it detects invalid input. Its exit status reports that failure.
      extraction.child.stdin.on("error", () => {});
      extraction.child.stdin.end(approvedBytes);
    }
    const { stdout } = await extraction;
    if (!stdout.trim()) {
      throw new Error("The PDF has no extractable text. This capability requires a text layer.");
    }
    return stdout;
  } catch (error) {
    if (error.code === "ENOENT") {
      throw new Error("Poppler's pdftotext executable is required on PATH.");
    }
    if (error.code === "ERR_CHILD_PROCESS_STDIO_MAXBUFFER") {
      throw new Error("PDF extraction exceeded the 256 KiB output limit.");
    }
    if (error.killed && !signal?.aborted) {
      throw new Error("PDF extraction exceeded the 10 second limit.");
    }
    if (typeof error.code === "number") {
      throw new Error(`pdftotext could not extract this file (exit code ${error.code}).`);
    }
    throw error;
  }
}

if (import.meta.main) {
  try {
    const [, , path, approval, ...extra] = process.argv;
    if (!path || extra.length || (approval && !/^--approved-sha256=[0-9a-f]{64}$/.test(approval))) {
      throw new Error("Usage: node extract.mjs <project-relative.pdf>");
    }
    const text = await extractPdfText(path, { cwd: process.cwd(), approvedDigest: approval?.split("=")[1] });
    process.stdout.write(text);
  } catch (error) {
    process.stderr.write(`${error.message}\n`);
    process.exitCode = 1;
  }
}
