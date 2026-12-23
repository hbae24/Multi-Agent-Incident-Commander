"""Run the benchmark from the command line.

    python -m incident_commander.evals.cli                       # heuristic reasoner, all architectures
    IC_LLM_MODEL=openai:<model> python -m incident_commander.evals.cli --repeats 3
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from ..config import load_dotenv
from ..llm.client import build_client_from_env
from .benchmark import run_benchmark, to_markdown


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="AI Incident Commander benchmark")
    p.add_argument("--arch", nargs="*", default=["single_agent", "multi_agent", "multi_agent_critic"])
    p.add_argument("--scenario", nargs="*", default=None)
    p.add_argument("--repeats", type=int, default=1)
    p.add_argument("--out", default="evals_results")
    args = p.parse_args(argv)
    load_dotenv()
    client = build_client_from_env()

    def prog(frac, row):
        print(f"[{frac:5.0%}] {row['architecture']:20s} {row['scenario_id']:26s} {'✓' if row['correct'] else '✗'} {row['predicted']}", file=sys.stderr)

    res = run_benchmark(args.arch, args.scenario, client, args.repeats, prog)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    (out / f"benchmark-{stamp}.json").write_text(json.dumps(res, indent=2, default=str))
    md = to_markdown(res)
    (out / f"benchmark-{stamp}.md").write_text(md)
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
