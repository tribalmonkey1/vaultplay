"""
request_pacing.py — keep version-tracking requests polite to each website.

Two pieces:

  wait_turn(url)   called right before every tracker page or SteamDB feed
                   request. Blocks until this website hasn't been asked for
                   HOST_GAP_SECONDS and no website at all for
                   GLOBAL_GAP_SECONDS. Shared by every thread, so a manual
                   recheck during a big run still respects the gaps.

  Rotation         orders a batch of jobs so consecutive requests go to
                   different websites (site A, site B, SteamDB, site A, …),
                   always picking the site that's free soonest. Each site
                   gets a natural pause while the others are checked, and
                   the run takes no longer than before: waits for one site
                   overlap with requests to the others.

A "website" is the URL's host without "www.".
"""

import threading
import time
from collections import OrderedDict, deque
from typing import Callable, Iterable, Optional
from urllib.parse import urlsplit

HOST_GAP_SECONDS = 3.0      # between two requests to the same website
GLOBAL_GAP_SECONDS = 0.5    # between any two requests

_lock = threading.Lock()
_last_host: dict = {}       # host -> monotonic time of its last request slot
_last_any = 0.0


def host_of(url: str) -> str:
    host = (urlsplit(url or "").hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def next_free_at(host: str) -> float:
    """Monotonic time at which `host` may next be requested."""
    with _lock:
        return max(_last_any + GLOBAL_GAP_SECONDS,
                   _last_host.get(host, float("-inf")) + HOST_GAP_SECONDS)


def wait_turn(url: str) -> None:
    """Reserve the next allowed slot for this URL's website and sleep until
    it. Reserving under the lock (and sleeping outside it) keeps two threads
    from taking the same slot."""
    global _last_any
    host = host_of(url)
    with _lock:
        now = time.monotonic()
        slot = max(now, _last_any + GLOBAL_GAP_SECONDS,
                   _last_host.get(host, float("-inf")) + HOST_GAP_SECONDS)
        _last_any = slot
        _last_host[host] = slot
    delay = slot - time.monotonic()
    if delay > 0:
        time.sleep(delay)


def _reset_for_tests() -> None:
    global _last_any
    with _lock:
        _last_host.clear()
        _last_any = 0.0


class Rotation:
    """Iterate jobs so consecutive ones hit different websites.

        rot = Rotation(jobs, host=lambda j: host_of(j.url),
                       ready=lambda j: j.game not in waiting)
        for job in rot:
            ...
            rot.drop_host(h)    # e.g. after a 429: skip that site's rest

    ready(job) may hold a job back (e.g. a game's trackers until its SteamDB
    feed is read); a held-back job doesn't block later jobs for that site.
    If nothing is ready but jobs remain, the oldest one runs anyway, so a
    run can never stall.
    """

    def __init__(self, jobs: Iterable, host: Callable[[object], str],
                 ready: Optional[Callable[[object], bool]] = None):
        self._queues: "OrderedDict[str, deque]" = OrderedDict()
        for j in jobs:
            self._queues.setdefault(host(j), deque()).append(j)
        self._ready = ready or (lambda j: True)
        self._served = {h: 0 for h in self._queues}
        self._turn = 0

    def __len__(self) -> int:
        return sum(len(q) for q in self._queues.values())

    def drop_host(self, host: str) -> list:
        """Remove a website's remaining jobs; returns them."""
        q = self._queues.pop(host, None)
        return list(q) if q else []

    def _first_ready(self, q: deque):
        for j in q:
            if self._ready(j):
                return j
        return None

    def __iter__(self):
        while self._queues:
            best = None
            for h, q in self._queues.items():
                j = self._first_ready(q)
                if j is None:
                    continue
                # soonest-free site first; ties go to the least recently served
                rank = (next_free_at(h), self._served[h])
                if best is None or rank < best[0]:
                    best = (rank, h, j)
            if best is None:                       # nothing ready: run oldest
                h, q = next(iter(self._queues.items()))
                best = (None, h, q[0])
            _, h, j = best
            q = self._queues[h]
            q.remove(j)
            if not q:
                del self._queues[h]
            self._turn += 1
            self._served[h] = self._turn
            yield j
