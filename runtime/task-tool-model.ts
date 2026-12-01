import { createHash } from "node:crypto";
import type { AgentTool, AgentToolParams } from "@earendil-works/pi-agent-core";
import { int, obj, opt, str } from "@earendil-works/pi-schema";
import { TaskError } from "./task-protocol.ts";
import type { TaskToolMethod } from "./task-tool-protocol.ts";
import type { TaskToolService } from "./task-tool-service.ts";

export function taskToolModelTools(service: TaskToolService, taskId: string, assistantId: string) {
  function tool<S extends object>(name: string, description: string, parameters: S, method: TaskToolMethod,
    jsonFields: string[] = []): AgentTool<S, unknown> {
    return {
      name, label: name, description, parameters,
      execute: async (id, args: AgentToolParams<S>, signal) => {
        const params = { ...args as Record<string, unknown> };
        for (const field of jsonFields) {
          try {
            if (typeof params[field] !== "string") throw new Error("Missing JSON text");
            params[field] = JSON.parse(params[field]);
          } catch {
            throw new TaskError(2, `${field} must be valid JSON text`);
          }
        }
        if (method === "tool.invoke") params.requestId = createHash("sha256").update(`${assistantId}:${id}`).digest("hex");
        const result = await service.request(taskId, method, params, { kind: "task-model" }, signal);
        return { content: [{ type: "text", text: JSON.stringify(result) }], details: result };
      },
    };
  }

  return [
    tool("lounge_tool_interface", "Read the generated tool host API and authoring instructions. Give a tool ID and revision to inspect its available capabilities.",
      obj({ toolId: opt(str()), revision: opt(int({ minimum: 1 })) }), "tool.interface"),
    tool("lounge_tool_list", "List the latest revisions of tools created in this task.", obj({}), "tool.list"),
    tool("lounge_tool_show", "Read a task tool's source and interface. Omit revision for the latest definition.",
      obj({ toolId: str(), revision: opt(int({ minimum: 1 })) }), "tool.show"),
    tool("lounge_tool_save", "Save a JavaScript tool and its JSON schemas. For an update, include toolId and baseRevision.",
      obj({ name: str(), description: str(), source: str(), inputSchema: str(), outputSchema: str(),
        toolId: opt(str()), baseRevision: opt(int({ minimum: 1 })) }), "tool.save", ["inputSchema", "outputSchema"]),
    tool("lounge_tool_invoke", "Run an exact task tool revision with JSON-encoded input and return the invocation receipt.",
      obj({ toolId: str(), revision: int({ minimum: 1 }), input: str() }), "tool.invoke", ["input"]),
    tool("lounge_tool_receipt", "Read recent invocation receipts or select one invocation ID.",
      obj({ invocationId: opt(str()) }), "tool.receipt"),
  ];
}
