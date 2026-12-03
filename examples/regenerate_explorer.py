"""Produce or verify the self-contained explorer from the bundled example."""

from __future__ import annotations

import argparse
from pathlib import Path

from ai_infra.analyzer.core import inspect_repository
from ai_infra.models.infra_model import InfraModel
from ai_infra.planner.offline import build_offline_model
from ai_infra.report import build_scenario, render_report

HERE = Path(__file__).resolve().parent


def generate() -> str:
    analysis = inspect_repository(HERE / "flask-postgres")
    baseline = build_offline_model(analysis)
    data = baseline.model_dump()
    data["services"][0]["depends_on"] = ["postgres-missing"]
    data["services"][0]["ports"][0]["container"] = 5001
    broken = InfraModel.model_validate(data)
    return render_report([
        build_scenario(baseline, analysis, title="Bundled example", offline=True,
                       note="Offline development plan for the fictional Flask/PostgreSQL example."),
        build_scenario(broken, analysis, title="Broken copy", offline=True,
                       note="Fictional changes: dependency typo and container port changed from 5000 to 5001."),
    ])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    output = HERE / "demo.html"
    report = generate()
    if args.check:
        if output.read_text(encoding="utf-8") != report:
            raise SystemExit("Explorer differs; regenerate with python examples/regenerate_explorer.py.")
        print("Explorer matches.")
    else:
        output.write_text(report, encoding="utf-8")
        print("Wrote examples/demo.html.")


if __name__ == "__main__":
    main()
