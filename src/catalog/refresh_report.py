"""Per-worker metadata outcomes. No persistent personal or provider data."""
from contextvars import ContextVar
from contextlib import contextmanager

_current = ContextVar("metadata_refresh", default=None)


def note(event):
    current = _current.get()
    if current is not None:
        current.add(event)


@contextmanager
def record(results, gid, name):
    events = set()
    token = _current.set(events)
    try:
        yield events
    except Exception:
        events.add("Failed")
        raise
    finally:
        _current.reset(token)
        if results is not None:
            results.append((gid, name, ", ".join(sorted(events)) or "Unmatched"))
