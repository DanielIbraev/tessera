"""Check two evaluation results files agree: CI uses it to show docs/results is current.

    python scripts/same_results.py /tmp/eval/results.json docs/results/results.json

Counts and text must match exactly. Other numbers may differ in the last few digits,
because floating-point math differs slightly between machines (Linux in CI, a Mac
here); anything beyond that is printed and fails.
"""

import json
import math
import sys


def differences(a, b, path="", rel=1e-6, abs_tol=1e-9):
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                yield f"{path}.{k}: only in {'second' if k not in a else 'first'} file"
            else:
                yield from differences(a[k], b[k], f"{path}.{k}", rel, abs_tol)
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            yield f"{path}: {len(a)} items vs {len(b)}"
        for i, (x, y) in enumerate(zip(a, b)):
            yield from differences(x, y, f"{path}[{i}]", rel, abs_tol)
    elif isinstance(a, float) or isinstance(b, float):
        if not (isinstance(a, (int, float)) and isinstance(b, (int, float))
                and math.isclose(a, b, rel_tol=rel, abs_tol=abs_tol)):
            yield f"{path}: {a} vs {b}"
    elif a != b:
        yield f"{path}: {a!r} vs {b!r}"


def main(argv=None):
    first, second = (json.load(open(p)) for p in (argv or sys.argv[1:]))
    diffs = list(differences(first, second))
    for d in diffs[:50]:
        print(d)
    print("same results" if not diffs else f"{len(diffs)} differences")
    return 1 if diffs else 0


if __name__ == "__main__":
    sys.exit(main())
