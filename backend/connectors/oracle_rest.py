"""Oracle Fusion Cloud EPM REST client + inventory collector.

Every endpoint, parameter and response shape below comes from Oracle's published Cloud EPM REST API documentation:
  Planning  GET  /HyperionPlanning/rest/                                      -> supported API versions (reachability/auth probe)
            GET  /HyperionPlanning/rest/v3/applications                       -> items[{name, type, appType, appStorage, ...}]
            GET  /HyperionPlanning/rest/v3/applications/{app}/substitutionvariables -> items[{name, value, planType}]
            GET  /HyperionPlanning/rest/v3/applications/{app}/plantypes/{pt}/dimensions?fields=&offset=&limit=
                                                                              -> items, totalResults, hasMore
  Migration GET  /interop/rest/v2/migration/categories/list                   -> status, items[{categoryName}]
            POST /interop/rest/v2/migration/categories/artifacts/list {categoryName} -> status, items[tree with children]
            POST /interop/rest/v2/migration/snapshots/repeatexport {snapshotName, targetSnapshotName}
                                                                              -> status -1 = running (Job Status link), 0 = done
            GET  /interop/rest/v2/status/migration/{id}                       -> status -1 running, 0 success, other = failure
Authentication: HTTP Basic (identitydomain.username or username) or OAuth 2 Bearer token. REST cannot be used by accounts
set up for basic authentication with multi-factor authentication.

STATUS: verified against the documentation and a documentation-faithful fake server. NOT yet run against a real environment."""
from __future__ import annotations

import base64
import time
from typing import Any, Callable
from urllib.parse import quote, urlparse

from .base import ConnectorError

IN_PROGRESS = -1
OK = 0


class OracleRestClient:
    def __init__(self, base_url: str, user: str, secret: str, scheme: str = "basic", identity_domain: str = "",
                 session=None, timeout: tuple = (10, 60), poll_interval: float = 3.0, poll_timeout: float = 1800.0,
                 sleep: Callable[[float], None] = time.sleep, max_retries: int = 3):
        self.base = base_url.rstrip("/")
        self.host = urlparse(self.base).netloc.lower()
        self.user, self.secret, self.scheme, self.domain = user, secret, scheme, identity_domain
        self.timeout, self.poll_interval, self.poll_timeout = timeout, poll_interval, poll_timeout
        self.sleep, self.max_retries = sleep, max_retries
        if session is None:
            import requests
            session = requests.Session()
        self.http = session

    # ---- auth: the secret is only ever placed in the Authorization header; never logged, never in a URL or message
    def _headers(self) -> dict:
        if not self.secret:
            raise ConnectorError("AUTH", "No credential available: the environment variable named in secret_env is empty "
                                         "or unset on the API server")
        h = {"Accept": "application/json"}
        if self.scheme == "bearer":
            h["Authorization"] = f"Bearer {self.secret}"
        else:  # documented: identitydomain.username, or just username
            u = f"{self.domain}.{self.user}" if self.domain else self.user
            h["Authorization"] = "Basic " + base64.b64encode(f"{u}:{self.secret}".encode()).decode()
        return h

    def _same_origin(self, url: str) -> bool:
        return urlparse(url).netloc.lower() == self.host

    # ---- transport
    def request(self, method: str, path: str, *, params: dict | None = None, body: Any = None) -> dict:
        url = path if path.startswith("http") else f"{self.base}{path}"
        if not self._same_origin(url):  # job links come from the server's response; never follow them off-host
            raise ConnectorError("UNSUPPORTED", "Refusing to call a different host than the configured environment")
        idempotent = method.upper() == "GET"
        attempts = self.max_retries if idempotent else 1  # never auto-retry a POST: it may have taken effect
        last: ConnectorError | None = None
        for i in range(attempts):
            try:
                r = self.http.request(method, url, headers=self._headers(), params=params, json=body,
                                      timeout=self.timeout, allow_redirects=False)
            except ConnectorError:
                raise
            except Exception as e:  # noqa: BLE001  (requests Timeout / ConnectionError ...)
                kind = "TIMEOUT" if "imeout" in type(e).__name__ else "CONNECTIVITY"
                last = ConnectorError(kind, f"{type(e).__name__} calling {method} {urlparse(url).path}")
                if idempotent and i < attempts - 1:
                    self.sleep(min(2 ** i, 8)); continue
                raise last from e
            if r.status_code in (429, 502, 503, 504) and idempotent and i < attempts - 1:
                self.sleep(min(2 ** i, 8)); continue
            return self._handle(r, method, url)
        raise last or ConnectorError("UNKNOWN", "request failed")

    def _handle(self, r, method: str, url: str) -> dict:
        path = urlparse(url).path
        sc = r.status_code
        if 300 <= sc < 400:
            raise ConnectorError("UNSUPPORTED", f"Unexpected redirect from {path} (not followed)")
        if sc == 401:
            raise ConnectorError("AUTH", "401 Unauthorized. Check the service account and the secret. REST cannot be used by "
                                         "accounts set up for basic authentication with multi-factor authentication.")
        if sc == 403:
            raise ConnectorError("AUTH", f"403 Forbidden on {path}. The account needs the Service Administrator role "
                                         "(or the Migrations - Administer role for migration APIs).")
        if sc == 404:
            raise ConnectorError("NOT_FOUND", f"404 Not Found: {path}")
        if sc >= 400:
            raise ConnectorError("TIMEOUT" if sc in (408, 504) else "ORACLE_ERROR",
                                 f"HTTP {sc} from {method} {path}: {self._detail(r)}")
        try:
            data = r.json()
        except ValueError as e:
            raise ConnectorError("ORACLE_ERROR", f"Non-JSON response from {path}") from e
        # Oracle reports many failures as HTTP 200 with a non-zero status and no items
        if isinstance(data, dict) and data.get("status") not in (None, OK, IN_PROGRESS) and data.get("items") is None:
            raise ConnectorError("ORACLE_ERROR", f"{path}: {data.get('details') or 'operation failed'} (status {data['status']})")
        return data

    @staticmethod
    def _detail(r) -> str:
        try:
            j = r.json()
            return str(j.get("details") or j.get("detail") or j)[:300]
        except ValueError:
            return (r.text or "")[:200]

    def get(self, path, **kw): return self.request("GET", path, **kw)
    def post(self, path, body=None, **kw): return self.request("POST", path, body=body, **kw)

    # ---- long-running operations
    def wait_job(self, started: dict, what: str) -> dict:
        """Poll the documented 'Job Status' link until status != -1."""
        if started.get("status") == OK:
            return started
        href = next((l["href"] for l in started.get("links", []) if str(l.get("rel", "")).lower() == "job status"), None)
        if not href:
            raise ConnectorError("ORACLE_ERROR", f"{what}: operation did not complete and returned no Job Status link")
        t0 = time.monotonic()
        while True:
            st = self.get(href)
            if st.get("status") != IN_PROGRESS:
                if st.get("status") != OK:
                    raise ConnectorError("ORACLE_ERROR", f"{what} failed: {st.get('details') or 'status ' + str(st.get('status'))}")
                return st
            if time.monotonic() - t0 >= self.poll_timeout:
                raise ConnectorError("TIMEOUT", f"{what} still running after {int(self.poll_timeout)}s; check the Migration "
                                                "status report in the environment before retrying")
            self.sleep(self.poll_interval)


