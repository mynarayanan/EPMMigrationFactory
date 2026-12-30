"""Live Oracle EPM connector: REST for connectivity / inventory / export, EPM Automate for transfer and import.

Division of labour (all syntax taken from Oracle's documentation):
  REST          connectivity probe, inventory, repeat-export of a snapshot (POST /interop/rest/v2/migration/snapshots/repeatexport)
  EPM Automate  login USERNAME PASSWORD_FILE URL [IDENTITYDOMAIN]
                copySnapshotFromInstance SNAPSHOT_NAME USERNAME PASSWORD_FILE URL     (run signed in to the TARGET)
                importSnapshot SNAPSHOT_NAME [importUsers=true|false] ...             (run signed in to the TARGET)
                logout

Credentials are only ever *references*:
  secret_env         name of an env var holding the REST secret (password or OAuth 2 access token)
  password_file_env  name of an env var holding the path of an EPM Automate encrypted password file (.epw)
A .epw file is only usable by EPM Automate, which is why REST needs its own secret.

STATUS: written from the documentation and exercised against a documentation-faithful fake server and a fake command runner.
NEVER run against a real Oracle environment. Pilot against non-production first."""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from typing import Callable

from .base import CheckResult, ConnectorError, EpmConnector
from .oracle_rest import OracleRestClient, collect_inventory

Runner = Callable[[list[str]], tuple[int, str, str]]

# EPM Automate keeps its session state on the machine it runs on. Two concurrent sessions can interfere,
# so every sign-in..sign-out sequence is serialised process-wide (long copies/imports block other live projects).
_SESSION_LOCK = threading.Lock()


