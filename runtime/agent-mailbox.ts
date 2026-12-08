import { createHash, randomUUID } from "node:crypto";
import type { DatabaseSync } from "node:sqlite";
import { TaskError } from "./task-protocol.ts";

export type AgentKind = "coordinator" | "dispatch" | "terminal" | "task-tool";
export type AgentLifecycleState = "active" | "waiting" | "stopped" | "revoked";
export type MessageKind = "help_request" | "peer_note" | "handoff_notice" | "completion" | "escalation";
export type WakeMode = "queue_only" | "trigger_turn";
export type WaitForState = "peer_reply" | "supervisor_reply" | "user_input";
export type DeliveryState = "pending" | "delivered" | "acknowledged" | "undeliverable" | "fenced";
export type WakePolicy = "queue_only" | "trigger_turn";

export const MAX_CAUSAL_DEPTH = 6;
export const MAX_WINDOW_MESSAGES = 64;
export const MAX_CONSECUTIVE_AUTO_WAKES = 3;

export type AgentIdentity = {
  id: string;
  taskId: string;
  kind: AgentKind;
  harness: string;
  role: string;
  projectId?: string;
  dispatchId?: string;
  fenceEpoch: number;
  capabilities: string[];
  state: AgentLifecycleState;
  updatedAt: number;
};

export type EnvelopePayload = {
  messageId: string;
  fromAgentId: string;
  fromEpoch: number;
  toAgentId: string;
  kind: MessageKind;
  artifactRefs: string[];
  body: string;
};

export type AgentMessageRecord = {
  id: string;
  taskId: string;
  idempotencyKey: string;
  fromAgentId: string;
  fromEpoch: number;
  toAgentId: string;
  kind: MessageKind;
  wakeMode: WakeMode;
  waitFor?: WaitForState;
  artifactRefs: string[];
  replyToMessageId?: string;
  correlationId: string;
  createdAt: number;
  body: string;
};

export type DeliveryRecord = {
  messageId: string;
  taskId: string;
  recipientAgentId: string;
  state: DeliveryState;
  readTs?: number;
  ackTs?: number;
  diagnostic?: string;
};

export type InboxEntry = {
  message: AgentMessageRecord;
  delivery: DeliveryRecord;
  envelopeRaw: string;
};

export type WakeDecision = {
  wakeAllowed: boolean;
  effectiveWakeMode: WakeMode;
  reason: string;
  policy: WakePolicy;
};

/** Escape `<` / `>` inside body and wrap with Paseo-style trailing UTF-8 byte-length trailer. */
export function encodeLoungeMessageEnvelope(input: EnvelopePayload): string {
  const escapedBody = String(input.body).replace(/</g, "&lt;").replace(/>/g, "&gt;");
  const payload = JSON.stringify({
    messageId: input.messageId,
    fromAgentId: input.fromAgentId,
    fromEpoch: input.fromEpoch,
    toAgentId: input.toAgentId,
    kind: input.kind,
    artifactRefs: input.artifactRefs,
    body: escapedBody,
  });
  const byteLen = Buffer.byteLength(payload, "utf8");
  return `${payload}\n<lounge-message length="${byteLen}"/>`;
}

/** Verify trailing UTF-8 byte-length frame and decode body without trusting raw body markup. */
export function parseLoungeMessageEnvelope(raw: string): EnvelopePayload {
  const match = raw.match(/\n<lounge-message length="(\d+)"\/>$/);
  if (!match || match.index === undefined) {
    throw new TaskError(4, "Agent message envelope is missing trailing byte-length frame");
  }
  const expectedLen = Number(match[1]);
  const bodyPart = raw.slice(0, match.index);
  const actualLen = Buffer.byteLength(bodyPart, "utf8");
  if (actualLen !== expectedLen) {
    throw new TaskError(4, `Agent message envelope byte-length mismatch (${actualLen} != ${expectedLen})`);
  }
  const parsed = JSON.parse(bodyPart) as EnvelopePayload;
  return {
    ...parsed,
    body: String(parsed.body).replace(/&lt;/g, "<").replace(/&gt;/g, ">"),
  };
}

