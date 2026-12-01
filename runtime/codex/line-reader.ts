// Adapted from Paseo, Copyright (c) 2025-present Mohamed Boudra.
// SPDX-License-Identifier: Apache-2.0
// Source: packages/server/src/server/agent/providers/jsonl-frame-decoder.ts
// Commit: 8be985cb27b6a787e2945df1476c0ed2a22b9a02. Retains the byte-level reader with strip-compatible constructor fields.
// Enough of an oversized line to read which response it was, e.g. `{"id":12,"result":`.
const OVERSIZED_LINE_HEAD_BYTES = 64;

export class ProviderStreamLimitError extends Error {
  readonly code = "PROVIDER_STREAM_LINE_TOO_LARGE";

  readonly limitBytes: number;
  readonly lineHead: string;
  constructor(limitBytes: number, lineHead = "") {
    super(
      `Provider stdout line exceeds ${limitBytes} bytes. Start a new thread or reduce the provider response size.`,
    );
    this.name = "ProviderStreamLimitError";
    this.limitBytes = limitBytes;
    this.lineHead = lineHead;
  }
}

function readLineHead(parts: Buffer[]): string {
  const head: Buffer[] = [];
  let bytes = 0;
  for (const part of parts) {
    if (bytes >= OVERSIZED_LINE_HEAD_BYTES) break;
    head.push(part.subarray(0, OVERSIZED_LINE_HEAD_BYTES - bytes));
    bytes += head[head.length - 1].byteLength;
  }
  return Buffer.concat(head).toString("utf8");
}

/**
 * Admits raw UTF-8 bytes before retaining, decoding or joining a complete line.
 * An oversized line is reported with its head and skipped up to its newline;
 * the owner closes the reader if the stream cannot continue without it.
 */
export class ProviderLineReader {
  private parts: Buffer[] = [];
  private bytes = 0;
  private skippingOversizedLine = false;
  private stopped = false;

  private readonly limitBytes: number;
  private readonly onLine: (line: string) => void;
  private readonly onLimit: (error: ProviderStreamLimitError) => void;
  constructor(limitBytes: number, onLine: (line: string) => void, onLimit: (error: ProviderStreamLimitError) => void) {
    this.limitBytes = limitBytes;
    this.onLine = onLine;
    this.onLimit = onLimit;
  }

  write(chunk: Buffer | string): void {
    if (this.stopped) return;
    const buffer = typeof chunk === "string" ? Buffer.from(chunk, "utf8") : chunk;
    let start = 0;
    while (start < buffer.byteLength && !this.stopped) {
      const newline = buffer.indexOf(10, start);
      const end = newline === -1 ? buffer.byteLength : newline;
      if (this.skippingOversizedLine) {
        if (newline === -1) return;
        this.skippingOversizedLine = false;
        start = newline + 1;
        continue;
      }
      const length = end - start;
      if (length > this.limitBytes - this.bytes) {
        const head = readLineHead([...this.parts, buffer.subarray(start, end)]);
        this.parts = [];
        this.bytes = 0;
        this.skippingOversizedLine = true;
        this.onLimit(new ProviderStreamLimitError(this.limitBytes, head));
        continue;
      }
      if (length) this.parts.push(buffer.subarray(start, end));
      this.bytes += length;
      if (newline === -1) return;
      const line = Buffer.concat(this.parts, this.bytes).toString("utf8");
      this.parts = [];
      this.bytes = 0;
      this.onLine(line.endsWith("\r") ? line.slice(0, -1) : line);
      start = newline + 1;
    }
  }

  close(): void {
    this.stopped = true;
    this.parts = [];
    this.bytes = 0;
  }
}