# ───────────────────────── inventory ─────────────────────────
# Items for which no verified collection method is implemented. They are reported, never silently treated as zero.
NOT_COLLECTED = ["users", "groups", "integrations", "data_intersections", "control_totals"]


def count_leaves(nodes: list[dict]) -> int:
    n = 0
    for x in nodes or []:
        kids = x.get("children") or []
        n += count_leaves(kids) if kids else (0 if x.get("type") == "Folder" else 1)
    return n


def collect_inventory(c: OracleRestClient, cfg: dict) -> dict:
    inv: dict = {"product": "", "version": cfg.get("version", ""), "application": "", "application_exists": False,
                 "counts": {}, "control_totals": {}, "integrations": [], "custom_items": [], "extraction_errors": [],
                 "capacity": {}, "not_collected": list(NOT_COLLECTED)}

    def attempt(label, fn):
        try:
            return fn()
        except ConnectorError as e:
            inv["extraction_errors"].append(f"{label}: {e}")
            if e.kind == "AUTH":
                raise  # no point continuing with bad credentials
            return None

    apps = attempt("applications", lambda: c.get("/HyperionPlanning/rest/v3/applications").get("items", []))
    want = cfg.get("application")
    chosen = next((a for a in apps or [] if a.get("name") == want), None) if want else (apps[0] if apps and len(apps) == 1 else None)
    if apps and not chosen:
        inv["extraction_errors"].append("applications: " + (f"'{want}' not found" if want else
                                        f"{len(apps)} applications found; set 'application' in the environment config"))
    if chosen:
        app = chosen["name"]; qa = quote(app, safe="")
        inv.update(application=app, application_exists=True, product=chosen.get("appType") or chosen.get("type", ""))
        sv = attempt("substitution variables", lambda: c.get(f"/HyperionPlanning/rest/v3/applications/{qa}/substitutionvariables"))
        if sv is not None:
            inv["counts"]["substitution_variables"] = len(sv.get("items", []))
        pt = cfg.get("plan_type")
        if pt:
            def dims():
                total, off = 0, 0
                while True:
                    r = c.get(f"/HyperionPlanning/rest/v3/applications/{qa}/plantypes/{quote(pt, safe='')}/dimensions",
                              params={"fields": "id,name,path", "offset": off, "limit": 100})
                    items = r.get("items", []); total += len(items); off += len(items)
                    if not r.get("hasMore") or not items:
                        return total
            n = attempt(f"dimensions (plan type {pt})", dims)
            if n is not None:
                inv["counts"]["dimensions"] = n
        else:
            inv["extraction_errors"].append("dimensions: not collected (set 'plan_type' in the environment config)")
    # apps == []: environment reachable but has no application yet; a snapshot import can create one

    cats = attempt("artifact categories", lambda: c.get("/interop/rest/v2/migration/categories/list").get("items", []))
    for cat in cats or []:
        name = cat.get("categoryName")
        tree = attempt(f"artifacts in '{name}'", lambda n=name: c.post(
            "/interop/rest/v2/migration/categories/artifacts/list", {"categoryName": n}).get("items", []))
        if tree is not None:
            inv["counts"][f"artifacts: {name}"] = count_leaves(tree)
    return inv
