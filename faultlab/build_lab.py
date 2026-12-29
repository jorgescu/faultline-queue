"""Assemble the self-contained offline failure laboratory.

Usage (from the faultline-queue root):
    python -m faultlab.build_lab [--seed 20261206] [--out faultlab/web/lab.standalone.html]

Reads the artifacts produced by `python -m faultlab.run`
(faultlab/results/scenarios.json and counterexamples.json), derives the
interactive dataset via faultlab.interactive, and embeds it — together with
the rendering script — into a single
self-contained HTML file. The output needs no server and no network; open it
directly in a browser.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .interactive import build_html, build_lab

HERE = Path(__file__).resolve().parent
WEB = HERE / "web"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="faultlab.build_lab")
    parser.add_argument("--seed", type=int, default=None,
                        help="regenerate artifacts for this seed first")
    parser.add_argument("--out", type=Path,
                        default=WEB / "lab.standalone.html")
    args = parser.parse_args(argv)

    results = HERE / "results"
    scenarios_path = results / "scenarios.json"
    counter_path = results / "counterexamples.json"
    if not scenarios_path.exists() or not counter_path.exists():
        print("BLOCKED: run `python -m faultlab.run` first to generate artifacts.",
              file=sys.stderr)
        return 2

    scenarios_doc = json.loads(scenarios_path.read_text(encoding="utf-8"))
    counter_doc = json.loads(counter_path.read_text(encoding="utf-8"))
    if args.seed is not None and args.seed != scenarios_doc["seed"]:
        print(f"note: artifacts were generated for seed "
              f"{scenarios_doc['seed']}, not {args.seed}. Regenerate with "
              f"`python -m faultlab.run --seed {args.seed}` if a different seed "
              "is required.", file=sys.stderr)

    lab = build_lab(scenarios_doc, counter_doc)
    template = (WEB / "lab.html").read_text(encoding="utf-8")
    lab_js = (WEB / "lab.js").read_text(encoding="utf-8")
    # The failure laboratory uses native DOM and its own CSS. Do not copy the
    # unrelated legacy LabsUI vendor bundle into this new artifact.
    html = build_html(lab, template)
    # Inject the rendering script before </body> (after the data script).
    html = html.replace("</body>", "<script>\n" + lab_js + "\n</script>\n</body>")

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(html, encoding="utf-8")
    print(f"wrote {args.out} ({len(html)} bytes)")
    print(f"scenarios: {len(lab['scenarios'])} | "
          f"counterexamples: {len(lab['counterexamples'])} | "
          f"execution_mode: {lab['execution_mode']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
