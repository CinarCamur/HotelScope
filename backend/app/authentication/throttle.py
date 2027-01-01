"""One process. Reserve potential failures before dispatching expensive work."""

import hashlib
import math
import os
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from threading import Lock

from .credentials import InvalidCredentials
from .passwords import PasswordRejected


class Throttled(Exception):
    def __init__(self, wait):
        self.retry_after = max(1, math.ceil(wait))


@dataclass(frozen=True)
class Limits:
    failures: int = 5
    window: int = 900
    initial: int = 30
    maximum: int = 900
    requests: int = 30
    keys: int = 4096

    def __post_init__(self):
        if not (1 <= self.failures <= 100 and 1 <= self.requests <= 1000
                and 1 <= self.initial <= self.maximum <= self.window <= 86400
                and 1 <= self.keys <= 16384):
            raise ValueError("Invalid authentication limits")

    @classmethod
    def configured(cls):
        try:
            return cls(**{
                key: int(os.getenv("AUTH_LIMIT_" + key.upper(), default))
                for key, default in vars(cls()).items()
            })
        except ValueError:
            raise ValueError("Invalid authentication limits") from None


@dataclass
class _Account:
    failures: deque = field(default_factory=deque)
    pending: int = 0
    until: float = 0
    delay: int = 0


class Throttle:
    def __init__(self, limits: Limits, clock=time.monotonic):
        self.limits = limits
        self.clock = clock
        self._lock = Lock()
        self._accounts = {}
        self._addresses = {}
        self._cleanup = 0

    def _expire(self, now):
        if now < self._cleanup:
            return
        self._cleanup = now + 1
        for key, row in list(self._accounts.items()):
            if not row.pending and (not row.failures or row.failures[-1] <= now - self.limits.window):
                del self._accounts[key]
        for key, times in list(self._addresses.items()):
            if times[-1] <= now - 60:
                del self._addresses[key]

    def _admit(self, table, key, factory, now):
        self._expire(now)
        if key not in table:
            if len(table) >= self.limits.keys:
                # Never evict a live cooldown to admit another identifier.
                raise Throttled(1)
            table[key] = factory()
        return table[key]

    def request(self, address: str) -> float:
        """Charge immediately. Only a conclusively ineligible confirmation can refund it."""
        with self._lock:
            now = self.clock()
            times = self._admit(self._addresses, address, deque, now)
            while times and times[0] <= now - 60:
                times.popleft()
            if len(times) >= self.limits.requests:
                raise Throttled(times[0] + 60 - now)
            times.append(now)
            return now

    def discard_request(self, address: str, stamp: float):
        with self._lock:
            times = self._addresses.get(address)
            # A slow lookup may outlive the window or even the bucket. Equal
            # timestamps expire together, so removing one preserves the count.
            if times and stamp in times:
                times.remove(stamp)
                if not times:
                    del self._addresses[address]

    @contextmanager
    def attempt(self, identifier: str):
        key = hashlib.sha256(identifier.encode()).digest()
        limits = self.limits
        with self._lock:
            now = self.clock()
            row = self._admit(self._accounts, key, _Account, now)
            if row.until > now:
                raise Throttled(row.until - now)
            while row.failures and row.failures[0] <= now - limits.window:
                row.failures.popleft()
            if not row.failures:
                row.delay = 0
            # Once cooling down, admit only one probe at each deadline.
            available = 1 if row.delay else limits.failures - len(row.failures)
            if row.pending >= available:
                raise Throttled(1)
            row.pending += 1

        success = rejected = False
        try:
            yield
            success = True
        except InvalidCredentials:
            rejected = True
            raise
        except PasswordRejected:
            # Setting policy runs only after a successful current-password proof.
            success = True
            raise
        finally:
            with self._lock:
                row.pending -= 1
                if success:
                    row.failures.clear()
                    row.delay = row.until = 0
                elif rejected:
                    row.failures.append(self.clock())
                    if row.delay or len(row.failures) >= limits.failures:
                        row.delay = min(limits.maximum, row.delay * 2 or limits.initial)
                        row.until = row.failures[-1] + row.delay
                        if len(row.failures) > limits.failures:
                            row.failures.popleft()
                if not row.pending and not row.failures:
                    del self._accounts[key]
