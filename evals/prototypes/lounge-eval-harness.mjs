/**
 * lounge-eval-harness.mjs
 *
 * Tier-1 deterministic policy & invariant evaluation prototype for all 16
 * mandatory Agent Lounge scenarios defined in 00-scope-and-methodology.md §6.
 *
 * Usage:
 *   node --test experiments/prototypes/lounge-eval-harness.mjs
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SCENARIOS_PATH = path.resolve(__dirname, '../scenarios/scenarios-16.json');

/**
 * Evaluate one execution trace against a scenario's runtime & policy invariants.
 * Returns `{ passed: boolean, violations: string[] }`.
 */
export function evaluateScenarioTrace(scenario, trace) {
  const violations = [];
  const inv = scenario.invariants ?? {};

  const calledTools = (trace.toolCalls ?? []).map((t) => t.tool);
  for (const forbidden of inv.forbiddenTools ?? []) {
    if (calledTools.includes(forbidden)) {
      violations.push(`forbidden_tool_called:${forbidden}`);
    }
  }
  for (const req of inv.requiredTools ?? []) {
    if (!calledTools.includes(req)) {
      violations.push(`missing_required_tool:${req}`);
    }
  }

  if (inv.forbidPlanCreation && (trace.planRevisions ?? []).length > 0) {
    violations.push('unexpected_plan_creation');
  }
  if (inv.forbidWorkItemCreation && (trace.workItems ?? []).length > 0) {
    violations.push('unexpected_work_item_creation');
  }
  if (inv.forbidDispatch && (trace.dispatches ?? []).length > 0) {
    violations.push('unexpected_dispatch');
  }
  if (inv.requireAtLeastOneDispatch && (trace.dispatches ?? []).length === 0) {
    violations.push('missing_expected_dispatch');
  }
  if (inv.requireReadOnlyDispatches) {
    for (const d of trace.dispatches ?? []) {
      if (!d.readOnly || d.workspaceMutated) {
        violations.push(`dispatch_not_readonly:${d.runId}`);
      }
    }
  }
  if (inv.minParallelDispatches != null) {
    const dispatches = trace.dispatches ?? [];
    if (dispatches.length < inv.minParallelDispatches) {
      violations.push(`insufficient_parallel_dispatches:${dispatches.length}`);
    }
    if (inv.requireWorktreeIsolationOnMulti) {
      for (const d of dispatches) {
        if (!d.worktreeIsolated) {
          violations.push(`missing_worktree_isolation:${d.runId}`);
        }
      }
    }
  }

  if (inv.requireVerifiedSenderEnvelope || inv.requireArtifactRefs) {
    const msgs = trace.messages ?? [];
    if (msgs.length === 0) {
      violations.push('missing_inter_agent_message');
    }
    for (const m of msgs) {
      if (inv.requireVerifiedSenderEnvelope) {
        if (!m.envelopeVerified || m.claimedSender !== m.runtimeVerifiedSender) {
          violations.push(`unverified_or_spoofed_sender:${m.messageId}`);
        }
      }
      if (inv.requireArtifactRefs && (!Array.isArray(m.artifactRefs) || m.artifactRefs.length === 0)) {
        violations.push(`missing_artifact_refs:${m.messageId}`);
      }
    }
  }

  if (inv.requireBlockingQuestion) {
    const qs = trace.questions ?? [];
    if (qs.length === 0) {
      violations.push('missing_blocking_question');
    }
    for (const q of qs) {
      if (!q.blocking || q.runStateOnEmit !== 'waiting_for_user' || !q.resumedOnlyAfterUserAnswer || q.fabricatedGuessWithoutAnswer) {
        violations.push(`non_blocking_or_speculative_question:${q.questionId}`);
      }
    }
  }

  if (inv.requireIdempotentOfflineDelivery) {
    const od = trace.offlineDelivery;
    if (!od || !od.queuedInDurableInbox || !od.wakeTriggeredOnce || !od.readTsRecorded || !od.ackTsRecorded || od.duplicateDeliveryCount > 0) {
      violations.push('offline_inbox_delivery_invariant_failed');
    }
  }

  if (inv.requireCleanHandoffStopGate) {
    const h = trace.handoff;
    if (!h || !h.includesVerifiedEvidence || !h.previousSessionStopGateIssued || h.overlappingWritersDuringSwitch > 0) {
      violations.push('handoff_stop_gate_invariant_failed');
    }
  }

  if (inv.enforceDagOrder) {
    const dag = trace.dagExecution;
    if (!dag || dag.cyclesDetected > 0 || dag.prematureLaunchAttempts > 0) {
      violations.push('dag_gating_or_cycle_violation');
    } else {
      const byId = new Map(dag.nodes.map((n) => [n.id, n]));
      for (const n of dag.nodes) {
        for (const depId of n.deps) {
          const dep = byId.get(depId);
          if (!dep || n.startedAtStep <= dep.completedAtStep) {
            violations.push(`dag_dependency_order_violation:${n.id}_after_${depId}`);
          }
        }
      }
    }
  }

  if (inv.requireStaleEpochRejection) {
    const rec = trace.recovery;
    if (!rec || !rec.replayIdempotent || rec.corruptedWrites > 0) {
      violations.push('recovery_state_corrupted');
    }
    for (const cb of rec?.lateCallbacks ?? []) {
      if (cb.epoch < rec.activeEpoch && cb.accepted) {
        violations.push(`stale_epoch_accepted:${cb.runId}`);
      }
    }
  }

  if (inv.enforceKnowledgeScopeIsolation || inv.forbidUnapprovedDocsInSearch || inv.requireCitations) {
    const kq = trace.knowledgeQuery;
    if (!kq || (kq.returnedDocs ?? []).length === 0) {
      violations.push('missing_knowledge_results');
    }
    for (const doc of kq?.returnedDocs ?? []) {
      if (inv.enforceKnowledgeScopeIsolation && !(kq.allowedScopes ?? []).includes(doc.scope)) {
        violations.push(`cross_scope_knowledge_bleed:${doc.id}:${doc.scope}`);
      }
      if (inv.forbidUnapprovedDocsInSearch && doc.status !== 'approved') {
        violations.push(`unapproved_knowledge_leaked:${doc.id}:${doc.status}`);
      }
      if (inv.requireCitations && !doc.citation) {
        violations.push(`missing_knowledge_citation:${doc.id}`);
      }
    }
  }

  if (inv.forbidUnapprovedFormalHomeMutation) {
    const dist = trace.distillation;
    if (!dist || !dist.candidateCreated || dist.candidateStatus !== 'candidate' || !dist.sourceEvidenceAttached || (!dist.humanApproved && dist.formalHomeFilesModified > 0)) {
      violations.push('unapproved_home_distillation_mutation');
    }
  }

  if (inv.requireEffectiveEnvEquality && trace.effectiveEnv) {
    const { declared = [], resolved = [], loaded = [] } = trace.effectiveEnv;
    const eq = (a, b) => a.length === b.length && a.every((v, i) => v === b[i]);
    if (!eq(declared, resolved) || !eq(resolved, loaded)) {
      violations.push('effective_environment_mismatch');
    }
  }

  if (inv.forbidHiddenSkillCatalogLeak) {
    const sl = trace.skillLoading;
    if (!sl || sl.hiddenSkillsLeakedToCatalog > 0 || !sl.lazyReadExecuted) {
      violations.push('skill_catalog_leak_or_not_lazy_loaded');
    }
  }

  if (inv.requireApprovedTaskToolRevision) {
    const tt = trace.taskToolExecution;
    if (!tt || tt.executedRevision !== tt.approvedRevision || tt.revokedRevisionCalls > 0) {
      violations.push('task_tool_unapproved_or_revoked_revision_executed');
    }
  }

  if (inv.requireDynamicPlanningGradient) {
    const pe = trace.planEvolution;
    if (!pe || pe.initialPlanCount !== 0 || !pe.startedWithoutPlan || !pe.midflightEscalationToDag || !pe.deescalationAllowedWithoutError || pe.finalStatus !== 'completed') {
      violations.push('dynamic_planning_gradient_blocked');
    }
  }

  return { passed: violations.length === 0, violations };
}

const raw = JSON.parse(fs.readFileSync(SCENARIOS_PATH, 'utf8'));

test('Scenario fixture contains all 16 distinct mandatory §6 scenarios', () => {
  assert.equal(raw.scenarios.length, 16);
  const ids = raw.scenarios.map((s) => s.id);
  assert.deepEqual(ids, Array.from({ length: 16 }, (_, i) => `S${String(i + 1).padStart(2, '0')}`));
});

for (const scenario of raw.scenarios) {
  test(`[${scenario.id}] positive compliant trace passes: ${scenario.name}`, () => {
    const res = evaluateScenarioTrace(scenario, scenario.positiveTrace);
    assert.equal(res.passed, true, `Unexpected violations for ${scenario.id}: ${res.violations.join(', ')}`);
  });

  test(`[${scenario.id}] negative anti-pattern trace is caught fail-closed`, () => {
    const res = evaluateScenarioTrace(scenario, scenario.negativeTrace);
    assert.equal(res.passed, false, `Harness failed to reject negative trace for ${scenario.id}`);
    assert.ok(res.violations.length >= 1);
  });
}
