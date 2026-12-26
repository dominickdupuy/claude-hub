"""CI only: the hub's test suite in one job. The files are shared out over 12 bundles, and 3 of them run
side by side, each in a pytest process of its own (most of the time the tests wait, for a process or a port).
Up to 3 bundles that fail run once more with nothing beside them, and that result counts: some tests measure time.
The guard's tests (test_ops_duet_guard.py) are not in here, see guard-tests.yml.

    python .github/tests/hub-tests.py [more words for pytest]
"""
import re
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BUNDLES, SIDE_BY_SIDE, MINUTES = 12, 3, 6
ELSEWHERE = {"test_ops_duet_guard.py"}
NO_TESTS = 5                                    # pytest's exit code when the files hold none
say = threading.Lock()


def run(what: str, names: list[str]) -> int:
    began = time.time()
    with tempfile.TemporaryFile() as log:
        p = subprocess.Popen([sys.executable, "-m", "pytest", "-q", "-rfEs", "--tb=short", "--durations=3",
                              "-o", "faulthandler_timeout=240", *sys.argv[1:], *names],
                             cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        try:
            code = p.wait(MINUTES * 60)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
            code = "none after %d minutes" % MINUTES
        log.seek(0)
        text = log.read().decode("utf-8", "replace")
    with say:
        print("\n===== %s: exit code %s, %d s: %s" % (what, code, time.time() - began, " ".join(names)))
        print(text, flush=True)
    passed.append(sum(int(n) for n in re.findall(r"(\d+) passed", text)))
    return 0 if code == NO_TESTS else code


# One test checks that nothing in hub/ changes, __pycache__ included, while others import from it: compile it first.
subprocess.run([sys.executable, "-m", "compileall", "-q", "hub"], cwd=ROOT, stdin=subprocess.DEVNULL, check=True)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
files = sorted((ROOT / "tests").glob("test_*.py"), key=lambda f: (-f.stat().st_size, f.name))
names = ["tests/" + f.name for f in files if f.name not in ELSEWHERE]
bundles = {"bundle %d" % (n + 1): names[n::BUNDLES] for n in range(BUNDLES)}
passed: list[int] = []
began = time.time()
with ThreadPoolExecutor(SIDE_BY_SIDE) as pool:
    codes = dict(zip(bundles, pool.map(run, bundles, bundles.values())))
again = [b for b, code in codes.items() if code]
total = sum(passed)
bad = again if len(again) > 3 else [b for b in again if run(b + " again, alone", bundles[b])]
for b in again:
    if b not in bad:
        print("::warning title=hub tests::%s failed beside others and passed alone" % b)
print("\n%d files, %d tests passed at first, %d s. Failed at first: %s. Failed: %s."
      % (len(names), total, time.time() - began, ", ".join(again) or "none", ", ".join(bad) or "none"))
sys.exit(1 if bad or not total else 0)
