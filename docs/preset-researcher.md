# Researcher Preset

Researcher answers a question from approved evidence and returns cited findings and limitations on stdout. Supply the research question and source requirements, PDFs with a text layer, DOCX notes, or bounded XLSX worksheets, and an optional [primary-source register](../capabilities/source-register/README.md). The macOS route uses an independent Claude Code CLI session. The task approves read and execution of the fixed Toolbox adapters. Claude receives the extracted text and the question through its configured model provider. Use only material approved for that provider.

## Select and run

For each command that produces a Change Plan, review it and run the same command with `--apply DIGEST`. Register the intended research directory and choose the documents separately for each task.

```sh
lounge preset review researcher
lounge preset install researcher --harness claude
lounge project add study --path "$RESEARCH_DIR" --category research-and-work
lounge project grant study --harness claude --operation read --operation shell
lounge door scope study-run --project study --harness claude --role researcher --operation read --operation shell
lounge capability install pdf-text
lounge capability install docx
lounge capability install xlsx
lounge capability use pdf-text --harness claude --task study-run --allow-script --input source.pdf
lounge capability use docx --harness claude --task study-run --allow-script --input brief.docx
lounge capability use xlsx --harness claude --task study-run --allow-script --input data.xlsx
```

The document capabilities need their existing device dependencies. Researcher reads XLSX cells in visible worksheets using the declared ranges. Prepare a smaller workbook if a worksheet exceeds the adapter's 1,000-cell limit. The task accepts up to 12 approved files, 16 MiB each, and 96 KiB of combined extracts.

For externally retrieved sources, authorize retrieval and select the source in your organization's existing browser or repository workflow. Inspect the primary source and keep a reviewed copy in the project. Use a register to record the original HTTPS URL, title, version or date, and SHA-256 of each approved snapshot. `lounge capability install source-register` and `lounge capability use source-register --harness claude --task study-run --input sources.json` prepare the separate register approval.

```sh
lounge preset use researcher --harness claude --task study-run --allow-fallback \
  --capability pdf-text --capability docx --capability xlsx --capability source-register
lounge door launch claude --project study --task study-run --preset researcher --prompt "$QUESTION" --json
lounge status --task study-run --effective --json
```

When retrieval permission or an external source is unavailable, omit the register and select the local evidence available for the task. The receipt and result identify this scope as `local-only`. Wrong hashes, file drift and unsupported citations stop the affected launch. Source retrieval happens outside Lounge, and the task's model session has no browser, shell, or MCP tools. The local document adapters run without network access. A URL and matching archive hash identify the user-approved source record. Reviewers can use the URL and original copy to check the record's authenticity.

The result maps every claim to evidence paths, exact quotes and PDF pages, DOCX block numbers, or XLSX cells. Lounge checks each quote against the cited location and includes the approved digests and any primary-source metadata. Review whether each quote supports the conclusion before relying on it. Save or publish the result through a separate workflow with the relevant write or service approval.

## Restore and share

`lounge preset release study-run` closes the selected environment. `lounge preset restore study-run` checks its exact approved scope and files, then the next launch starts a fresh native session. Release the Toolbox acquisitions separately once they are no longer needed. To share the role, create, save, and export a Home variant, such as `lounge preset create team/research --from researcher` followed by `lounge preset save team/research` and `lounge preset export team/research --output researcher.json`. The recipient imports the variant as inactive and approves their own task, documents and retrieval. The export carries the role, while the task's source documents, register, local grants and native provider state stay local.
