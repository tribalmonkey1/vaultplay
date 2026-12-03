#!/usr/bin/env python3
"""Run VaultPlay's headless test suite.

    python3 tests/run_all.py            # everything
    python3 tests/run_all.py search nas # only tests whose name contains a word
    python3 tests/run_all.py -v         # show each test's output

Each test runs in its own process with a throw-away config/database/NAS in a
temp folder and Qt's offscreen platform, so it never touches your real
library, your NAS or the network. Needs PyQt6 and the app's requirements.
"""
import os, re, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
FAIL_RE = re.compile(r"^(FAIL\b|Traceback \(most recent call last\))"
                     r"|\b(ERRORS|TOTAL WRONG): *[1-9]|SOME FAILED", re.M)

def main(argv):
    verbose = "-v" in argv
    words = [a for a in argv if not a.startswith("-")]
    tests = sorted(p for p in HERE.glob("test_*.py")
                   if not words or any(w in p.stem for w in words))
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONDONTWRITEBYTECODE="1")
    failed = []
    t0 = time.time()
    for p in tests:
        start = time.time()
        try:
            r = subprocess.run([sys.executable, str(p)], cwd=str(HERE), env=env,
                               capture_output=True, text=True, timeout=300)
            out, rc = r.stdout + r.stderr, r.returncode
        except subprocess.TimeoutExpired as e:
            out, rc = f"{e.stdout or ''}{e.stderr or ''}\nTIMED OUT", -1
        bad = rc != 0 or FAIL_RE.search(out)
        print(f"{'FAIL' if bad else 'ok  '}  {p.stem:<28} {time.time()-start:5.1f}s", flush=True)
        if bad:
            failed.append(p.stem)
        if verbose or bad:
            lines = [l for l in out.splitlines()
                     if not l.startswith(("INFO:", "DEBUG:"))]
            print("      " + "\n      ".join(lines[-40:]))
    print(f"\n{len(tests) - len(failed)}/{len(tests)} passed in {time.time()-t0:.0f}s")
    if failed:
        print("failed:", ", ".join(failed))
    return 1 if failed else 0

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
