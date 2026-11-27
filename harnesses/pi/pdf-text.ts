import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { Type } from "typebox";
import { extractPdfText } from "../../capabilities/pdf-text/extract.mjs";

const run = promisify(execFile);

export default function (pi: ExtensionAPI) {
  const scope = process.env.LOUNGE_PDF_HANDOFF;
  const handoff = scope ? JSON.parse(scope) as { input: string; argv: [string, ...string[]] } : undefined;
  pi.registerTool({
    name: "lounge_pdf_text",
    label: "PDF text",
    description: "Extract the text layer of a local PDF in the current project.",
    parameters: Type.Object({
      path: Type.String({ description: "Project-relative path to a .pdf file." }),
    }),
    exposure: "direct",
    async execute(_id, { path }, signal, _onUpdate, context) {
      if (handoff && path !== handoff.input) {
        throw new Error(`Use the approved project-relative PDF: ${handoff.input}`);
      }
      const text = handoff
        ? await invokeManagedPdf(handoff.argv, context.cwd, signal)
        : await extractPdfText(path, { cwd: context.cwd, signal });
      return { content: [{ type: "text", text }], details: {} };
    },
  });
}

async function invokeManagedPdf([command, ...args]: [string, ...string[]], cwd: string, signal?: AbortSignal) {
  const { stdout } = await run(command, args, { cwd, signal, timeout: 35_000 });
  return JSON.parse(stdout).facts.document.text as string;
}
