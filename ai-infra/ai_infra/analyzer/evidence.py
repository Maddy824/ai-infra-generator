"""Allowlist the dependency metadata that can leave the analyzer."""

from __future__ import annotations

import re

from ai_infra.analyzer.detectors import go, node, python


def public_dependency_evidence(analysis: dict) -> list[dict[str, str]]:
    """Accept only known detector map entries, not arbitrary manifest strings."""
    records = set()
    for row in analysis.get("dependencies", {}).get("evidence", []):
        if not isinstance(row, dict):
            continue
        file, dep, service = (row.get(key) for key in ("file", "dependency", "service"))
        if not all(isinstance(value, str) for value in (file, dep, service)):
            continue
        allowed = False
        if file in ("requirements.txt", "pyproject.toml"):
            allowed = (
                python._DEP_SERVICE_MAP.get(dep) == service
                or python._SQLALCHEMY_DRIVER_MAP.get(dep) == service
                or (dep == "sqlalchemy" and service in python._SQLALCHEMY_DRIVER_MAP.values())
            )
        elif file == "package.json":
            allowed = node._DEP_SERVICE_MAP.get(dep) == service or any(
                dep == prefix + "*" and service == target for prefix, target in node._DEP_PREFIX_SERVICE
            )
        elif file == "go.mod":
            allowed = any(
                service == target and (
                    dep == prefix + "/*" or re.fullmatch(re.escape(prefix) + r"(?:/v[0-9]{1,3})?", dep)
                )
                for prefix, target in go._DEP_SERVICE_MAP.items()
            )
        if allowed:
            records.add((service, file, dep))
    return [
        {"service": service, "file": file, "dependency": dep}
        for service, file, dep in sorted(records)
    ]