/** Redact common bearer tokens, API keys, and credential URL userinfo before storing diagnostics. */
export function maskSecrets(input: string): string {
  return String(input)
    .replace(/\b(sk-[A-Za-z0-9_-]{8,})\b/g, "[REDACTED_KEY]")
    .replace(/\b(AIza[0-9A-Za-z_-]{16,})\b/g, "[REDACTED_KEY]")
    .replace(/\b(AKIA[0-9A-Z]{16})\b/g, "[REDACTED_KEY]")
    .replace(/\b(gh[pousr]_[A-Za-z0-9_]{16,})\b/g, "[REDACTED_KEY]")
    .replace(/Bearer\s+[A-Za-z0-9._~+/-]{8,}/gi, "Bearer [REDACTED_TOKEN]")
    .replace(/(https?:\/\/)([^:@/\s]+):([^@/\s]+)@/gi, "$1[REDACTED]:[REDACTED]@");
}

/** Mask secrets and enforce a bounded diagnostic character ceiling before persisting or replying. */
export function boundDiagnostic(input: string, maxChars = 2_048): string {
  const masked = maskSecrets(input);
  if (masked.length <= maxChars) return masked;
  const keep = Math.max(0, maxChars - 16);
  return `${masked.slice(0, keep)}... [truncated]`;
}

type MailboxOptions = {
  db: DatabaseSync;
  transaction: <T>(run: () => T) => T;
  recoveredAfterRestart: boolean;
  verifyArtifactRef?: (taskId: string, ref: string, projectId?: string) => boolean;
  onMailboxEvent?: (taskId: string, event: { category: string; eventType: string; correlationId?: string; payload: unknown }) => void;
};

export class AgentMailboxStore {
  readonly #db: DatabaseSync;
  readonly #transaction: <T>(run: () => T) => T;
  readonly #recoveredAfterRestart: boolean;
  readonly #verifyArtifactRef?: (taskId: string, ref: string, projectId?: string) => boolean;
  readonly #onMailboxEvent?: MailboxOptions["onMailboxEvent"];

  constructor(options: MailboxOptions) {
    this.#db = options.db;
    this.#transaction = options.transaction;
    this.#recoveredAfterRestart = options.recoveredAfterRestart;
    this.#verifyArtifactRef = options.verifyArtifactRef;
    this.#onMailboxEvent = options.onMailboxEvent;
  }

