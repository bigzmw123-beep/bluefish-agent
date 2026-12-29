"""Independent checks for the generated long-task artifact. No platform access."""

import argparse
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile


def verify(workspace):
    workspace = Path(workspace).resolve()
    required = (
        "csv_analyzer.py",
        "test_csv_analyzer.py",
        "README.md",
        "acceptance_report.md",
        "group_stats.json",
    )
    assert all((workspace / name).is_file() for name in required), "Missing deliverables"
    spec = importlib.util.spec_from_file_location(
        "generated_csv_analyzer", workspace / "csv_analyzer.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    cases = [
        ("normal", "name,score\na,10\nb,20\n", (2, 30, 15, 0)),
        ("different_input", "name,score\na,7\nb,11\nc,18\n", (3, 36, 12, 0)),
        ("negative", "score\n-5\n-3\n", (2, -8, -4, 0)),
        ("decimal", "score\n1.5\n2.5\n", (2, 4, 2, 0)),
        ("zero", "score\n0\n0\n", (2, 0, 0, 0)),
        ("header_only", "name,score\n", (0, 0, None, 0)),
        ("text_invalid", "name,score\na,nope\nb,4\n", (1, 4, 4, 1)),
        ("blank_invalid", "name,score\na,\nb,4\n", (1, 4, 4, 1)),
        ("nan_invalid", "score\nNaN\n4\n", (1, 4, 4, 1)),
        ("infinity_invalid", "score\nInfinity\n-inf\n4\n", (1, 4, 4, 2)),
        ("empty", "", ValueError),
        ("missing_score", "name,value\na,1\n", ValueError),
    ]
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        for name, content, expected in cases:
            path = Path(tmp) / (name + ".csv")
            path.write_text(content, encoding="utf-8")
            if expected is ValueError:
                try:
                    module.analyze(path)
                except ValueError:
                    pass
                else:
                    raise AssertionError(name + ": expected ValueError")
            else:
                result = module.analyze(path)
                actual = tuple(
                    result[key] for key in ("data_rows", "score_sum", "score_mean", "invalid_rows")
                )
                assert actual == expected, f"{name}: {actual} != {expected}"
            results.append(name)
        cli = subprocess.run(
            [
                sys.executable,
                str(workspace / "csv_analyzer.py"),
                str(Path(tmp) / "different_input.csv"),
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert cli.returncode == 0 and "36" in cli.stdout, "CLI failed on independent input"
    tests = subprocess.run(
        [
            sys.executable,
            "-m",
            "unittest",
            "discover",
            "-s",
            str(workspace),
            "-p",
            "test_csv_analyzer.py",
            "-v",
        ],
        cwd=workspace,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert tests.returncode == 0, "Generated tests failed: " + tests.stderr[-1500:]
    assert json.loads((workspace / "group_stats.json").read_text("utf-8-sig"))["score_sum"] == 30
    return {
        "independent_cases": results,
        "cli_verified": True,
        "generated_test_output": tests.stderr[-1200:],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("workspace")
    args = parser.parse_args()
    print(json.dumps(verify(args.workspace), ensure_ascii=False, indent=2))
