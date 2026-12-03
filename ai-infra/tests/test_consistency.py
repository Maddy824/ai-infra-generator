from pathlib import Path

import pytest
from typer.testing import CliRunner

from ai_infra.models.infra_model import InfraModel
from ai_infra.planner.offline import build_offline_model
from ai_infra.validation import check_model
from cli.main import app


def model():
    return build_offline_model({
        "language": "python", "framework": "flask",
        "dependencies": {"inferred_services": ["postgres"]},
    })


def changed(**updates):
    data = model().model_dump()
    data["services"][0].update(updates)
    return InfraModel.model_validate(data)


def codes(m):
    return {f.code for f in check_model(m) if f.severity == "error"}


@pytest.mark.parametrize(("updates", "expected"), [
    ({"depends_on": ["missing"]}, "DEPENDENCY_MISSING"),
    ({"depends_on": ["web"]}, "DEPENDENCY_CYCLE"),
    ({"ports": [{"container": 1234, "host": 5000}]}, "PORT_MISMATCH"),
    ({"ports": [{"container": 5000, "host": 5000}, {"container": 6000, "host": 5000}]}, "PORT_CLASH"),
    ({"env": {"TOKEN": {"kind": "secret", "ref": ""}}}, "ENV_REFERENCE"),
    ({"name": "postgres"}, "SERVICE_DEFINITION"),
])
def test_errors(updates, expected):
    assert expected in codes(changed(**updates))


def test_reference_overwritten_by_generator():
    data = model().model_dump()
    for svc, ref in zip(data["services"], ["FIRST", "SECOND"], strict=True):
        svc["env"]["SHARED"] = {"kind": "secret", "ref": ref}
    assert "ENV_REFERENCE" in codes(InfraModel.model_validate(data))


def test_clean_plan_and_placeholders():
    findings = check_model(model())
    assert not codes(model())
    assert any(f.code == "ENV_PLACEHOLDER" and f.severity == "warning" for f in findings)


def test_cli_exit(tmp_path: Path):
    model().save(tmp_path)
    runner = CliRunner()
    result = runner.invoke(app, ["check", str(tmp_path)])
    assert result.exit_code == 0
    assert "not a deployment test" in result.output
    changed(depends_on=["missing"]).save(tmp_path)
    result = runner.invoke(app, ["check", str(tmp_path)])
    assert result.exit_code == 1
    assert "DEPENDENCY_MISSING" in result.output


def test_reference_collision_across_kinds():
    data = model().model_dump()
    data["services"][0]["env"]["SHARED"] = {"kind": "ref", "ref": "FIRST"}
    data["services"][1]["env"]["SHARED"] = {"kind": "secret", "ref": "SECOND"}
    assert "ENV_REFERENCE" in codes(InfraModel.model_validate(data))


def test_cycle_marks_members_not_dependents():
    data = model().model_dump()
    data["services"][1]["depends_on"] = ["web"]
    data["services"].append({
        "name": "worker", "type": "worker", "image": "python:3.11-slim",
        "depends_on": ["web"],
    })
    findings = check_model(InfraModel.model_validate(data))
    assert {f.service for f in findings if f.code == "DEPENDENCY_CYCLE"} == {"web", "postgres"}


def test_protocol_and_cross_service_port_checks():
    data = model().model_dump()
    data["services"][0]["env"]["DATABASE_URL"] = {
        "kind": "literal", "value": "postgres://postgres:9999/app",
    }
    data["services"][1]["ports"] = [{"container": 5432, "host": 5000, "protocol": "UDP"}]
    findings = check_model(InfraModel.model_validate(data))
    assert {"env.DATABASE_URL", "depends_on"} <= {f.field for f in findings if f.code == "PORT_MISMATCH"}
    assert not any(f.code == "PORT_CLASH" for f in findings)


def test_missing_reference_matches_rendered_keys(tmp_path):
    import yaml

    from ai_infra.generator.generator import Generator

    data = model().model_dump()
    data["services"][0]["env"]["SHARED"] = {"kind": "secret", "ref": "OMITTED"}
    data["services"][1]["env"]["SHARED"] = {"kind": "secret", "ref": "RETAINED"}
    broken = InfraModel.model_validate(data)
    outputs = Generator(tmp_path)._render(broken, "k8s")
    secret = yaml.safe_load(outputs[tmp_path / "k8s/secret.yaml"])
    assert "OMITTED" not in secret["stringData"]
    assert any(f.code == "ENV_REFERENCE" and f.service == "web" for f in check_model(broken))


def test_unresolved_literal_compose_reference():
    data = model().model_dump()
    data["services"][0]["env"].update({
        "UNRESOLVED": {"kind": "literal", "value": "${MISSING}"},
        "ESCAPED": {"kind": "literal", "value": "$${ESCAPED}"},
        "DEFAULTED": {"kind": "literal", "value": "${OTHER:-fallback}"},
    })
    unresolved = [f.field for f in check_model(InfraModel.model_validate(data)) if f.code == "ENV_REFERENCE"]
    assert unresolved == ["env.UNRESOLVED"]
