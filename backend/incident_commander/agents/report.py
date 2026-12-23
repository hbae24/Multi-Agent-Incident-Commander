"""Render the final incident report (Markdown). Deterministic: every line comes from state."""
from __future__ import annotations

from ..domain.models import (ActionResult, Evidence, HumanApproval, Hypothesis, Incident, Remediation, RootCause)
from ..domain.taxonomy import HUMAN_LABEL


def render_report(incident: Incident, rc: RootCause, hyps: list[Hypothesis], evidence: list[Evidence],
                  remediation: Remediation | None, approval: HumanApproval | None, results: list[ActionResult],
                  architecture: str, stats: dict) -> str:
    ev = {e.id: e for e in evidence}
    L = [f"# Incident report — {incident.title}", "",
         f"*Reported {incident.reported_at:%Y-%m-%d %H:%M} UTC · severity {incident.severity} · architecture `{architecture}`*", "",
         f"> {incident.description}", "",
         "## Root cause", "",
         f"**{HUMAN_LABEL[rc.category]}** — {rc.root_cause}", "",
         f"- Confidence: **{rc.confidence:.0%}**",
         f"- Affected component: `{rc.affected_service}`"]
    if incident.scenario_id.startswith("capture-"):
        L[3:3] = [f"Evidence source: captured telemetry (capture `{incident.scenario_id}`). No benchmark answer key. Remediation is simulated.", ""]
    if rc.symptom_onset:
        L.append(f"- User-facing symptom began: {rc.symptom_onset:%H:%M} UTC")
    if rc.causal_chain:
        L += ["", "## Causal chain", ""]
        for i, link in enumerate(rc.causal_chain, 1):
            ts = f"{link.timestamp:%H:%M}" if link.timestamp else "--:--"
            L.append(f"{i}. `{ts}` **{link.component}** — {link.description} [{', '.join(link.evidence_ids)}]")
    L += ["", "## Supporting evidence", ""]
    for eid in rc.supporting_evidence[:10]:
        if eid in ev:
            e = ev[eid]
            L.append(f"- [{eid}] *{e.type.value}* via `{e.source}` ({e.timestamp:%H:%M}): {e.content}")
    if rc.symptoms:
        L += ["", "## Downstream symptoms (not root causes)", ""] + [f"- {s}" for s in rc.symptoms]
    if rc.rejected_alternatives:
        L += ["", "## Rejected alternatives", ""]
        for r in rc.rejected_alternatives:
            L.append(f"- **{HUMAN_LABEL[r.category]}** on `{r.component}` — {r.reason}")
    L += ["", "## Remediation", "", f"**Immediate mitigation:** {rc.recommended_mitigation}", "",
          f"**Permanent fix:** {rc.recommended_permanent_fix}", ""]
    if remediation:
        for a in remediation.immediate + remediation.permanent:
            L.append(f"- `{a.id}` {a.title} — risk {a.risk}{', requires approval' if a.requires_approval else ''}")
    if approval:
        L += ["", f"**Approval:** {approval.status}" + (f" by {approval.approver}" if approval.approver else "")
              + (f" — “{approval.comment}”" if approval.comment else "")]
    if results:
        L += ["", "## Actions taken (simulated)", ""] + [f"- `{r.action_id}` {r.status}: {r.output}" for r in results]
    L += ["", "## Investigation statistics", "",
          f"- Tool calls: {stats.get('tool_calls', 0)} · Evidence items: {stats.get('evidence', 0)} · Model calls: {stats.get('model_calls', 0)}",
          f"- Hypotheses considered: {len(hyps)}", ""]
    return "\n".join(L)