  registerIdentity(identity: Omit<AgentIdentity, "updatedAt">): AgentIdentity {
    return this.#transaction(() => {
      const updatedAt = Date.now();
      const record: AgentIdentity = { ...identity, updatedAt };
      this.#db.prepare(`
        INSERT INTO agent_identity(
          id, task_id, kind, harness, role, project_id, dispatch_id, fence_epoch, capabilities_json, state, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
          kind = excluded.kind, harness = excluded.harness, role = excluded.role,
          project_id = excluded.project_id, dispatch_id = excluded.dispatch_id,
          fence_epoch = MAX(agent_identity.fence_epoch, excluded.fence_epoch),
          capabilities_json = excluded.capabilities_json, state = excluded.state, updated_at = excluded.updated_at
      `).run(
        record.id, record.taskId, record.kind, record.harness, record.role,
        record.projectId ?? null, record.dispatchId ?? null, record.fenceEpoch,
        JSON.stringify(record.capabilities), record.state, updatedAt,
      );
      return record;
    });
  }

  discoverIdentities(taskId: string, scopeProjectId?: string): AgentIdentity[] {
    const rows = this.#db.prepare(`
      SELECT id, task_id, kind, harness, role, project_id, dispatch_id, fence_epoch, capabilities_json, state, updated_at
      FROM agent_identity WHERE task_id = ? ORDER BY updated_at DESC
    `).all(taskId) as Array<{
      id: string; task_id: string; kind: AgentKind; harness: string; role: string;
      project_id: string | null; dispatch_id: string | null; fence_epoch: number;
      capabilities_json: string; state: AgentLifecycleState; updated_at: number;
    }>;
    return rows
      .filter((row) => !scopeProjectId || !row.project_id || row.project_id === scopeProjectId)
      .map((row) => ({
        id: row.id,
        taskId: row.task_id,
        kind: row.kind,
        harness: row.harness,
        role: row.role,
        ...(row.project_id ? { projectId: row.project_id } : {}),
        ...(row.dispatch_id ? { dispatchId: row.dispatch_id } : {}),
        fenceEpoch: row.fence_epoch,
        capabilities: JSON.parse(row.capabilities_json) as string[],
        state: row.state,
        updatedAt: row.updated_at,
      }));
  }

  getIdentity(taskId: string, id: string): AgentIdentity | undefined {
    return this.discoverIdentities(taskId).find((item) => item.id === id);
  }

  /** Advance recipient epoch and fence any unacknowledged deliveries belonging to older epochs. */
  fenceAgentEpoch(taskId: string, agentId: string, nextEpoch: number): void {
    this.#transaction(() => {
      this.#db.prepare("UPDATE agent_identity SET fence_epoch = ?, updated_at = ? WHERE task_id = ? AND id = ?")
        .run(nextEpoch, Date.now(), taskId, agentId);
      this.#db.prepare(`
        UPDATE message_delivery SET state = 'fenced', diagnostic = 'Recipient execution epoch advanced'
        WHERE task_id = ? AND recipient_agent_id = ? AND state IN ('pending', 'delivered')
      `).run(taskId, agentId);
    });
  }

  wakePolicy(taskId: string): { policy: WakePolicy; stopped: boolean; consecutiveAutoWakes: number; recoveredAfterRestart: boolean } {
    const row = this.#db.prepare(
      "SELECT policy, stopped_flag, consecutive_auto_wakes FROM task_wake_policy WHERE task_id = ?",
    ).get(taskId) as { policy: WakePolicy; stopped_flag: number; consecutive_auto_wakes: number } | undefined;
    return {
      policy: row?.policy ?? "queue_only",
      stopped: Boolean(row?.stopped_flag),
      consecutiveAutoWakes: row?.consecutive_auto_wakes ?? 0,
      recoveredAfterRestart: this.#recoveredAfterRestart,
    };
  }

  setWakePolicy(taskId: string, policy: WakePolicy): { policy: WakePolicy } {
    this.#transaction(() => {
      this.#db.prepare(`
        INSERT INTO task_wake_policy(task_id, policy, stopped_flag, consecutive_auto_wakes, updated_at)
        VALUES (?, ?, 0, 0, ?)
        ON CONFLICT(task_id) DO UPDATE SET policy = excluded.policy, updated_at = excluded.updated_at
      `).run(taskId, policy, Date.now());
    });
    return { policy };
  }

  markStopped(taskId: string, stopped = true): void {
    this.#transaction(() => {
      this.#db.prepare(`
        INSERT INTO task_wake_policy(task_id, policy, stopped_flag, consecutive_auto_wakes, updated_at)
        VALUES (?, 'queue_only', ?, 0, ?)
        ON CONFLICT(task_id) DO UPDATE SET stopped_flag = excluded.stopped_flag, updated_at = excluded.updated_at
      `).run(taskId, stopped ? 1 : 0, Date.now());
    });
  }

  recordUserTurnAccepted(taskId: string): void {
    this.#transaction(() => {
      this.#db.prepare(`
        INSERT INTO task_wake_policy(task_id, policy, stopped_flag, consecutive_auto_wakes, updated_at)
        VALUES (?, 'queue_only', 0, 0, ?)
        ON CONFLICT(task_id) DO UPDATE SET stopped_flag = 0, consecutive_auto_wakes = 0, updated_at = excluded.updated_at
      `).run(taskId, Date.now());
    });
  }

  evaluateWake(taskId: string, requestedWakeMode: WakeMode, coordinatorBusy: boolean): WakeDecision {
    const state = this.wakePolicy(taskId);
    if (requestedWakeMode === "queue_only") {
      return { wakeAllowed: false, effectiveWakeMode: "queue_only", reason: "sender-requested-queue-only", policy: state.policy };
    }
    if (state.policy === "queue_only") {
      return { wakeAllowed: false, effectiveWakeMode: "queue_only", reason: "owner-06-default-queue-only", policy: state.policy };
    }
    if (state.stopped) {
      return { wakeAllowed: false, effectiveWakeMode: "queue_only", reason: "adr-0003-explicit-stop-blocks-auto-wake", policy: state.policy };
    }
    if (state.recoveredAfterRestart) {
      return { wakeAllowed: false, effectiveWakeMode: "queue_only", reason: "adr-0003-restart-blocks-auto-wake", policy: state.policy };
    }
    if (coordinatorBusy) {
      return { wakeAllowed: false, effectiveWakeMode: "queue_only", reason: "coordinator-busy-queued-to-inbox", policy: state.policy };
    }
    if (state.consecutiveAutoWakes >= MAX_CONSECUTIVE_AUTO_WAKES) {
      return { wakeAllowed: false, effectiveWakeMode: "queue_only", reason: "consecutive-auto-wake-budget-exhausted", policy: state.policy };
    }
    this.#db.prepare(
      "UPDATE task_wake_policy SET consecutive_auto_wakes = consecutive_auto_wakes + 1, updated_at = ? WHERE task_id = ?",
    ).run(Date.now(), taskId);
    return { wakeAllowed: true, effectiveWakeMode: "trigger_turn", reason: "opt-in-idle-wake-allowed", policy: state.policy };
  }

  sendMessage(input: {
    taskId: string;
    idempotencyKey: string;
    fromAgentId: string;
    fromEpoch?: number;
    toAgentId: string;
    kind: MessageKind;
    body: string;
    artifactRefs?: readonly string[];
    wakeMode?: WakeMode;
    waitFor?: WaitForState;
    replyToMessageId?: string;
    correlationId?: string;
    scopeProjectId?: string;
    coordinatorBusy?: boolean;
  }): { message: AgentMessageRecord; delivery: DeliveryRecord; wakeDecision: WakeDecision; replayed: boolean } {
    if (input.fromAgentId === input.toAgentId) {
      throw new TaskError(4, "Agent cannot send a message to itself");
    }
    const artifactRefs = [...(input.artifactRefs ?? [])];
    const requestedWakeMode: WakeMode = input.wakeMode ?? "queue_only";
    const fromEpoch = input.fromEpoch ?? 1;
    const payloadHash = createHash("sha256").update(JSON.stringify({
      fromAgentId: input.fromAgentId,
      fromEpoch,
      toAgentId: input.toAgentId,
      kind: input.kind,
      body: input.body,
      artifactRefs,
      replyToMessageId: input.replyToMessageId ?? null,
    })).digest("hex");

    return this.#transaction(() => {
      const existing = this.#db.prepare(`
        SELECT m.id, m.task_id, m.idempotency_key, m.from_agent_id, m.from_epoch, m.to_agent_id, m.kind,
          m.wake_mode, m.wait_for, m.envelope_raw, m.payload_hash, m.artifact_refs_json,
          m.reply_to_message_id, m.correlation_id, m.created_at,
          d.state AS d_state, d.read_ts, d.ack_ts, d.diagnostic
        FROM agent_message m
        JOIN message_delivery d ON d.message_id = m.id AND d.recipient_agent_id = m.to_agent_id
        WHERE m.task_id = ? AND m.idempotency_key = ?
      `).get(input.taskId, input.idempotencyKey) as {
        id: string; task_id: string; idempotency_key: string; from_agent_id: string; from_epoch: number;
        to_agent_id: string; kind: MessageKind; wake_mode: WakeMode; wait_for: WaitForState | null;
        envelope_raw: string; payload_hash: string; artifact_refs_json: string; reply_to_message_id: string | null;
        correlation_id: string; created_at: number;
        d_state: DeliveryState; read_ts: number | null; ack_ts: number | null; diagnostic: string | null;
      } | undefined;

      if (existing) {
        if (existing.payload_hash !== payloadHash) {
          throw new TaskError(4, `Conflicting message payload for idempotencyKey ${input.idempotencyKey}`);
        }
        const parsed = parseLoungeMessageEnvelope(existing.envelope_raw);
        const message: AgentMessageRecord = {
          id: existing.id, taskId: existing.task_id, idempotencyKey: existing.idempotency_key,
          fromAgentId: existing.from_agent_id, fromEpoch: existing.from_epoch, toAgentId: existing.to_agent_id,
          kind: existing.kind, wakeMode: existing.wake_mode,
          ...(existing.wait_for && { waitFor: existing.wait_for }),
          artifactRefs: JSON.parse(existing.artifact_refs_json) as string[],
          ...(existing.reply_to_message_id && { replyToMessageId: existing.reply_to_message_id }),
          correlationId: existing.correlation_id, createdAt: existing.created_at, body: parsed.body,
        };
        const delivery: DeliveryRecord = {
          messageId: existing.id, taskId: existing.task_id, recipientAgentId: existing.to_agent_id,
          state: existing.d_state,
          ...(existing.read_ts !== null && { readTs: existing.read_ts }),
          ...(existing.ack_ts !== null && { ackTs: existing.ack_ts }),
          ...(existing.diagnostic && { diagnostic: existing.diagnostic }),
        };
        const policyState = this.wakePolicy(input.taskId);
        return {
          message,
          delivery,
          wakeDecision: { wakeAllowed: false, effectiveWakeMode: existing.wake_mode, reason: "idempotent-replay", policy: policyState.policy },
          replayed: true,
        };
      }

      // Causal loop & task message window guard
      const windowRow = this.#db.prepare("SELECT count(*) AS cnt FROM agent_message WHERE task_id = ?").get(input.taskId) as { cnt: number };
      if (windowRow.cnt >= MAX_WINDOW_MESSAGES) {
        throw new TaskError(4, `Agent mailbox window limit (${MAX_WINDOW_MESSAGES}) reached for task ${input.taskId}`);
      }
      if (input.replyToMessageId) {
        let cursor: string | null | undefined = input.replyToMessageId;
        let depth = 1;
        while (cursor) {
          const parent = this.#db.prepare(
            "SELECT reply_to_message_id FROM agent_message WHERE task_id = ? AND id = ?",
          ).get(input.taskId, cursor) as { reply_to_message_id: string | null } | undefined;
          if (!parent) throw new TaskError(3, `Unknown replyToMessageId: ${cursor}`);
          depth += 1;
          if (depth > MAX_CAUSAL_DEPTH) {
            throw new TaskError(4, `Agent message causal depth exceeded limit (${MAX_CAUSAL_DEPTH})`);
          }
          cursor = parent.reply_to_message_id;
        }
      }

      // Verify optional artifact references against caller scope & task state
      for (const ref of artifactRefs) {
        if (this.#verifyArtifactRef && !this.#verifyArtifactRef(input.taskId, ref, input.scopeProjectId)) {
          throw new TaskError(4, `Referenced artifact is missing or outside authorized scope: ${ref}`);
        }
      }

      // Verify recipient identity & dynamic messaging capability
      const recipient = this.getIdentity(input.taskId, input.toAgentId);
      if (input.scopeProjectId && recipient?.projectId && recipient.projectId !== input.scopeProjectId) {
        throw new TaskError(4, `Recipient agent ${input.toAgentId} is outside authorized repository scope`);
      }

      let deliveryState: DeliveryState = "pending";
      let diagnostic: string | undefined;
      if (!recipient) {
        deliveryState = "undeliverable";
        diagnostic = `Recipient identity ${input.toAgentId} is not registered in this task`;
      } else if (recipient.state === "revoked") {
        deliveryState = "fenced";
        diagnostic = `Recipient identity ${input.toAgentId} was revoked`;
      } else if (recipient.kind !== "coordinator" && !recipient.capabilities.includes("dynamic_messaging") && recipient.harness === "codex") {
        deliveryState = "undeliverable";
        diagnostic = `Harness ${recipient.harness} lacks dynamic messaging tool support; coordinator must mediate`;
      }

      const wakeDecision = deliveryState === "pending"
        ? this.evaluateWake(input.taskId, requestedWakeMode, input.coordinatorBusy ?? false)
        : {
          wakeAllowed: false,
          effectiveWakeMode: "queue_only" as WakeMode,
          reason: diagnostic ?? "delivery-blocked",
          policy: this.wakePolicy(input.taskId).policy,
        };

      const messageId = randomUUID();
      const correlationId = input.correlationId ?? messageId;
      const createdAt = Date.now();
      const envelopeRaw = encodeLoungeMessageEnvelope({
        messageId,
        fromAgentId: input.fromAgentId,
        fromEpoch,
        toAgentId: input.toAgentId,
        kind: input.kind,
        artifactRefs,
        body: maskSecrets(input.body),
      });

      this.#db.prepare(`
        INSERT INTO agent_message(
          id, task_id, idempotency_key, from_agent_id, from_epoch, to_agent_id, kind,
          wake_mode, wait_for, envelope_raw, payload_hash, artifact_refs_json,
          reply_to_message_id, correlation_id, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
      `).run(
        messageId, input.taskId, input.idempotencyKey, input.fromAgentId, fromEpoch, input.toAgentId,
        input.kind, wakeDecision.effectiveWakeMode, input.waitFor ?? null, envelopeRaw, payloadHash,
        JSON.stringify(artifactRefs), input.replyToMessageId ?? null, correlationId, createdAt,
      );

      this.#db.prepare(`
        INSERT INTO message_delivery(message_id, task_id, recipient_agent_id, state, read_ts, ack_ts, diagnostic)
        VALUES (?, ?, ?, ?, NULL, NULL, ?)
      `).run(messageId, input.taskId, input.toAgentId, deliveryState, diagnostic ? maskSecrets(diagnostic) : null);

      const message: AgentMessageRecord = {
        id: messageId, taskId: input.taskId, idempotencyKey: input.idempotencyKey,
        fromAgentId: input.fromAgentId, fromEpoch, toAgentId: input.toAgentId, kind: input.kind,
        wakeMode: wakeDecision.effectiveWakeMode,
        ...(input.waitFor && { waitFor: input.waitFor }),
        artifactRefs,
        ...(input.replyToMessageId && { replyToMessageId: input.replyToMessageId }),
        correlationId, createdAt, body: maskSecrets(input.body),
      };
      const delivery: DeliveryRecord = {
        messageId, taskId: input.taskId, recipientAgentId: input.toAgentId, state: deliveryState,
        ...(diagnostic && { diagnostic: maskSecrets(diagnostic) }),
      };

      this.#onMailboxEvent?.(input.taskId, {
        category: "mailbox",
        eventType: "agent.message.sent",
        correlationId,
        payload: { messageId, fromAgentId: input.fromAgentId, toAgentId: input.toAgentId, deliveryState, wakeDecision },
      });

      return { message, delivery, wakeDecision, replayed: false };
    });
  }

  /** Non-destructive inbox read: marks read_ts and transitions pending -> delivered without removing messages. */
  readInbox(taskId: string, recipientAgentId: string, options: {
    includeAcknowledged?: boolean;
    limit?: number;
  } = {}): InboxEntry[] {
    const includeAcked = options.includeAcknowledged ?? false;
    const limit = Math.max(1, Math.min(50, options.limit ?? 20));
    return this.#transaction(() => {
      const states = includeAcked
        ? "('pending', 'delivered', 'acknowledged', 'undeliverable', 'fenced')"
        : "('pending', 'delivered')";
      const rows = this.#db.prepare(`
        SELECT m.id, m.task_id, m.idempotency_key, m.from_agent_id, m.from_epoch, m.to_agent_id, m.kind,
          m.wake_mode, m.wait_for, m.envelope_raw, m.artifact_refs_json, m.reply_to_message_id,
          m.correlation_id, m.created_at,
          d.state AS d_state, d.read_ts, d.ack_ts, d.diagnostic
        FROM message_delivery d
        JOIN agent_message m ON m.id = d.message_id
        WHERE d.task_id = ? AND d.recipient_agent_id = ? AND d.state IN ${states}
        ORDER BY m.created_at ASC
        LIMIT ?
      `).all(taskId, recipientAgentId, limit) as Array<{
        id: string; task_id: string; idempotency_key: string; from_agent_id: string; from_epoch: number;
        to_agent_id: string; kind: MessageKind; wake_mode: WakeMode; wait_for: WaitForState | null;
        envelope_raw: string; artifact_refs_json: string; reply_to_message_id: string | null;
        correlation_id: string; created_at: number;
        d_state: DeliveryState; read_ts: number | null; ack_ts: number | null; diagnostic: string | null;
      }>;

      const now = Date.now();
      return rows.map((row) => {
        let state = row.d_state;
        let readTs = row.read_ts ?? undefined;
        if (row.d_state === "pending") {
          state = "delivered";
          readTs = now;
          this.#db.prepare(`
            UPDATE message_delivery SET state = 'delivered', read_ts = COALESCE(read_ts, ?)
            WHERE message_id = ? AND recipient_agent_id = ?
          `).run(now, row.id, recipientAgentId);
        }
        const parsed = parseLoungeMessageEnvelope(row.envelope_raw);
        return {
          message: {
            id: row.id, taskId: row.task_id, idempotencyKey: row.idempotency_key,
            fromAgentId: row.from_agent_id, fromEpoch: row.from_epoch, toAgentId: row.to_agent_id,
            kind: row.kind, wakeMode: row.wake_mode,
            ...(row.wait_for && { waitFor: row.wait_for }),
            artifactRefs: JSON.parse(row.artifact_refs_json) as string[],
            ...(row.reply_to_message_id && { replyToMessageId: row.reply_to_message_id }),
            correlationId: row.correlation_id, createdAt: row.created_at, body: parsed.body,
          },
          delivery: {
            messageId: row.id, taskId: row.task_id, recipientAgentId, state,
            ...(readTs !== undefined && { readTs }),
            ...(row.ack_ts !== null && { ackTs: row.ack_ts }),
            ...(row.diagnostic && { diagnostic: row.diagnostic }),
          },
          envelopeRaw: row.envelope_raw,
        };
      });
    });
  }

  /** Acknowledge processed message explicitly (`delivered | pending -> acknowledged`, stamps `ack_ts`). */
  ackMessage(taskId: string, recipientAgentId: string, messageId: string): DeliveryRecord {
    return this.#transaction(() => {
      const row = this.#db.prepare(`
        SELECT state, read_ts, ack_ts, diagnostic FROM message_delivery
        WHERE task_id = ? AND recipient_agent_id = ? AND message_id = ?
      `).get(taskId, recipientAgentId, messageId) as {
        state: DeliveryState; read_ts: number | null; ack_ts: number | null; diagnostic: string | null;
      } | undefined;
      if (!row) throw new TaskError(3, `Unknown mailbox delivery for message ${messageId}`);
      if (row.state === "fenced" || row.state === "undeliverable") {
        throw new TaskError(4, `Cannot acknowledge ${row.state} message ${messageId}`);
      }
      const now = Date.now();
      const readTs = row.read_ts ?? now;
      const ackTs = row.ack_ts ?? now;
      if (row.state !== "acknowledged") {
        this.#db.prepare(`
          UPDATE message_delivery SET state = 'acknowledged', read_ts = COALESCE(read_ts, ?), ack_ts = ?
          WHERE task_id = ? AND recipient_agent_id = ? AND message_id = ?
        `).run(readTs, ackTs, taskId, recipientAgentId, messageId);
      }
      return {
        messageId,
        taskId,
        recipientAgentId,
        state: "acknowledged",
        readTs,
        ackTs,
        ...(row.diagnostic && { diagnostic: row.diagnostic }),
      };
    });
  }
}
