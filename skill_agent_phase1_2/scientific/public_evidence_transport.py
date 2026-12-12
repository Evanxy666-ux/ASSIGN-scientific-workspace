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
from urllib.parse import parse_qs, urlsplit

from . import discovery_budget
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

INITIAL_CAPS = discovery_budget.INITIAL
UPDATE_CAPS = discovery_budget.UPDATE
PUBLIC_ENDPOINTS = {
    "uniprot": {"rest.uniprot.org": ("/uniprotkb/",)},
    "europepmc": {"www.ebi.ac.uk": ("/europepmc/webservices/rest/search",)},
    "pubmed": {"eutils.ncbi.nlm.nih.gov": ("/entrez/eutils/",)},
    "chembl": {"www.ebi.ac.uk": ("/chembl/api/data/",)},
    "rcsb": {"search.rcsb.org": ("/rcsbsearch/v2/query",),
             "data.rcsb.org": ("/graphql", "/rest/v1/core/"), "models.rcsb.org": ("/v1/",),
             "files.rcsb.org": ("/download/", "/ligands/download/"),
             "www.ebi.ac.uk": ("/pdbe/api/mappings/", "/pdbe/api/pdb/entry/molecules/",
                               "/pdbe/entry-files/download/", "/pdbe/api/pdb/compound/summary/",
                               "/pdbe/coordinates/files/")},
    "pubchem": {"pubchem.ncbi.nlm.nih.gov": ("/rest/pug/compound/cid/",)},
    "iuphar": {"www.guidetopharmacology.org": ("/services/",)},
}


