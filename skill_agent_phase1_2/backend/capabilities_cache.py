"""Coalesce slow probes without caching a request's session credentials."""
from concurrent.futures import Future
from threading import Lock, Thread
from time import monotonic


class CapabilitiesCache:
    def __init__(self, probe, ttl=600):
        self.probe = probe
        self.ttl = ttl
        self.lock = Lock()
        self.pending = None
        self.expires = 0
        self.value = None

    def invalidate(self):
        with self.lock:
            self.expires = 0
            self.pending = None

    def _run(self, pending):
        try:
            value = self.probe()
        except Exception as error:
            with self.lock:
                if self.pending is pending:
                    self.pending = None
            pending.set_exception(error)
            return
        with self.lock:
            if self.pending is pending:
                self.value = value
                self.expires = monotonic() + self.ttl
                self.pending = None
        pending.set_result(value)

    def _request(self, refresh):
        with self.lock:
            if self.pending is not None:
                return self.pending, None
            if not refresh and monotonic() < self.expires:
                return None, self.value
            pending = self.pending = Future()
            Thread(target=self._run, args=(pending,), daemon=True).start()
            return pending, None

    def prewarm(self):
        self._request(False)

    def get(self, *, refresh=False):
        pending, cached = self._request(refresh)
        return pending.result() if pending is not None else cached
