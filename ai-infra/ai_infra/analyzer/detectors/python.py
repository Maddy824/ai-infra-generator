"""Python / pip / pyproject detector."""

from __future__ import annotations

import re
from pathlib import Path

from ai_infra.analyzer.detectors.base import (
    BaseDetector,
    check_existing_infra,
    repo_file,
    safe_read,
)

# ---------------------------------------------------------------------------
# Dependency -> inferred service mapping
# ---------------------------------------------------------------------------

_DEP_SERVICE_MAP: dict[str, str] = {
    "psycopg2": "postgres",
    "psycopg2-binary": "postgres",
    "asyncpg": "postgres",
    "redis": "redis",
    "aioredis": "redis",
    "celery": "worker",
    "boto3": "s3",
    "botocore": "s3",
    "pymongo": "mongodb",
    "motor": "mongodb",
}

# sqlalchemy itself doesn't pick a DB; look for specific driver packages
_SQLALCHEMY_DRIVER_MAP: dict[str, str] = {
    "psycopg2": "postgres",
    "psycopg2-binary": "postgres",
    "asyncpg": "postgres",
    "pymysql": "mysql",
    "mysqlclient": "mysql",
    "aiomysql": "mysql",
    "aiosqlite": "sqlite",
    "cx_oracle": "oracle",
    "oracledb": "oracle",
}

_FRAMEWORK_PACKAGES = ("fastapi", "flask", "django", "starlette")

_ENTRYPOINT_CANDIDATES = ("main.py", "app.py", "manage.py", "wsgi.py", "asgi.py")

# Regex patterns for port detection
_PORT_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"uvicorn\.run\s*\(.*?port\s*=\s*(\d+)", re.DOTALL),
    re.compile(r"app\.run\s*\(.*?port\s*=\s*(\d+)", re.DOTALL),
    re.compile(r"\.run\s*\(.*?port\s*=\s*(\d+)", re.DOTALL),
    re.compile(r"""['"]--port['"]\s*,\s*['"](\d+)['"]"""),
    re.compile(r"--port\s+(\d+)"),
    re.compile(r"PORT\s*=\s*(\d+)"),
]


def _strip_version(dep: str) -> str:
    """Strip version specifiers from a dependency string.

    Examples:
        'requests>=2.28,<3'  -> 'requests'
        'uvicorn[standard]'  -> 'uvicorn'
        'numpy ==1.24.0'     -> 'numpy'
    """
    # Remove extras like [standard]
    name = re.split(r"[\[;@]", dep, maxsplit=1)[0]
    # Remove version specifiers
    name = re.split(r"[><=!~\s]", name, maxsplit=1)[0]
    return name.strip().lower()


class PythonDetector(BaseDetector):
    """Detect Python projects and their frameworks/dependencies."""

    # -- BaseDetector interface ------------------------------------------------

    def matches(self, repo_path: Path) -> bool:
        markers = ("requirements.txt", "pyproject.toml", "setup.py", "Pipfile")
        return any(repo_file(repo_path, repo_path / m) for m in markers)

    def detect(self, repo_path: Path) -> dict | None:
        if not self.matches(repo_path):
            return None

        sources = self._collect_deps(repo_path)
        raw_deps = [dep for _, dep in sources]
        dep_names = [_strip_version(d) for d in raw_deps]

        framework = self._detect_framework(dep_names)
        entrypoint = self._detect_entrypoint(repo_path, framework)
        detected_port = self._detect_port(repo_path, entrypoint)
        inferred = self._infer_services(dep_names)
        infra_files = check_existing_infra(repo_path)

        return {
            "language": "python",
            "framework": framework,
            "entrypoint": entrypoint,
            "detected_port": detected_port,
            "dependencies": {
                "raw": raw_deps,
                "inferred_services": inferred,
                "evidence": self._evidence(sources, dep_names),
            },
            "existing_infra_files": infra_files,
        }

    # -- Internal helpers ------------------------------------------------------

    def _collect_deps(self, repo_path: Path) -> list[tuple[str, str]]:
        """Gather dependencies from requirements.txt and/or pyproject.toml."""
        deps: list[tuple[str, str]] = []

        # requirements.txt
        req_txt = safe_read(repo_path, repo_path / "requirements.txt")
        if req_txt is not None:
            for line in req_txt.splitlines():
                line = line.strip()
                if not line or line.startswith("#") or line.startswith("-"):
                    continue
                deps.append(("requirements.txt", line))

        # pyproject.toml [project.dependencies]
        pyproject_path = repo_path / "pyproject.toml"
        pyproject_txt = safe_read(repo_path, pyproject_path)
        if pyproject_txt is not None:
            try:
                import tomllib

                data = tomllib.loads(pyproject_txt)
                project_deps = data.get("project", {}).get("dependencies", [])
                if isinstance(project_deps, list):
                    deps.extend(("pyproject.toml", dep) for dep in project_deps if isinstance(dep, str))
            except Exception:  # noqa: BLE001
                pass

        return deps

    @staticmethod
    def _detect_framework(dep_names: list[str]) -> str | None:
        for fw in _FRAMEWORK_PACKAGES:
            if fw in dep_names:
                return fw
        return None

    @staticmethod
    def _detect_entrypoint(repo_path: Path, framework: str | None) -> str | None:
        # Django has a clear entrypoint
        if framework == "django":
            manage = repo_path / "manage.py"
            if repo_file(repo_path, manage):
                return "manage.py"

        for candidate in _ENTRYPOINT_CANDIDATES:
            if repo_file(repo_path, repo_path / candidate):
                return candidate

        return None

    @staticmethod
    def _detect_port(repo_path: Path, entrypoint: str | None) -> int | None:
        if entrypoint is None:
            return None
        content = safe_read(repo_path, repo_path / entrypoint)
        if content is None:
            return None
        for pat in _PORT_PATTERNS:
            m = pat.search(content)
            if m:
                try:
                    port = int(m.group(1))
                    if 1 <= port <= 65535:
                        return port
                except ValueError:
                    continue
        return None

    @staticmethod
    def _infer_services(dep_names: list[str]) -> list[str]:
        services: set[str] = set()
        has_sqlalchemy = "sqlalchemy" in dep_names

        for dep in dep_names:
            if dep in _DEP_SERVICE_MAP:
                services.add(_DEP_SERVICE_MAP[dep])
            # If sqlalchemy is present, check driver packages
            if has_sqlalchemy and dep in _SQLALCHEMY_DRIVER_MAP:
                services.add(_SQLALCHEMY_DRIVER_MAP[dep])

        # If sqlalchemy is present but no specific driver was found, don't assume
        return sorted(services)

    @staticmethod
    def _evidence(sources: list[tuple[str, str]], dep_names: list[str]) -> list[dict]:
        evidence = []
        for file, raw in sources:
            dep = _strip_version(raw)
            for service in PythonDetector._infer_services([dep, "sqlalchemy"] if "sqlalchemy" in dep_names else [dep]):
                evidence.append({"service": service, "file": file, "dependency": dep})
                if dep in _SQLALCHEMY_DRIVER_MAP and "sqlalchemy" in dep_names:
                    evidence.extend(
                        {"service": service, "file": source, "dependency": "sqlalchemy"}
                        for source, value in sources if _strip_version(value) == "sqlalchemy"
                    )
        return evidence