class DiscoveryTransport:
    """Research-owned response cache with durable grants per logical task."""
    def __init__(self, root, cancelled=lambda: False, *, journey, run_id, phase="initial",
                 purpose="discovery", budget_mode=None, revalidate_sources=False):
        if phase not in ("initial", "update", "recovery") or not journey or not run_id:
            raise ValueError("DISCOVERY_SCOPE_REQUIRED")
        self.environment = Path(root)
        self.root = self.environment / hashlib.sha256(str(journey).encode()).hexdigest()
        self.root.mkdir(parents=True, exist_ok=True)
        self.journey = str(journey)
        self.run_id = str(run_id)
        self.phase = phase
        self.cancelled = cancelled
        if purpose not in {"discovery", "structure", "identity", "pharmacology"}:
            raise ValueError("UNKNOWN_SCIENTIFIC_PURPOSE")
        self.purpose = purpose
        self.revalidate_sources = revalidate_sources
        self.work_stage = "target"
        with lock(self.environment / "requests.lock"):
            self.binding = discovery_budget.new_binding(self.environment, journey, run_id, phase,
                                                        requested_mode=budget_mode)
        self.deadline = time.monotonic() + 1800

    def check(self):
        if self.cancelled():
            raise PublicFetchError("CANCELLED")
        if time.monotonic() >= self.deadline:
            raise PublicFetchError("DISCOVERY_TIMEOUT")

    def work_package(self, source):
        if self.purpose != "discovery":
            return {"structure": "RC4", "identity": "RC3", "pharmacology": "RC5"}[self.purpose]
        return "RC1" if source in {"europepmc", "pubmed"} or self.work_stage == "literature" else "RC2"

    def _allowance(self, rows, source, detail=None):
        return discovery_budget.allowance(self.environment, rows, self.binding, self.journey,
                                          self.run_id, source, self.work_package(source), detail)

    def _reserve(self, rows, source, detail=None):
        if self._allowance(rows, source, detail) == 0:
            raise PublicFetchError("REQUEST_BUDGET_EXHAUSTED")

    def remaining(self, source):
        ledger = self.environment / "requests.json"
        with lock(self.environment / "requests.lock"):
            rows = json.loads(ledger.read_bytes()) if ledger.exists() else []
        return self._allowance(rows,source)

    def cached_receipts(self, source):
        """Successful public responses eligible for reuse in this research and phase."""
        self.check()
        ledger = self.environment / "requests.json"
        with lock(self.environment / "requests.lock"):
            rows = json.loads(ledger.read_bytes()) if ledger.exists() else []
        return [r for r in rows if r["journey"] == self.journey and r["source"] == source
                and r.get("status") in (200, 304) and r.get("sha256")
                and (self.phase in ("initial", "recovery") or r["run_id"] == self.run_id)]

    def chembl_cache(self):
        """Index original, research-owned ChEMBL batch responses without scientific conclusions."""
        receipts = self.cached_receipts("chembl")
        urls = {r["url"] for r in receipts}
        batches = []
        for receipt in reversed(receipts):
            loc = urlsplit(receipt["url"])
            if (loc.scheme != "https" or loc.netloc != "www.ebi.ac.uk"
                    or loc.path not in {"/chembl/api/data/molecule.json", "/chembl/api/data/assay.json",
                                        "/chembl/api/data/document.json"}):
                continue
            resource = loc.path.rsplit("/", 1)[-1].split(".")[0]
            field = resource + "_chembl_id"
            query = parse_qs(loc.query)
            if field + "__in" not in query or set(query) - {field + "__in", "limit"}:
                continue
            requested = set(query[field+"__in"][0].split(","))
            batches.append((resource, field, requested, receipt))
        def find(resource, requested):
            found, used = {}, []
            for kind, field, originally_requested, receipt in batches:
                missing = requested.difference(found)
                if not missing:
                    break
                if kind != resource or not missing.intersection(originally_requested):
                    continue
                raw, stamp = self._cached(receipt)
                data = json.loads(raw)
                matched = False
                for row in data.get({"molecule":"molecules","assay":"assays","document":"documents"}[kind], []):
                    public_id = row.get(field)
                    if public_id in missing and public_id in originally_requested:
                        found[public_id] = (row, stamp["sha256"])
                        matched = True
                if matched:
                    used.append(stamp)
            return found, used
        return urls, find

    def _cached(self, receipt):
        raw = (self.root / receipt["sha256"]).read_bytes()
        if hashlib.sha256(raw).hexdigest() != receipt["sha256"]:
            raise PublicFetchError("CACHE_HASH_MISMATCH")
        return raw, dict(receipt, cache_hit=True, physical_dispatch=False)

    def read(self, source, url):
        self.check()
        loc = urlsplit(url)
        prefixes = PUBLIC_ENDPOINTS.get(source, {}).get(loc.netloc, ())
        if (loc.scheme != "https" or not loc.path.startswith(prefixes) or loc.fragment
                or "\\" in url or ".." in loc.path or any(ord(c) < 32 for c in url)):
            raise PublicFetchError("DESTINATION_DENIED")
        key = hashlib.sha256(url.encode()).hexdigest()
        ledger = self.environment / "requests.json"
        with lock(self.environment / "requests.lock"):
            rows = json.loads(ledger.read_bytes()) if ledger.exists() else []
            same = [r for r in rows if r["journey"] == self.journey and r["key"] == key]
            last_good = next((r for r in reversed(same) if r.get("status") in (200, 204, 304)), None)
            attempts = [r for r in same if r["run_id"] == self.run_id]
            if attempts and attempts[-1]["status"] == "DISPATCHED":
                raise PublicFetchError("DISPATCH_UNKNOWN")
            verify = (self.revalidate_sources and source in {"europepmc", "pubmed"} and
                      not any(r["journey"] == self.journey and r["run_id"] == self.run_id
                              and r["source"] == source for r in rows))
            if last_good and (last_good["run_id"] == self.run_id or
                              (self.phase in ("initial", "recovery") and not verify)):
                return self._cached(last_good)
            detail = (source == "chembl" and any(k in parse_qs(loc.query) for k in
                      ("molecule_chembl_id__in", "assay_chembl_id__in", "document_chembl_id__in"))
                      and loc.path.rsplit("/", 1)[-1] in {"molecule.json", "assay.json", "document.json"})
            headers = {"User-Agent": "ASSIGN-Scientific-Workspace/1.8", "Accept-Encoding": "identity"}
            if last_good:
                for key_in, key_out in (("etag", "If-None-Match"), ("last_modified", "If-Modified-Since")):
                    if last_good.get(key_in):
                        headers[key_out] = last_good[key_in]
            for number in range(len(attempts), 2):
                self.check()
                if attempts and attempts[-1]["status"] not in (0, 408, 429, 500, 502, 503, 504):
                    break
                host_last = next((r for r in reversed(rows) if r["host"] == loc.netloc), {})
                next_time = max(host_last.get("dispatch_unix", 0) + 1.05, host_last.get("retry_at", 0))
                delay = max(0, next_time-time.time())
                if delay > 4:
                    raise PublicFetchError("RETRY_AFTER_PENDING")
                self._reserve(rows, source, detail)
                if delay:
                    time.sleep(delay)
                self.check()
                rec = {"source": source, "host": loc.netloc, "key": key, "url": url, "journey": self.journey,
                       "run_id": self.run_id, "phase": self.phase, "attempt": number + 1, "sent_at": utc(),
                       "dispatch_unix": time.time(), "status": "DISPATCHED"}
                rec.update(budget_mode=self.binding["mode"], budget_target=self.binding["target"],
                           budget_phase=self.binding["phase"], work_package=self.work_package(source),
                           detail_request=detail, scientific_stage=self.work_stage)
                if self.binding["mode"] == "candidate_rc":
                    rec["grant_revision"] = discovery_budget.current_limits(self.environment)[1]
                rows.append(rec)
                attempts.append(rec)
                atomic(ledger, json.dumps(rows).encode())
                try:
                    with build_opener(NoRedirect()).open(Request(url, headers=headers), timeout=20) as response:
                        cap = 32 * 1024**2 if loc.netloc == "files.rcsb.org" else LIMIT
                        if loc.netloc == "www.ebi.ac.uk" and loc.path.startswith("/pdbe/entry-files/download/"):
                            cap = 16 * 1024**2
                        data = response.read(cap + 1)
                        if len(data) > cap:
                            rec["status"] = "SIZE_LIMIT"
                            raise PublicFetchError("RESPONSE_SIZE_LIMIT")
                        empty_search = response.status == 204 and source == "rcsb" and loc.netloc == "search.rcsb.org"
                        if empty_search:
                            data = b""
                        elif response.status != 200:
                            rec["status"] = response.status
                            raise PublicFetchError("UNEXPECTED_PUBLIC_RESPONSE")
                        sha = hashlib.sha256(data).hexdigest()
                        atomic(self.root / sha, data)
                        rec.update(status=response.status, sha256=sha, size=len(data), received_at=utc(),
                                   etag=response.headers.get("ETag"), last_modified=response.headers.get("Last-Modified"),
                                   source_version=response.headers.get("X-UniProt-Release") or response.headers.get("Last-Modified"))
                        return data, dict(rec, physical_dispatch=True)
                except HTTPError as exc:
                    rec.update(status=exc.code, received_at=utc())
                    if exc.code == 304 and last_good:
                        for attr in ("sha256", "size", "source_version", "last_modified", "etag"):
                            rec[attr] = last_good.get(attr)
                        raw, cached = self._cached(rec)
                        return raw, dict(cached, physical_dispatch=True)
                    wait = exc.headers.get("Retry-After") if exc.headers else None
                    if wait:
                        try:
                            rec["retry_at"] = time.time() + int(wait) if wait.isdigit() else parsedate_to_datetime(wait).timestamp()
                        except (TypeError, ValueError, OverflowError):
                            rec["retry_at"] = time.time() + 60
                except (OSError, URLError, TimeoutError) as exc:
                    reason = getattr(exc, "reason", exc)
                    rec.update(status=0, error=type(exc).__name__, cause=type(reason).__name__,
                               errno=getattr(reason, "errno", None), received_at=utc())
                finally:
                    atomic(ledger, json.dumps(rows).encode())
            raise PublicFetchError("PUBLIC_RESPONSE_UNAVAILABLE:" + str(attempts[-1]["status"]))

    def json(self, source, url):
        raw, rec = self.read(source, url)
        if not raw and source == "rcsb" and urlsplit(url).netloc == "search.rcsb.org" and rec["status"] in (204,304):
            return {"result_set": [], "total_count": 0}, rec
        return json.loads(raw), rec
