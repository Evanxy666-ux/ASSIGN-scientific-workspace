"""Bounded HTTPS reads of public scientific databases with a durable dispatch ledger."""
import contextlib
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

CAPS = {"uniprot": 3, "literature": 24, "chembl": 40, "identity": 8}
HOSTS = {
    "uniprot": {"rest.uniprot.org"},
    "literature": {"www.ebi.ac.uk", "eutils.ncbi.nlm.nih.gov", "pmc.ncbi.nlm.nih.gov", "www.ncbi.nlm.nih.gov"},
    "chembl": {"www.ebi.ac.uk"},
    "identity": {"pubchem.ncbi.nlm.nih.gov", "www.guidetopharmacology.org"},
}
LIMIT = 8_000_000


def utc():
    return datetime.now(timezone.utc).isoformat()


def atomic(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
        tmp = Path(handle.name)
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


@contextlib.contextmanager
def lock(path):
    with path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


@contextlib.contextmanager
def try_lock(path):
    with path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            if handle.tell()==0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            acquire=lambda: msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
            def release():
                handle.seek(0)
                msvcrt.locking(handle.fileno(),msvcrt.LK_UNLCK,1)
        else:
            import fcntl
            acquire=lambda: fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
            release=lambda: fcntl.flock(handle,fcntl.LOCK_UN)
        try:
            acquire()
        except OSError:
            yield False
        else:
            try:
                yield True
            finally:
                release()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class PublicFetchError(ValueError):
    pass


class Transport:
    def __init__(self, root, cancelled=lambda: False):
        self.root = Path(root)
        self.root.mkdir(exist_ok=True, parents=True)
        self.cancelled = cancelled

    def read(self, source, url):
        host = urlsplit(url)
        if (host.scheme != "https" or host.netloc not in HOSTS[source] or host.fragment
                or (host.hostname == "www.ebi.ac.uk" and not host.path.startswith(
                    "/chembl/api/data/" if source == "chembl" else "/europepmc/webservices/rest/"))):
            raise PublicFetchError("DESTINATION_DENIED")
        k = hashlib.sha256(url.encode()).hexdigest()
        with lock(self.root / "requests.lock"):
            ledger = self.root / "requests.json"
            entries = json.loads(ledger.read_text("utf-8")) if ledger.exists() else []
            def save():
                atomic(ledger, json.dumps(entries, indent=2).encode())
            previous = [r for r in entries if r["key"] == k]
            for rec in previous:
                if rec.get("status") == 200:
                    raw = (self.root / rec["sha256"]).read_bytes()
                    if hashlib.sha256(raw).hexdigest() != rec["sha256"]:
                        raise PublicFetchError("CACHE_HASH_MISMATCH")
                    return raw, rec
            for attempt in range(len(previous), 2):
                if self.cancelled():
                    raise PublicFetchError("CANCELLED")
                if previous:
                    last = previous[-1]
                    if last.get("status") not in (0, 408, 429, 500, 502, 503, 504):
                        break
                    if last.get("retry_at", 0) > time.time() + 4:
                        raise PublicFetchError("RETRY_AFTER_PENDING")
                    time.sleep(max(0, last.get("retry_at", 0) - time.time()))
                if sum(e["source"] == source for e in entries) >= CAPS[source]:
                    raise PublicFetchError("REQUEST_BUDGET_EXHAUSTED")
                if entries:
                    time.sleep(max(0., entries[-1]["dispatch_unix"] + 1.05 - time.time()))
                rec = {"source":source,"url":url,"key":k,"attempt":attempt+1,"sent_at":utc(),
                       "dispatch_unix":time.time(),"status":"DISPATCHED"}
                entries.append(rec)
                save()
                try:
                    req = Request(url, headers={"User-Agent":"ASSIGN-Scientific-Workspace/1.7",
                                                "Accept":"*/*","Accept-Encoding":"identity"})
                    with build_opener(NoRedirect()).open(req, timeout=18) as response:
                        data = response.read(LIMIT+1)
                        if len(data) > LIMIT:
                            rec["status"] = "SIZE_LIMIT"
                            raise PublicFetchError("RESPONSE_SIZE_LIMIT")
                        rec.update(status=response.status, sha256=hashlib.sha256(data).hexdigest(),
                                   received_at=utc(), size=len(data),
                                   source_version=response.headers.get("X-UniProt-Release")
                                   or response.headers.get("Last-Modified"))
                        atomic(self.root / rec["sha256"], data)
                        return data, rec
                except HTTPError as exc:
                    rec.update(status=exc.code, received_at=utc())
                    delay = exc.headers.get("Retry-After")
                    if delay:
                        try:
                            rec["retry_at"] = time.time()+int(delay) if delay.isdigit() else parsedate_to_datetime(delay).timestamp()
                        except (ValueError, OverflowError, TypeError):
                            rec["retry_at"] = time.time()+60
                except (URLError, OSError, TimeoutError) as exc:
                    rec.update(status=0, error=type(exc).__name__, received_at=utc())
                finally:
                    save()
                previous.append(rec)
            raise PublicFetchError(f"PUBLIC_RESPONSE_UNAVAILABLE:{previous[-1]['status']}")

    def json(self, source, url):
        raw, rec = self.read(source, url)
        return json.loads(raw), rec
