"""Bounded process-local sessions; absolute deadlines, no sliding refresh."""
from collections import deque
from dataclasses import dataclass
from secrets import token_urlsafe
from threading import Lock, Thread
from time import monotonic, sleep


@dataclass(frozen=True)
class Entry:
    deadline: float
    csrf: str
    data: dict | None


class Sessions:
    def __init__(self, clock=monotonic):
        self.clock = clock
        self.lock = Lock()
        self.entries = {}
        self.attempts = deque()

    def purge(self):
        with self.lock:
            now = self.clock()
            for key in list(self.entries):
                if self.entries[key].deadline <= now:
                    del self.entries[key]

    def start_cleanup(self):
        def sweep():
            while True:
                sleep(15)
                self.purge()
        Thread(target=sweep, daemon=True).start()

    def create(self, data):
        self.purge()
        with self.lock:
            anonymous = data is None
            limit = 256 if anonymous else 32
            if sum((e.data is None) == anonymous for e in self.entries.values()) >= limit:
                return None
            sid = token_urlsafe(32)
            ttl = 300 if anonymous else 600
            self.entries[sid] = Entry(self.clock() + ttl, token_urlsafe(32), data)
            return sid

    def get(self, sid):
        with self.lock:
            entry = self.entries.get(sid)
            if entry and entry.deadline <= self.clock():
                del self.entries[sid]
                return None
            return entry

    def revoke(self, sid):
        with self.lock:
            entry = self.entries.pop(sid, None)
            return entry is not None and entry.deadline > self.clock()

    def allow_attempt(self):
        with self.lock:
            now = self.clock()
            while self.attempts and self.attempts[0] <= now - 60:
                self.attempts.popleft()
            if len(self.attempts) >= 10:
                return False
            self.attempts.append(now)
            return True