def default_runner(cmd: list[str]) -> tuple[int, str, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
    except subprocess.TimeoutExpired as e:
        raise ConnectorError("TIMEOUT", f"Command timed out: {cmd[1] if len(cmd) > 1 else cmd}") from e
    except FileNotFoundError as e:
        raise ConnectorError("UNSUPPORTED", "EPM Automate is not installed on the API server "
                                            "(install it and set EPMAUTOMATE_BIN if it is not on PATH)") from e
    return p.returncode, p.stdout, p.stderr


class EpmAutomateClient:
    def __init__(self, url: str, user: str, password_file: str, identity_domain: str = "",
                 binary: str | None = None, runner: Runner = default_runner):
        self.url, self.user, self.pwf, self.domain = url, user, password_file, identity_domain
        self.bin = binary or os.environ.get("EPMAUTOMATE_BIN", "epmautomate")
        self.run = runner

    def _cmd(self, *args: str) -> str:
        rc, out, err = self.run([self.bin, *args])
        if rc != 0:
            kind = "AUTH" if args[0] == "login" else "ORACLE_ERROR"
            msg = (err or out).strip()[:500] or f"{args[0]} failed (rc={rc})"
            if args[0] == "copySnapshotFromInstance" and ("not found" in msg.lower() or "invalid file" in msg.lower()):
                msg += " (Oracle: this error also occurs if the source snapshot is being generated, e.g. during daily maintenance)"
            raise ConnectorError(kind, msg)
        return out

    def login(self) -> str:
        if not self.pwf:
            raise ConnectorError("AUTH", "No password file: the environment variable named in password_file_env is empty or unset "
                                         "on the API server")
        args = ["login", self.user, self.pwf, self.url]
        if self.domain:
            args.append(self.domain)
        return self._cmd(*args)

    def logout(self) -> str: return self._cmd("logout")
    def copy_snapshot_from_instance(self, name, user, pwf, url) -> str: return self._cmd("copySnapshotFromInstance", name, user, pwf, url)
    def import_snapshot(self, name: str) -> str: return self._cmd("importSnapshot", name)


class LiveEpmConnector(EpmConnector):
    supports_direct_copy = True

    def __init__(self, cfg: dict, runner: Runner = default_runner, http=None, env=None, which=shutil.which,
                 sleep: Callable[[float], None] = time.sleep, poll_interval: float = 3.0, poll_timeout: float = 1800.0):
        env = os.environ if env is None else env
        self.cfg = cfg
        self.client = EpmAutomateClient(cfg["url"], cfg["user"], env.get(cfg.get("password_file_env", ""), ""),
                                        cfg.get("identity_domain", ""), runner=runner)
        self.rest = OracleRestClient(cfg["url"], cfg["user"], env.get(cfg.get("secret_env", ""), ""),
                                     cfg.get("auth_scheme", "basic"), cfg.get("identity_domain", ""), session=http,
                                     sleep=sleep, poll_interval=poll_interval, poll_timeout=poll_timeout)
        self._which = which

    # ---- EPM Automate session helper
    def _with_session(self, fn):
        with _SESSION_LOCK:
            self.client.login()
            try:
                return fn()
            finally:
                try:
                    self.client.logout()
                except ConnectorError:
                    pass  # a failed sign-out must not mask the real result

    # ---- connectivity
    def check_connectivity(self) -> list[CheckResult]:
        res: list[CheckResult] = []
        try:
            self.rest.get("/HyperionPlanning/rest/")  # documented: lists supported Planning REST API versions
            res += [CheckResult("network", "PASS"), CheckResult("https", "PASS" if self.cfg["url"].startswith("https://") else "FAIL"),
                    CheckResult("authentication", "PASS"), CheckResult("epm_api", "PASS")]
        except ConnectorError as e:
            if e.kind in ("CONNECTIVITY", "TIMEOUT"):
                return [CheckResult("network", "FAIL", str(e))]
            res.append(CheckResult("network", "PASS"))
            res.append(CheckResult("https", "PASS" if self.cfg["url"].startswith("https://") else "FAIL"))
            res.append(CheckResult("authentication", "FAIL" if e.kind == "AUTH" else "PASS", str(e) if e.kind == "AUTH" else ""))
            res.append(CheckResult("epm_api", "FAIL", str(e)))
        binary = self.client.bin
        if not self._which(binary):
            res.append(CheckResult("epm_automate", "FAIL", f"'{binary}' not found on the API server"))
        else:
            try:
                self._with_session(lambda: None)
                res.append(CheckResult("epm_automate", "PASS"))
            except ConnectorError as e:
                res.append(CheckResult("epm_automate", "FAIL", str(e)))
        return res

    # ---- inventory (REST)
    def get_inventory(self) -> dict:
        return collect_inventory(self.rest, self.cfg)

    def check_target_ready(self) -> dict:
        apps = self.rest.get("/HyperionPlanning/rest/v3/applications").get("items", [])
        want = self.cfg.get("application")
        found = any(a.get("name") == want for a in apps) if want else bool(apps)
        return {"application_exists": found, "version": self.cfg.get("version", ""), "capacity": {}}

    # ---- snapshots
    def export_snapshot(self, name: str) -> dict:
        """Create snapshot `name` by repeating the export of an EXISTING snapshot (default 'Artifact Snapshot', the daily
        backup). Oracle's repeat-export needs a snapshot whose export settings already exist; it cannot export from nothing."""
        base = self.cfg.get("base_snapshot", "Artifact Snapshot")
        started = self.rest.post("/interop/rest/v2/migration/snapshots/repeatexport",
                                 {"snapshotName": base, "targetSnapshotName": name})
        self.rest.wait_job(started, f"Repeat export of '{base}' as '{name}'")
        return {"snapshot": name, "based_on": base}

    def copy_snapshot_from(self, source: EpmConnector, name: str) -> dict:
        """Copy snapshot `name` from `source` into THIS (target) environment using copySnapshotFromInstance."""
        if not isinstance(source, LiveEpmConnector):
            raise ConnectorError("UNSUPPORTED", "Direct copy needs a live source environment")
        s = source.client
        if not s.pwf:
            raise ConnectorError("AUTH", "Source password file is not available on the API server")
        out = self._with_session(lambda: self.client.copy_snapshot_from_instance(name, s.user, s.pwf, s.url))
        return {"copied": name, "from": s.url, "output": out[:300]}

    def download_snapshot(self, name: str, dest_dir: str) -> str:
        raise ConnectorError("UNSUPPORTED", "Live environments transfer snapshots with copySnapshotFromInstance, not download/upload")

    def upload_snapshot(self, path: str) -> dict:
        raise ConnectorError("UNSUPPORTED", "Live environments transfer snapshots with copySnapshotFromInstance, not download/upload")

    def import_snapshot(self, name: str) -> dict:
        out = self._with_session(lambda: self.client.import_snapshot(name))
        return {"imported": name, "output": out[:300]}
