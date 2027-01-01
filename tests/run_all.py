#!/usr/bin/env python3
"""Run VaultPlay's headless test suite.

    python3 tests/run_all.py            # everything
    python3 tests/run_all.py search nas # match test names
    python3 tests/run_all.py tracking   # run a feature folder
    python3 tests/run_all.py -v         # show each test's output

Each test runs in its own process with Qt offscreen. Tests use temporary
libraries and mocked services. The HTTP rate-limit test binds to localhost.
"""
import os, re, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
FAIL_RE = re.compile(r"^(FAIL\b|Traceback \(most recent call last\))"
                     r"|\b(ERRORS|TOTAL WRONG): *[1-9]|SOME FAILED", re.M)

def main(argv):
    verbose = "-v" in argv
    words = [a for a in argv if not a.startswith("-")]
    tests = sorted(p for p in HERE.rglob("test_*.py")
                   if not words or any(w in p.stem or w == p.parent.name for w in words))
    if not tests:
        print("No matching tests found.", file=sys.stderr)
        return 1
    # A desktop theme plugin such as gtk3 can require a display even offscreen.
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_QPA_PLATFORMTHEME="generic",
               PYTHONDONTWRITEBYTECODE="1")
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
        label = str(p.relative_to(HERE).with_suffix(""))
        print(f"{'FAIL' if bad else 'ok  '}  {label:<42} {time.time()-start:5.1f}s", flush=True)
        if bad:
            failed.append(label)
            if rc:
                print(f"      Process exit code {rc}")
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
