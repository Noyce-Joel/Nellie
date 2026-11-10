"""Run Nellie's checks with nothing installed: /usr/bin/python3 -I tests/run.py [unit | e2e | <test file>...]

A check is a test_* function in tests/unit/ or tests/e2e/. Files run in name order, checks in the order they are
written, and the run stops at the first failure. pytest runs the same files (conftest.py does what this does first).
"""

import glob
import importlib.util
import os
import sys
import tempfile
import time

TESTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(TESTS), "nellie"))  # the plugin folder: `import nellie` is the package
os.environ["CLAUDE_CONFIG_DIR"] = tempfile.mkdtemp()  # call_claude never reads your own settings.json here


def files(args):
    out = []
    for a in args or ["unit", "e2e"]:
        out += sorted(glob.glob(os.path.join(TESTS, a, "test_*.py"))) if a in ("unit", "e2e") else [os.path.abspath(a)]
    return out


def main(args):
    total = 0
    for path in files(args):
        sys.path.insert(0, os.path.dirname(path))  # its folder's shared helpers (support.py, harness.py)
        name = os.path.splitext(os.path.basename(path))[0]
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        checks = [f for k, f in vars(mod).items() if k.startswith("test_") and getattr(f, "__module__", "") == name]
        start = time.time()
        for check in checks:
            check()
        total += len(checks)
        print(f"ok: {len(checks):3} checks  {os.path.relpath(path, TESTS)}  {time.time() - start:.1f} s", flush=True)
    print(f"ok: {total} checks")


if __name__ == "__main__":
    main(sys.argv[1:])
