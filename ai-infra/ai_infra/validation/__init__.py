"""Read-only consistency checks for the infrastructure model and generator rules."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from ai_infra.generator.generator import _env_refs
from ai_infra.models.infra_model import InfraModel

STATIC_NOTICE = "Static checks are not a deployment test."


@dataclass(frozen=True)
class Finding:
    code: str
    severity: str
    service: str
    field: str
    message: str
    related_service: str | None = None


def check_model(model: InfraModel) -> list[Finding]:
    """Check model relationships and known Compose/Kubernetes rendering rules.

    Do not inspect host environment values, read secret files or run containers.
    External values are warnings; internally unresolvable references are errors.
    """
    findings: list[Finding] = []

    def add(
        code: str, service: str, field: str, message: str, severity: str = "error",
        related_service: str | None = None,
    ) -> None:
        findings.append(Finding(code, severity, service, field, message, related_service))

    by_name = {s.name: s for s in model.services}
    graph = {s.name: set(s.depends_on) & by_name.keys() for s in model.services}
    bindings: dict[tuple[int, str], str] = {}
    refs = {kind: set(_env_refs(model, (kind,)).values()) for kind in ("ref", "secret")}
    compose_refs = set(_env_refs(model, ("ref", "secret")).values())
    for svc in model.services:
        name = svc.name
        if sum(s.name == name for s in model.services) > 1:
            add("SERVICE_DEFINITION", name, "name", "Service names must be unique; rendered resources would overlap.")
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,62}", name) or name.endswith("-"):
            add("SERVICE_DEFINITION", name, "name", "Use a lowercase DNS service name for Compose and Kubernetes.")
        if not svc.image.strip():
            add("SERVICE_DEFINITION", name, "image", "An image must not be blank.")
        if len(set(svc.depends_on)) != len(svc.depends_on):
            add("SERVICE_DEFINITION", name, "depends_on", "Dependency entries must be unique.")
        if len({v.mount_path for v in svc.volumes}) != len(svc.volumes) or len({v.name for v in svc.volumes}) != len(svc.volumes):
            add("SERVICE_DEFINITION", name, "volumes", "Volume names and mount paths must be unique within a service.")

        for dep in sorted(set(svc.depends_on)):
            if dep not in by_name:
                add("DEPENDENCY_MISSING", name, "depends_on", f"Dependency {dep} is not defined; Kubernetes would omit its wait.", related_service=dep)
            elif not by_name[dep].ports:
                add("PORT_MISMATCH", name, "depends_on", f"Dependency {dep} has no port; Kubernetes would omit its wait.", "warning")
            elif by_name[dep].ports[0].protocol != "TCP":
                add("PORT_MISMATCH", name, "depends_on", f"Dependency {dep} starts with a UDP port but the generated wait uses TCP.")

        # Reachability back to the start marks every member of a cycle,
        # not downstream services that merely depend on a cycle.
        pending = list(graph[name])
        seen: set[str] = set()
        while pending:
            dep = pending.pop()
            if dep == name:
                add("DEPENDENCY_CYCLE", name, "depends_on", "Dependency path returns to this service.")
                break
            if dep not in seen:
                seen.add(dep)
                pending.extend(graph[dep] - seen)

        container_ports: set[tuple[int, str]] = set()
        for port in svc.ports:
            pair = (port.container, port.protocol)
            if pair in container_ports:
                add("SERVICE_DEFINITION", name, "ports", "Duplicate container port/protocol mapping.")
            container_ports.add(pair)
            if port.host_ip and port.host is None:
                add("SERVICE_DEFINITION", name, "ports", "A host binding address requires a published host port.")
            if port.host is not None:
                binding = (port.host, port.protocol)
                if binding in bindings:
                    other = bindings[binding]
                    add("PORT_CLASH", name, "ports", f"Host port {port.host}/{port.protocol} is also published by {other}.")
                    add("PORT_CLASH", other, "ports", f"Host port {port.host}/{port.protocol} is also published by {name}.")
                bindings[binding] = name

        tcp_ports = {p.container for p in svc.ports if p.protocol == "TCP"}
        port_env = svc.env.get("PORT")
        if port_env and port_env.kind == "literal":
            if not port_env.value.isascii() or not port_env.value.isdecimal() or not any(str(p) == port_env.value for p in tcp_ports):
                add("PORT_MISMATCH", name, "env.PORT", "Literal PORT does not match any declared TCP container port.")
        command_port = re.search(r"--port(?:=|\s+)(\d+)\b", svc.entrypoint or "")
        if command_port and not any(str(p) == command_port[1] for p in tcp_ports):
            add("PORT_MISMATCH", name, "entrypoint", "Explicit --port does not match any declared TCP container port.")
        for key, env in sorted(svc.env.items()):
            field = f"env.{key}"
            if env.kind == "literal":
                # Compose interpolates simple variable references even inside
                # quoted literals, whereas Kubernetes preserves the literal.
                # Ignore escaped dollars and complex/default expressions.
                unescaped = env.value.replace("$$", "")
                interpolated = re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)", unescaped)
                if any((braced or bare) not in compose_refs for braced, bare in interpolated):
                    add("ENV_REFERENCE", name, field, "Literal contains a Compose variable without a generated environment placeholder.")
                elif interpolated:
                    add("ENV_PLACEHOLDER", name, field, "Compose interpolates this literal but Kubernetes preserves it; review the intended value.", "warning")
                # Only check explicit URLs naming a modeled service. External
                # endpoints and arbitrary application configuration are unknown.
                if key.endswith("_URL"):
                    try:
                        url = urlsplit(env.value)
                        target, port = url.hostname, url.port
                    except ValueError:
                        continue
                    if target in by_name and port is not None and not any(
                        p.container == port and p.protocol == "TCP" for p in by_name[target].ports
                    ):
                        add("PORT_MISMATCH", name, field, f"URL port does not match a TCP container port of {target}.")
                continue
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", env.ref):
                add("ENV_REFERENCE", name, field, "Reference is not a valid Compose variable name.")
            elif env.ref not in refs[env.kind] or env.ref not in compose_refs:
                add("ENV_REFERENCE", name, field, "Reference would be omitted from generated Kubernetes keys or Compose environment placeholders.")
            else:
                add("ENV_PLACEHOLDER", name, field, "Generated reference requires an external value; not verified.", "warning")

    return sorted(set(findings), key=lambda f: (f.severity, f.service, f.code, f.field, f.message, f.related_service or ""))
