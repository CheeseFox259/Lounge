import { execFile } from "node:child_process";
import { realpath, stat } from "node:fs/promises";
import { extname, isAbsolute, relative, resolve, sep } from "node:path";
import { promisify } from "node:util";

const run = promisify(execFile);
const MAX_OUTPUT_BYTES = 256 * 1024;
const TIMEOUT_MS = 10_000;

function insideProject(project, file) {
  const path = relative(project, file);
  return path !== "" && path !== ".." && !path.startsWith(`..${sep}`) && !isAbsolute(path);
}

export async function extractPdfText(path, { cwd, signal }) {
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

  try {
    const { stdout } = await run("pdftotext", ["-enc", "UTF-8", pdf, "-"], {
      cwd: project,
      encoding: "utf8",
      killSignal: "SIGKILL",
      maxBuffer: MAX_OUTPUT_BYTES,
      signal,
      timeout: TIMEOUT_MS,
    });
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
    if (process.argv.length !== 3) {
      throw new Error("Usage: node extract.mjs <project-relative.pdf>");
    }
    const text = await extractPdfText(process.argv[2], { cwd: process.cwd() });
    process.stdout.write(text);
  } catch (error) {
    process.stderr.write(`${error.message}\n`);
    process.exitCode = 1;
  }
}
