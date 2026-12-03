import importlib.util
import json
import re
import socket
from pathlib import Path

from typer.testing import CliRunner

from ai_infra.analyzer.core import inspect_repository
from ai_infra.planner.offline import build_offline_model
from ai_infra.report import build_scenario, render_report
from cli.main import app

ROOT = Path(__file__).resolve().parents[2]


def demo_module():
    spec = importlib.util.spec_from_file_location("demo", ROOT / "examples" / "regenerate_explorer.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_demo_matches_engine_without_network(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("Network access attempted")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    assert demo_module().generate() == (ROOT / "examples" / "demo.html").read_text()


def test_report_is_allowlisted_and_safe(tmp_path):
    (tmp_path / "requirements.txt").write_text("flask\npsycopg2-binary @ https://example.test/private-token\n")
    analysis = inspect_repository(tmp_path)
    model = build_offline_model(analysis)
    data = model.model_dump()
    data["services"][0]["env"]["PASSWORD"] = {"kind": "literal", "value": "</script><script>not-for-export</script>"}
    data["services"][0]["entrypoint"] = "private-command"
    model = type(model).model_validate(data)
    scenario = build_scenario(model, analysis, title="</script><script>test</script>")
    html = render_report([scenario])
    for private in ("private-token", "not-for-export", "private-command"):
        assert private not in html
    payload = re.search(r'<script id="report-data" type="application/json">(.*?)</script>', html, re.S)[1]
    assert json.loads(payload)[0]["title"] == "</script><script>test</script>"
    assert "</script>" not in payload
    assert "innerHTML" not in html
    assert "connect-src 'none'" in html


def test_cli_export_without_state(tmp_path):
    (tmp_path / "requirements.txt").write_text("flask\nredis\n")
    output = tmp_path / "report.html"
    result = CliRunner().invoke(app, ["explore", str(tmp_path), "--offline", "--output", str(output)])
    assert result.exit_code == 0, result.output
    assert output.is_file()
    assert not (tmp_path / ".ai-infra").exists()
    assert "redis" in output.read_text()


def test_evidence_export_checks_allowlist(tmp_path):
    (tmp_path / "requirements.txt").write_text("flask\ncelery\n")
    analysis = inspect_repository(tmp_path)
    analysis["dependencies"]["evidence"].extend([
        {"file": "requirements.txt", "dependency": "not-for-export", "service": "web"},
        {"file": "private-file", "dependency": "redis", "service": "redis"},
    ])
    scenario = build_scenario(build_offline_model(analysis), analysis, title="Example")
    assert scenario["unmodeled"] == [{"file": "requirements.txt", "dependency": "celery", "service": "worker"}]
    assert "not-for-export" not in render_report([scenario])
    assert "private-file" not in render_report([scenario])


def test_demo_contains_no_external_resources_or_network_code():
    from html.parser import HTMLParser

    class Assets(HTMLParser):
        def handle_starttag(self, tag, attrs):
            for name, value in attrs:
                assert name not in {"src", "srcset", "href", "action", "poster"}, (tag, name, value)

    html = (ROOT / "examples" / "demo.html").read_text()
    Assets().feed(html)
    assert "default-src 'none'" in html
    assert "connect-src 'none'" in html
    assert not re.search(r"\b(?:fetch|XMLHttpRequest|WebSocket|EventSource|sendBeacon)\s*\(", html)
    assert "@import" not in html


def test_missing_nodes_have_only_their_own_findings():
    analysis = {"language": "python"}
    model = build_offline_model(analysis)
    data = model.model_dump()
    data["services"][0]["depends_on"] = ["missing-one", "missing-two"]
    scenario = build_scenario(type(model).model_validate(data), analysis, title="Broken")
    for node in scenario["nodes"]:
        if node["type"] == "missing":
            assert len(node["findings"]) == 1
            assert node["name"] in node["findings"][0]["message"]


def test_saved_model_export_preserves_existing_file(tmp_path):
    model = build_offline_model({"language": "python"})
    model.save(tmp_path)
    output = tmp_path / "report.html"
    output.write_text("existing")
    runner = CliRunner()
    result = runner.invoke(app, ["explore", str(tmp_path), "--output", str(output)])
    assert result.exit_code == 1
    assert output.read_text() == "existing"
    output.unlink()
    result = runner.invoke(app, ["explore", str(tmp_path), "--output", str(output)])
    assert result.exit_code == 0
    assert "Saved model settings; origin not verified." in output.read_text()


def test_demo_contains_clean_and_broken_model_results():
    html = (ROOT / "examples" / "demo.html").read_text()
    clean, broken = json.loads(
        re.search(r'<script id="report-data" type="application/json">(.*?)</script>', html, re.S)[1]
    )
    assert (clean["errors"], clean["warnings"]) == (0, 2)
    assert broken["errors"] == 3
    assert any(n["type"] == "missing" for n in broken["nodes"])
    postgres = next(n for n in clean["nodes"] if n["name"] == "postgres")
    assert postgres["evidence"] == [{"file": "requirements.txt", "dependency": "psycopg2-binary"}]
    assert any("planner defaults" in note for note in postgres["assumptions"])
