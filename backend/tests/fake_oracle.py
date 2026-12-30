"""Documentation-faithful fake of the Oracle Cloud EPM REST surface used by the connector (NOT a real Oracle test).
Runs as a real HTTP server so the requests stack, headers, status codes and redirects are exercised."""
import base64, json, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs


class FakeOracle:
    def __init__(self, user="svc", secret="s3cret", domain="", apps=None, fail=None):
        self.user, self.secret, self.domain = user, secret, domain
        self.apps = apps if apps is not None else [{"name": "Vision", "type": "Planning", "appType": "PLANNING"}]
        self.fail = fail or {}            # {path_prefix: http status}
        self.flaky = {}                   # {path: remaining 503s}
        self.jobs = {}                    # id -> polls remaining before done
        self.job_final = 0                # final job status (0 ok, 8 failed)
        self.requests = []                # (method, path, auth header)
        self.dims = [{"name": f"D{i}"} for i in range(230)]
        self.categories = {"Dimensions": [{"type": "Folder", "children": [{"type": "Dim"}, {"type": "Dim"}]}, {"type": "Dim"}],
                           "Forms": [{"type": "Form"}]}
        self.redirect_job_to = None
        self.base = ""

    def start(self):
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def _send(self, code, body=None, headers=None):
                data = json.dumps(body).encode() if body is not None else b""
                self.send_response(code)
                for k, v in (headers or {}).items(): self.send_header(k, v)
                self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(data)))
                self.end_headers(); self.wfile.write(data)
            def _auth(self):
                h = self.headers.get("Authorization", "")
                if h.startswith("Bearer "): return h[7:] == outer.secret
                if h.startswith("Basic "):
                    u = f"{outer.domain}.{outer.user}" if outer.domain else outer.user
                    return base64.b64decode(h[6:]).decode() == f"{u}:{outer.secret}"
                return False
            def _handle(self, method):
                u = urlparse(self.path); path = u.path
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n)) if n else None
                outer.requests.append((method, path, self.headers.get("Authorization", ""), body))
                if not self._auth(): return self._send(401, {"details": "bad credentials"})
                for pre, code in outer.fail.items():
                    if path.startswith(pre): return self._send(code, {"details": "forced"})
                if outer.flaky.get(path, 0) > 0:
                    outer.flaky[path] -= 1; return self._send(503, {})
                if path == "/HyperionPlanning/rest/": return self._send(200, {"items": [{"version": "v3", "isLatest": True}]})
                if path == "/HyperionPlanning/rest/v3/applications": return self._send(200, {"items": outer.apps, "hasMore": False})
                parts = path.split("/")
                if path.endswith("/substitutionvariables"): return self._send(200, {"items": [{"name": "CurYr", "value": "FY26"}, {"name": "CurMth", "value": "Jan"}]})
                if "/plantypes/" in path and path.endswith("/dimensions"):
                    q = parse_qs(u.query); off, lim = int(q["offset"][0]), int(q["limit"][0])
                    chunk = outer.dims[off:off + lim]
                    return self._send(200, {"items": chunk, "totalResults": len(outer.dims), "hasMore": off + lim < len(outer.dims)})
                if path == "/interop/rest/v2/migration/categories/list":
                    return self._send(200, {"status": 0, "items": [{"categoryName": k} for k in outer.categories]})
                if path == "/interop/rest/v2/migration/categories/artifacts/list":
                    c = (body or {}).get("categoryName")
                    if c not in outer.categories: return self._send(200, {"status": 8, "details": "Invalid category", "items": None})
                    return self._send(200, {"status": 0, "items": outer.categories[c]})
                if path == "/interop/rest/v2/migration/snapshots/repeatexport" and method == "POST":
                    if not body or "snapshotName" not in body or "targetSnapshotName" not in body:
                        return self._send(200, {"status": 8, "details": "Invalid input", "items": None})
                    outer.jobs["1"] = 2
                    href = outer.redirect_job_to or f"{outer.base}/interop/rest/v2/status/migration/1"
                    return self._send(200, {"status": -1, "links": [{"rel": "Job Status", "href": href, "action": "GET"}]})
                if path == "/interop/rest/v2/status/migration/1":
                    left = outer.jobs["1"]
                    if left > 0:
                        outer.jobs["1"] -= 1; return self._send(200, {"status": -1})
                    return self._send(200, {"status": outer.job_final, "details": "Invalid input" if outer.job_final else "ok"})
                self._send(404, {})
            def do_GET(self): self._handle("GET")
            def do_POST(self): self._handle("POST")

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.srv.server_port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        return self

    def stop(self): self.srv.shutdown(); self.srv.server_close()
