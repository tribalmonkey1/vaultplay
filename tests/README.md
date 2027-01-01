# VaultPlay tests

Use the [development environment](../README.md#run-from-a-checkout) and run
these commands from the repository root.

```sh
python3 tests/run_all.py
python3 tests/run_all.py integration
python3 tests/run_all.py steamdb
python3 tests/run_all.py -v search nas
```

The runner discovers `test_*.py` recursively. A filter matches a feature folder
name or part of a test filename. Multiple filters select the union. Each file
runs in a fresh Python process with Qt offscreen. You can also run an individual
file directly, for example `python3 tests/saves/test_save_profiles.py`. For Qt
tests, use the runner to avoid loading a desktop theme that requires a display.

An empty selection returns a failure. A test fails on a nonzero exit, timeout,
traceback, `FAIL`, `SOME FAILED`, or a positive `ERRORS` or `TOTAL WRONG` count.

## Where tests live

- Feature directories mirror the [source packages](../README.md#find-the-code).
  Put focused checks next to related tests, including tests for their dialogs.
- [ui/](ui/) covers shared widgets, layout, settings and interaction.
  [ui/_bench_harness.py](ui/_bench_harness.py) seeds a temporary library for
  grid tests and can run as a standalone benchmark.
- [integration/](integration/) exercises complete workflows with the real main
  window. [integration/_app_harness.py](integration/_app_harness.py) creates
  a temporary library and fake NAS, blocks web requests and stubs game launches.
- [data/](data/) contains regression snapshots and the sample trailer.
  Only regenerate a snapshot after reviewing an intended behavior change.
- [core/test_app_layout.py](core/test_app_layout.py) checks the source and
  staged AppImage layouts from a separate working directory. It imports each
  module and checks resource paths, icons, version and profile shortcuts.

The rate-limit test starts an HTTP server on `127.0.0.1` and needs permission to
bind a local socket. Trailer tests use libmpv when available and exercise the
external player fallback otherwise.
