"""P5: profiling regression diff.

profile_data.py restates the classification logic inline, so it can drift from
staging.sql. This script re-runs the SAME profiling queries through the staging tables
(`profile_data.py --from-staging`) and compares every section with the saved baseline
profiling_output.txt (produced by the inline logic before staging.sql existed).

Every section must either match exactly or appear in EXPECTED_DIFFS below. The list was
written BEFORE the first run, reasoned from what the R7 override changes: one line
(source_row 222681) moves from raw code M (non-product) to effective code 22502
(merchandise), so its stock code and its is_non_product flag differ. Nothing else may
move. An expected difference that does NOT appear is also a failure (the override would
not be taking effect).

Run after `python pipeline.py`:   python regression_check.py
"""
import difflib
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BASELINE = ROOT / "profiling_output.txt"

EXPECTED_DIFFS = {
    "Q6c": "merchandise in-scope net revenue now includes the corrected line: -38,970.00 in both columns",
    "Q7": "top-10 lines: source_row 222681 now shows its effective code 22502 instead of M",
    "Q7d": "reversal check is keyed on (customer, stock_code): the line moves from (15098, M) to (15098, 22502)",
    "Q8b": "excluded-code table: M loses the corrected line (one line fewer, total_amount +38,970.00)",
    "F1": "top products: 22502 drops from rank 9 (51,041.37) to 12,071.37, so the top-12 list changes",
    "F1b": "counterfactual 'if the reversal were applied' is now double-applied; superseded by the override",
    "F2": "non-product credits over 1,000: M loses the corrected line",
    "F2b": "non-product credits with a customer: the corrected line is no longer listed",
    "F2c": "summary of the same set: one line fewer, total changes by 38,970.00",
    "G1": "side-by-side pair: the cancellation line now shows effective code 22502",
    "G1b": "evidence check: cancel_code is now 22502",
    "G1c": "22502 now holds the override line: lines for customer 15098 on 22502 and lines priced over 600 each +1",
    "G2c": "denominator (merchandise net revenue) is 38,970.00 lower, so the percentage rises slightly",
}


def split_sections(text: str) -> dict[str, str]:
    """'=== Q1  title ===' blocks -> {'Q1': body}. The key is the first word of the title."""
    sections: dict[str, str] = {}
    key = None
    for line in text.splitlines():
        if line.startswith("=== "):
            key = line[4:].split()[0]
            sections[key] = line + "\n"
        elif key is not None:
            sections[key] += line + "\n"
    return {k: v.strip() for k, v in sections.items()}


def main() -> None:
    if not BASELINE.exists():
        sys.exit("profiling_output.txt not found: run `python profile_data.py` first")
    with tempfile.TemporaryDirectory() as d:
        staged = Path(d) / "profiling_output_staging.txt"
        proc = subprocess.run(
            [sys.executable, str(ROOT / "profile_data.py"), "--from-staging", "--out", str(staged)],
            capture_output=True, text=True, check=False)   # returncode is inspected below
        if proc.returncode != 0:
            sys.exit(f"profile_data.py --from-staging failed:\n{proc.stderr[-2000:]}")
        base = split_sections(BASELINE.read_text(encoding="utf-8"))
        new = split_sections(staged.read_text(encoding="utf-8"))

    problems = []
    if set(base) != set(new):
        problems.append(f"section mismatch: only in baseline {sorted(set(base) - set(new))}, "
                        f"only in staging {sorted(set(new) - set(base))}")
    unknown = sorted(set(EXPECTED_DIFFS) - set(base))
    if unknown:
        problems.append(f"EXPECTED_DIFFS names sections that do not exist: {unknown}")

    n_match = n_expected = 0
    for key in base:
        same = base[key] == new.get(key)
        if same and key not in EXPECTED_DIFFS:
            n_match += 1
        elif not same and key in EXPECTED_DIFFS:
            n_expected += 1
            print(f"EXPECTED DIFF  {key}: {EXPECTED_DIFFS[key]}")
            for line in difflib.unified_diff(base[key].splitlines(), new[key].splitlines(),
                                             "baseline", "staging", lineterm="", n=0):
                if not line.startswith(("---", "+++", "@@")):
                    print(f"      {line}")
        elif same:
            problems.append(f"{key}: expected to differ ({EXPECTED_DIFFS[key]}) but is identical")
        else:
            problems.append(f"{key}: UNEXPECTED DIFF\n" + "\n".join(
                f"      {line}" for line in difflib.unified_diff(
                    base[key].splitlines(), new[key].splitlines(),
                    "baseline", "staging", lineterm="", n=0)
                if not line.startswith(("---", "+++", "@@"))))

    print(f"\n{len(base)} sections: {n_match} match exactly, {n_expected} expected differences, "
          f"{len(problems)} problems")
    for p in problems:
        print(f"PROBLEM  {p}")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
