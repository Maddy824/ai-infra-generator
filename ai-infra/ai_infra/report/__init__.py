"""Metadata-only, offline topology report."""

from __future__ import annotations

import json
import re
from dataclasses import asdict
from pathlib import Path

from ai_infra.analyzer.evidence import public_dependency_evidence
from ai_infra.models.infra_model import InfraModel
from ai_infra.planner.offline import build_offline_model
from ai_infra.validation import check_model

_TEMPLATE = Path(__file__).with_name("explorer.html")


def build_scenario(
    model: InfraModel, analysis: dict, *, title: str, offline: bool = False, note: str = "",
) -> dict:
    """Select report fields explicitly; never serialize the model or analysis wholesale."""
    nodes: list[dict] = []
    edges: list[dict] = []
    ids: dict[str, str] = {}
    findings = check_model(model)

    def label(name: str) -> str:
        return name if re.fullmatch(r"[a-z][a-z0-9-]{0,62}", name) else "(invalid service name)"

    def node_findings(name: str, *, missing: str | None = None) -> list[dict]:
        rows = []
        for finding in findings:
            if finding.service != name or (missing is not None and finding.related_service != missing):
                continue
            row = asdict(finding)
            row.pop("related_service")
            row["service"] = label(name)
            # Do not export arbitrary malformed identifiers in diagnostics.
            for svc in model.services:
                for identifier in [svc.name, *svc.depends_on]:
                    if identifier and label(identifier) != identifier:
                        row["message"] = row["message"].replace(identifier, label(identifier))
            if row["field"].startswith("env.") and not re.fullmatch(r"env\.[A-Za-z_][A-Za-z0-9_]*", row["field"]):
                row["field"] = "env.(invalid name)"
            rows.append(row)
        return rows

    evidence = public_dependency_evidence(analysis)
    defaults = {svc.name: svc for svc in build_offline_model(analysis).services} if offline else {}
    for index, svc in enumerate(model.services):
        node_id = f"node-{index}"
        ids.setdefault(svc.name, node_id)
        facts = [
            {"file": row["file"], "dependency": row["dependency"]}
            for row in evidence if row["service"] == svc.name
        ]
        assumptions = []
        if offline and svc.name in defaults:
            baseline = defaults[svc.name]
            if svc.name == "web":
                detected = analysis.get("detected_port")
                if svc.ports != baseline.ports:
                    assumptions.append("Port mapping differs from the original offline plan.")
                elif isinstance(detected, int) and any(p.container == detected for p in svc.ports):
                    assumptions.append("Container port: detected numeric port in source or Dockerfile.")
                else:
                    assumptions.append("Container port: planner default.")
                assumptions.append("Application startup command, host binding and sizing are planner choices.")
            else:
                assumptions.append("Container port, volume and sizing are planner defaults; not detected runtime settings.")
            if svc.image == baseline.image:
                assumptions.append(f"Planner image choice: {baseline.image}.")
            if svc.depends_on != baseline.depends_on:
                assumptions.append("Dependency list differs from the original offline plan.")
            assumptions.append("Environment configuration is proposed by the planner, not read from live secrets.")
        else:
            assumptions.append("Saved model settings; origin not verified. Evidence is from the current source analysis.")
        nodes.append({
            "id": node_id, "name": label(svc.name), "type": svc.type,
            "ports": [{"container": p.container, "host": p.host, "protocol": p.protocol,
                       "binding": "loopback" if p.host_ip else "all interfaces"} for p in svc.ports],
            "replicas": svc.sizing.replicas,
            "evidence": facts, "assumptions": assumptions,
            "findings": node_findings(svc.name),
        })

    for index, svc in enumerate(model.services):
        for dep in dict.fromkeys(svc.depends_on):
            if dep not in ids:
                ids[dep] = f"node-{len(nodes)}"
                nodes.append({
                    "id": ids[dep], "name": label(dep), "type": "missing", "ports": [], "replicas": None,
                    "evidence": [
                        {"file": row["file"], "dependency": row["dependency"]}
                        for row in evidence if row["service"] == dep
                    ],
                    "assumptions": ["No service with this name exists in the model."],
                    "findings": [
                        row for source in sorted({s.name for s in model.services})
                        for row in node_findings(source, missing=dep)
                        if row["code"] == "DEPENDENCY_MISSING"
                    ],
                })
            edges.append({"from": f"node-{index}", "to": ids[dep]})

    inferred = sorted({row["service"] for row in evidence})
    unmodeled = [name for name in inferred if name not in {s.name for s in model.services}]
    return {
        "title": title, "note": note, "nodes": nodes, "edges": edges,
        "unmodeled": [row for row in evidence if row["service"] in unmodeled],
        "errors": sum(f.severity == "error" for f in findings),
        "warnings": sum(f.severity == "warning" for f in findings),
    }


def render_report(scenarios: list[dict]) -> str:
    # JSON is embedded in a script data block; escape HTML delimiters even
    # when they occur in JSON strings. The browser uses only textContent.
    payload = json.dumps(scenarios, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    payload = payload.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    return _TEMPLATE.read_text(encoding="utf-8").replace("REPORT_DATA_PLACEHOLDER", payload)
