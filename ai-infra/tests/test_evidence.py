from ai_infra.analyzer.core import analyze
from ai_infra.planner.offline import build_offline_model


def test_python_evidence_keeps_manifest_and_not_raw_values(tmp_path):
    (tmp_path / "requirements.txt").write_text("flask\npsycopg2-binary @ https://example.test/private-token\nsqlalchemy\n")
    (tmp_path / "pyproject.toml").write_text('[project]\ndependencies = ["pymysql>=1", "redis>=4"]\n')
    analysis = analyze(tmp_path)
    evidence = analysis["dependencies"]["evidence"]
    assert {"service": "postgres", "file": "requirements.txt", "dependency": "psycopg2-binary"} in evidence
    assert {"service": "mysql", "file": "pyproject.toml", "dependency": "pymysql"} in evidence
    assert {"service": "mysql", "file": "requirements.txt", "dependency": "sqlalchemy"} in evidence
    assert "private-token" not in str(evidence)
    assert {s.name for s in build_offline_model(analysis).services} == {"web", "postgres", "mysql", "redis"}


def test_node_and_go_evidence(tmp_path):
    (tmp_path / "package.json").write_text('{"dependencies":{"pg":"private-version","@aws-sdk/client-s3":"1"}}')
    (tmp_path / "go.mod").write_text("module example.test/private\ngo 1.23\nrequire github.com/redis/go-redis/v9 v9.0.0\n")
    evidence = analyze(tmp_path)["dependencies"]["evidence"]
    assert {"service": "postgres", "file": "package.json", "dependency": "pg"} in evidence
    assert {"service": "redis", "file": "go.mod", "dependency": "github.com/redis/go-redis/v9"} in evidence
    assert "private" not in str(evidence)
