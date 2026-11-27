import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { extractPdfText } from "../../capabilities/pdf-text/extract.mjs";

export default function (pi: ExtensionAPI) {
  pi.registerTool({
    name: "lounge_pdf_text",
    label: "PDF text",
    description: "Extract the text layer of a local PDF in the current project.",
    parameters: Type.Object({
      path: Type.String({ description: "Project-relative path to a .pdf file." }),
    }),
    exposure: "direct",
    async execute(_id, { path }, signal, _onUpdate, context) {
      const text = await extractPdfText(path, { cwd: context.cwd, signal });
      return { content: [{ type: "text", text }], details: {} };
    },
  });
}
