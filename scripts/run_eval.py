"""Run the extraction eval.

  python scripts/run_eval.py            # calls Claude (needs `ant auth login` or ANTHROPIC_API_KEY)
  python scripts/run_eval.py --offline  # uses the labelled fixtures; checks the harness, not the model
"""
import argparse
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from intake.evals import run_eval  # noqa: E402
from intake.extractor import ClaudeExtractor, FixtureExtractor  # noqa: E402
from intake.validation import MasterData  # noqa: E402

SAMPLE_TODAY = date(2026, 10, 12)   # the sample invoices are dated around this day


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--offline", action="store_true", help="use labelled fixtures instead of Claude")
    args = parser.parse_args()

    labels_path = ROOT / "samples" / "labels.json"
    extractor = FixtureExtractor(labels_path) if args.offline else ClaudeExtractor()
    report = run_eval(extractor, ROOT / "samples" / "invoices", json.loads(labels_path.read_text()),
                      MasterData.load(ROOT / "data"), SAMPLE_TODAY)
    summary = report.summary()
    print(json.dumps(summary, indent=2))
    out = ROOT / "eval_results"
    out.mkdir(exist_ok=True)
    (out / ("offline.json" if args.offline else "claude.json")).write_text(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
