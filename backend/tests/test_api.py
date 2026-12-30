import time, pytest
from fastapi.testclient import TestClient
from api.main import create_app
from api.settings import Settings

PW = "test-password"


def settings(tmp_path, **kw):
    from conftest import new_db_url
    return Settings(database_url=new_db_url(tmp_path, "api.db"), mock_state_dir=str(tmp_path / "mock"),
                    dev_password=PW, heartbeat_seconds=0.2, jwt_secret="x" * 32, **kw)


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(settings(tmp_path))) as c:
        yield c


def login(c, user):
    r = c.post("/api/auth/login", json={"username": user, "password": PW})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture
def H(client):
    return {u: login(client, u) for u in ("olivia", "alan", "amy", "root", "sam")}


def wait_job(c, jid, h, timeout=20):
    t = time.time()
    while time.time() - t < timeout:
        j = c.get(f"/api/jobs/{jid}", headers=h).json()
        if j["status"] in ("SUCCEEDED", "FAILED"): return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def demo(c, h, scenario="clean"):
    r = c.post("/api/projects/demo", json={"scenario": scenario}, headers=h["olivia"])
    assert r.status_code == 201, r.text
    return r.json()["id"]


# ---------- auth
def test_health_and_unauthenticated(client):
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/api/projects").status_code == 401
    assert client.get("/api/projects", headers={"Authorization": "Bearer junk"}).status_code == 401


def test_login_rejects_bad_password(client):
    assert client.post("/api/auth/login", json={"username": "olivia", "password": "nope"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": "mallory", "password": PW}).status_code == 401


def test_me_reports_roles_and_capabilities(client, H):
    me = client.get("/api/me", headers=H["alan"]).json()
    assert me["roles"] == ["approver"] and me["can"]["approve"] and not me["can"]["execute"]
    sam = client.get("/api/me", headers=H["sam"]).json()
    assert sam["roles"] == ["approver", "operator"] and sam["can"]["approve"] and sam["can"]["execute"]


def test_expired_and_tampered_tokens_rejected(client, tmp_path):
    import jwt, time as t
    expired = jwt.encode({"sub": "olivia", "roles": ["operator"], "iss": "epm-workbench-dev", "exp": int(t.time()) - 5}, "x" * 32, "HS256")
    assert client.get("/api/me", headers={"Authorization": f"Bearer {expired}"}).status_code == 401
    forged = jwt.encode({"sub": "olivia", "roles": ["admin"], "iss": "epm-workbench-dev", "exp": int(t.time()) + 99}, "wrong-secret-wrong-secret-wrong!", "HS256")
    assert client.get("/api/me", headers={"Authorization": f"Bearer {forged}"}).status_code == 401


def test_startup_refuses_unsafe_configs(tmp_path):
    with pytest.raises(RuntimeError, match="not allowed"): create_app(Settings(env="production", auth_mode="dev", dev_password="x"))
    with pytest.raises(RuntimeError, match="DEV_PASSWORD"): create_app(Settings(auth_mode="dev", dev_password=""))
    with pytest.raises(RuntimeError, match="OIDC_ISSUER"): create_app(Settings(auth_mode="oidc"))


# ---------- OIDC
@pytest.fixture
def oidc(tmp_path):
    import jwt as pyjwt
    from cryptography.hazmat.primitives.asymmetric import rsa
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    class FakeJwks:
        def get_signing_key_from_jwt(self, token):
            class K: pass
            k = K(); k.key = key.public_key(); return k

    s = Settings(auth_mode="oidc", oidc_issuer="https://idp.example", oidc_audience="epm-workbench",
                 oidc_jwks_url="https://idp.example/jwks", database_url=__import__("conftest").new_db_url(tmp_path, "o.db"),
                 mock_state_dir=str(tmp_path / "m"), enable_demo=True)
    def tok(**over):
        now = int(time.time())
        c = {"iss": "https://idp.example", "aud": "epm-workbench", "exp": now + 300, "preferred_username": "dana",
             "roles": ["epm-operator"], **over}
        return pyjwt.encode({k: v for k, v in c.items() if v is not None}, key, algorithm="RS256")
    with TestClient(create_app(s, FakeJwks())) as c:
        yield c, tok, key


def bearer(t): return {"Authorization": f"Bearer {t}"}


def test_oidc_valid_token_and_role_mapping(oidc):
    c, tok, _ = oidc
    assert c.post("/api/auth/login", json={"username": "a", "password": "b"}).status_code == 404  # no local login in oidc mode
    me = c.get("/api/me", headers=bearer(tok())).json()
    assert me["username"] == "dana" and me["roles"] == ["operator"]
    both = c.get("/api/me", headers=bearer(tok(roles=["epm-operator", "epm-approver", "unrelated"]))).json()
    assert both["roles"] == ["approver", "operator"]


@pytest.mark.parametrize("over", [{"exp": 1}, {"aud": "other-app"}, {"iss": "https://evil.example"}, {"exp": None}])
def test_oidc_rejects_bad_claims(oidc, over):
    c, tok, _ = oidc
    assert c.get("/api/me", headers=bearer(tok(**over))).status_code == 401


def test_oidc_no_role_is_forbidden(oidc):
    c, tok, _ = oidc
    assert c.get("/api/me", headers=bearer(tok(roles=["random-group"]))).status_code == 403
    assert c.get("/api/me", headers=bearer(tok(roles=None))).status_code == 403


def test_oidc_rejects_alg_none_and_hs256_confusion(oidc):
    import jwt as pyjwt, base64, json
    c, tok, key = oidc
    pub = key.public_key().public_bytes(__import__("cryptography").hazmat.primitives.serialization.Encoding.PEM,
                                        __import__("cryptography").hazmat.primitives.serialization.PublicFormat.SubjectPublicKeyInfo)
    now = int(time.time()); claims = {"iss": "https://idp.example", "aud": "epm-workbench", "exp": now + 300, "roles": ["epm-admin"], "sub": "x"}
    b = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    none_tok = f"{b({'alg': 'none', 'typ': 'JWT'})}.{b(claims)}."
    assert c.get("/api/me", headers=bearer(none_tok)).status_code == 401
    try:  # classic algorithm-confusion attempt: HS256 signed with the public key
        hs = pyjwt.encode(claims, pub, algorithm="HS256")
    except Exception:
        hs = None  # PyJWT itself refuses; nothing to send
    if hs: assert c.get("/api/me", headers=bearer(hs)).status_code == 401


# ---------- end-to-end over HTTP
def test_full_migration_over_http(client, H):
    pid = demo(client, H)
    p = client.get(f"/api/projects/{pid}", headers=H["olivia"]).json()
    assert p["gate"]["allowed"] and p["readiness"]["status"] == "GREEN"
    assert [x["state"] for x in p["lifecycle"][:2]] == ["DONE", "DONE"]
    assert len(client.post(f"/api/projects/{pid}/plan", headers=H["olivia"]).json()) == 8

    r = client.post(f"/api/projects/{pid}/execute", json={"mode": "all"}, headers=H["olivia"])
    assert r.status_code == 202
    j = wait_job(client, r.json()["id"], H["olivia"])
    assert j["status"] == "SUCCEEDED" and len(j["result"]["ran"]) == 4 and "Approval required" in j["result"]["stopped"]

    # approver cannot run; operator cannot approve
    assert client.post(f"/api/projects/{pid}/execute", json={}, headers=H["alan"]).status_code == 403
    assert client.post(f"/api/projects/{pid}/approvals", json={"subject": "step:import_snapshot"}, headers=H["olivia"]).status_code == 403
    assert client.post(f"/api/projects/{pid}/approvals", json={"subject": "step:import_snapshot"}, headers=H["alan"]).status_code == 201

    j = wait_job(client, client.post(f"/api/projects/{pid}/execute", json={}, headers=H["olivia"]).json()["id"], H["olivia"])
    assert [k for k, _ in j["result"]["ran"]] == ["import_snapshot", "technical_validation", "data_reconciliation"]
    client.post(f"/api/projects/{pid}/approvals", json={"subject": "step:business_signoff", "comment": "ok"}, headers=H["amy"])
    wait_job(client, client.post(f"/api/projects/{pid}/execute", json={}, headers=H["olivia"]).json()["id"], H["olivia"])

    steps = client.get(f"/api/projects/{pid}/steps", headers=H["olivia"]).json()
    assert all(s["state"] == "COMPLETE" for s in steps)
    assert all(v["status"] == "PASS" for v in client.get(f"/api/projects/{pid}/validation", headers=H["olivia"]).json())
    assert all(x["state"] == "DONE" for x in client.get(f"/api/projects/{pid}", headers=H["olivia"]).json()["lifecycle"])
    a = client.get(f"/api/projects/{pid}/audit", headers=H["olivia"]).json()
    assert a["chain_intact"] and any(e["action"] == "job.submit" for e in a["entries"])
    x = client.get(f"/api/projects/{pid}/report.xlsx", headers=H["olivia"])
    assert x.status_code == 200 and x.content[:2] == b"PK"
    assert client.get(f"/api/projects/{pid}/report.json", headers=H["olivia"]).json()["audit_chain_intact"]
    assert client.get(f"/api/projects/{pid}/report.pdf", headers=H["olivia"]).status_code == 404


def test_self_approval_blocked_for_combined_role_user(client, H):
    pid = demo(client, H)
    client.post(f"/api/projects/{pid}/plan", headers=H["sam"])
    wait_job(client, client.post(f"/api/projects/{pid}/execute", json={}, headers=H["sam"]).json()["id"], H["sam"])
    client.post(f"/api/projects/{pid}/approvals", json={"subject": "step:import_snapshot"}, headers=H["sam"])
    j = wait_job(client, client.post(f"/api/projects/{pid}/execute", json={"mode": "next"}, headers=H["sam"]).json()["id"], H["sam"])
    assert j["status"] == "FAILED" and "Segregation" in j["error"]


def test_red_project_cannot_plan_or_execute(client, H):
    pid = demo(client, H, "issues")
    assert client.get(f"/api/projects/{pid}", headers=H["olivia"]).json()["readiness"]["status"] == "RED"
    r = client.post(f"/api/projects/{pid}/plan", headers=H["olivia"])
    assert r.status_code == 409 and "readiness gate" in r.json()["detail"]
    j = wait_job(client, client.post(f"/api/projects/{pid}/execute", json={}, headers=H["olivia"]).json()["id"], H["olivia"])
    assert j["status"] == "FAILED" and "blocks execution" in j["error"]


def test_concurrent_execution_rejected_by_db_constraint(client, H):
    from core.models import Job
    pid = demo(client, H); client.post(f"/api/projects/{pid}/plan", headers=H["olivia"])
    with client.app.state.wb.session() as s:
        s.add(Job(project_id=pid, mode="all", actor="x", status="RUNNING"))
    r = client.post(f"/api/projects/{pid}/execute", json={}, headers=H["olivia"])
    assert r.status_code == 409 and "already" in r.json()["detail"]


def test_crash_recovery_marks_interrupted_but_spares_live_jobs(client, H):
    from datetime import timedelta
    from core.models import Job, Step, utcnow
    pid, pid2 = demo(client, H), demo(client, H)
    for p in (pid, pid2): client.post(f"/api/projects/{p}/plan", headers=H["olivia"])
    with client.app.state.wb.session() as s:
        s.add(Job(project_id=pid, mode="all", actor="x", status="RUNNING", heartbeat_at=utcnow() - timedelta(minutes=10)))
        s.add(Job(project_id=pid2, mode="all", actor="x", status="RUNNING", heartbeat_at=utcnow()))
        s.query(Step).filter_by(project_id=pid, seq=1).one().state = "RUNNING"
        s.query(Step).filter_by(project_id=pid2, seq=1).one().state = "RUNNING"
    assert len(client.app.state.wb.recover_interrupted(60)) == 1
    s1 = client.get(f"/api/projects/{pid}/steps", headers=H["olivia"]).json()[0]
    s2 = client.get(f"/api/projects/{pid2}/steps", headers=H["olivia"]).json()[0]
    assert s1["state"] == "FAILED" and s1["failure_class"] == "INTERRUPTED"
    assert s2["state"] == "RUNNING"          # healthy worker's job untouched
    client.post(f"/api/projects/{pid}/steps/backup_source/retry", headers=H["olivia"])  # operator can recover
    assert client.get(f"/api/projects/{pid}/steps", headers=H["olivia"]).json()[0]["state"] == "READY"


# ---------- input validation / errors
def test_input_validation(client, H):
    base = {"name": "x", "source": {"connector": "mock", "profile": "clean"}, "target": {"connector": "mock", "profile": "empty_target"}}
    assert client.post("/api/projects", json=base, headers=H["olivia"]).status_code == 201
    pw = {**base, "source": {"connector": "live", "url": "https://x.com", "user": "u", "password": "hunter2"}}
    assert client.post("/api/projects", json=pw, headers=H["olivia"]).status_code == 422       # raw passwords not accepted
    live = {**base, "source": {"connector": "live", "url": "http://insecure", "user": "u", "password_file_env": "E"}}
    assert client.post("/api/projects", json=live, headers=H["olivia"]).status_code == 422     # https required
    assert client.post("/api/projects", json=base, headers=H["alan"]).status_code == 403
    assert client.patch("/api/projects/1/settings", json={"bogus": 1}, headers=H["olivia"]).status_code == 422
    assert client.get("/api/projects/999", headers=H["olivia"]).status_code == 404
    assert client.get("/api/jobs/999", headers=H["olivia"]).status_code == 404


def test_settings_patch_reassess_flow(client, H):
    pid = demo(client, H)
    client.patch(f"/api/projects/{pid}/settings", json={"rollback_plan": ""}, headers=H["olivia"])
    r = client.post(f"/api/projects/{pid}/assess", headers=H["olivia"]).json()
    assert r["categories"]["cutover"]["score"] < 100 and r["status"] == "GREEN"
    assert "approval_floor" not in client.get(f"/api/projects/{pid}", headers=H["olivia"]).json()["project"]["settings"]


def test_demo_can_be_disabled(tmp_path):
    with TestClient(create_app(settings(tmp_path, enable_demo=False))) as c:
        h = login(c, "olivia")
        assert c.post("/api/projects/demo", json={}, headers=h).status_code == 404
        assert c.get("/api/config").json()["demo_enabled"] is False


# ---------- migrations
def test_alembic_schema_matches_models(tmp_path):
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    from sqlalchemy import create_engine
    from api.main import run_migrations
    from core.models import Base
    from conftest import new_db_url
    url = new_db_url(tmp_path, "mig.db")
    run_migrations(url)
    with create_engine(url).connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []


def test_spa_static_serving(tmp_path):
    (tmp_path / "dist").mkdir(); (tmp_path / "dist" / "index.html").write_text("<html>app</html>")
    (tmp_path / "dist" / "a.js").write_text("x=1"); (tmp_path / "secret.txt").write_text("nope")
    with TestClient(create_app(settings(tmp_path, static_dir=str(tmp_path / "dist")))) as c:
        assert c.get("/projects/3").text == "<html>app</html>"
        assert c.get("/a.js").text == "x=1"
        assert "nope" not in c.get("/../secret.txt").text and "nope" not in c.get("/%2e%2e/secret.txt").text
        assert c.get("/api/nothing").status_code in (401, 404)


@pytest.mark.parametrize("value", ["https://app.example.com", "https://app.example.com/", " https://x.com , https://app.example.com/ "])
def test_cors_tolerates_trailing_slash_and_spaces(tmp_path, monkeypatch, value):
    monkeypatch.setenv("CORS_ORIGINS", value); monkeypatch.setenv("DEV_PASSWORD", PW)
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path/'c.db'}"); monkeypatch.setenv("EPM_MOCK_STATE_DIR", str(tmp_path / "m"))
    with TestClient(create_app()) as c:
        r = c.options("/api/auth/login", headers={"Origin": "https://app.example.com", "Access-Control-Request-Method": "POST",
                                                  "Access-Control-Request-Headers": "content-type"})
        assert r.status_code == 200 and r.headers["access-control-allow-origin"] == "https://app.example.com"


def test_cors_blocks_unlisted_origin(tmp_path, monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", "https://app.example.com"); monkeypatch.setenv("DEV_PASSWORD", PW)
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path/'c.db'}"); monkeypatch.setenv("EPM_MOCK_STATE_DIR", str(tmp_path / "m"))
    with TestClient(create_app()) as c:
        r = c.options("/api/auth/login", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
        assert "access-control-allow-origin" not in r.headers


@pytest.mark.parametrize("raw,expected", [
    ("postgres://u:p@h:5432/d", "postgresql+psycopg2://u:p@h:5432/d"),
    ("postgresql://u:p@h/d", "postgresql+psycopg2://u:p@h/d"),
    ('"postgresql://u:p@h/d" ', "postgresql+psycopg2://u:p@h/d"),
    ("postgresql+psycopg2://u:p@h/d", "postgresql+psycopg2://u:p@h/d"),
    ("sqlite:///x.db", "sqlite:///x.db"), ("", "")])
def test_database_url_normalised(raw, expected):
    from api.settings import normalize_db_url
    assert normalize_db_url(raw) == expected


# ---------- create-project hardening
LIVE = {"connector": "live", "url": "https://acme-test.epm.us-phoenix-1.ocs.oraclecloud.com", "user": "svc.migration",
        "password_file_env": "EPM_SOURCE_PWF", "secret_env": "EPM_SOURCE_SECRET", "identity_domain": "idcs-acme"}
MOCK_T = {"connector": "mock", "profile": "empty_target"}


def create(c, h, source, target=MOCK_T, **extra):
    return c.post("/api/projects", json={"name": "P", "source": source, "target": target, **extra}, headers=h["olivia"])


def test_live_project_can_be_created_and_is_stored_without_secrets(client, H):
    r = create(client, H, LIVE, client="Acme", owner="olivia", planned_date="2026-12-01")
    assert r.status_code == 201, r.text
    src = r.json()["source"]
    assert src["connector"] == "live" and src["password_file_env"] == "EPM_SOURCE_PWF" and "password" not in str(src).lower().replace("password_file_env", "")


@pytest.mark.parametrize("env", ["DATABASE_URL", "JWT_SECRET", "epm_lower", "EPM_", "EPM_X;rm", "EPM_SOURCE_PWF"])
def test_secret_env_must_be_epm_prefixed_and_distinct(client, H, env):
    assert create(client, H, {**LIVE, "secret_env": env}).status_code == 422


@pytest.mark.parametrize("field,val", [("application", "../x"), ("plan_type", "a/b"), ("base_snapshot", "x;y"), ("auth_scheme", "digest")])
def test_live_rest_options_validated(client, H, field, val):
    assert create(client, H, {**LIVE, field: val}).status_code == 422


def test_live_rest_options_round_trip(client, H):
    r = create(client, H, {**LIVE, "application": "Vision", "plan_type": "Plan1", "auth_scheme": "bearer", "base_snapshot": "Artifact Snapshot"})
    assert r.status_code == 201 and r.json()["source"]["application"] == "Vision" and r.json()["source"]["auth_scheme"] == "bearer"


@pytest.mark.parametrize("env", ["DATABASE_URL", "JWT_SECRET", "epm_lower", "EPM_", "EPM_X Y", "EPM_$(id)", "PATH"])
def test_password_file_env_must_be_epm_prefixed(client, H, env):
    assert create(client, H, {**LIVE, "password_file_env": env}).status_code == 422


@pytest.mark.parametrize("url", [
    "http://acme.oraclecloud.com", "https://169.254.169.254", "https://10.0.0.5", "https://localhost", "https://evil.example.com",
    "https://acme.oraclecloud.com.evil.com", "https://u:p@acme.oraclecloud.com", "https://acme.oraclecloud.com:8443",
    "https://[::1]", "https://oraclecloud.com.attacker.io"])
def test_live_url_ssrf_guard(client, H, url):
    assert create(client, H, {**LIVE, "url": url}).status_code == 422


def test_live_rejects_faults_user_injection_and_unknown_fields(client, H):
    assert create(client, H, {**LIVE, "faults": {"auth_fail": True}}).status_code == 422
    assert create(client, H, {**LIVE, "user": "a b;rm -rf"}).status_code == 422
    assert create(client, H, {**LIVE, "extra_field": 1}).status_code == 422


def test_create_settings_are_restricted_to_known_fields(client, H):
    assert create(client, H, {"connector": "mock", "profile": "clean"}, settings={"approval_floor": {"x": "2999"}}).status_code == 422
    ok = create(client, H, {"connector": "mock", "profile": "clean"}, settings={"rollback_plan": "restore snapshot", "data_scope": "full"})
    assert ok.status_code == 201 and ok.json()["settings"]["rollback_plan"] == "restore snapshot"


def test_host_suffix_allow_list_is_configurable_and_exposed(tmp_path):
    with TestClient(create_app(settings(tmp_path, epm_host_suffixes=(".corp-epm.example.com",)))) as c:
        h = {"Authorization": f"Bearer {c.post('/api/auth/login', json={'username': 'olivia', 'password': PW}).json()['access_token']}"}
        assert c.get("/api/config").json()["epm_host_suffixes"] == [".corp-epm.example.com"]
        body = lambda u: {"name": "P", "source": {**LIVE, "url": u}, "target": MOCK_T}
        assert c.post("/api/projects", json=body("https://a.corp-epm.example.com"), headers=h).status_code == 201
        assert c.post("/api/projects", json=body("https://a.oraclecloud.com"), headers=h).status_code == 422


def test_approver_cannot_create_even_with_valid_body(client, H):
    r = client.post("/api/projects", json={"name": "P", "source": LIVE, "target": MOCK_T}, headers=H["alan"])
    assert r.status_code == 403


def test_form_style_payload_with_blank_profile_is_accepted_for_live(client, H):
    """Regression: the UI sends profile "" for live environments; this used to be a 422."""
    r = create(client, H, {**LIVE, "profile": "", "version": ""}, target={**MOCK_T, "url": "", "user": "", "password_file_env": "", "secret_env": ""})
    assert r.status_code == 201, r.text
    assert "profile" not in r.json()["source"] or not r.json()["source"]["profile"]


# ---------- project editing
def patch(c, h, pid, body, who="olivia"):
    return c.patch(f"/api/projects/{pid}", json=body, headers=h[who])


def discover(c, h, pid):
    c.post(f"/api/projects/{pid}/connectivity", headers=h["olivia"]); c.post(f"/api/projects/{pid}/inventory", headers=h["olivia"])
    return c.post(f"/api/projects/{pid}/assess", headers=h["olivia"]).json()


def test_descriptive_fields_editable_without_invalidating_anything(client, H):
    pid = demo(client, H)
    r = patch(client, H, pid, {"name": "Renamed", "client": "NewCo", "owner": "amy", "planned_date": "2027-01-15"})
    assert r.status_code == 200 and r.json()["name"] == "Renamed" and r.json()["planned_date"] == "2027-01-15"
    d = client.get(f"/api/projects/{pid}", headers=H["olivia"]).json()
    assert d["gate"]["allowed"] and d["readiness"]["status"] == "GREEN"          # untouched
    aud = client.get(f"/api/projects/{pid}/audit", headers=H["olivia"]).json()["entries"]
    upd = next(e for e in aud if e["action"] == "project.update")
    assert upd["details"]["changed"] == ["client", "name", "owner", "planned_date"]


def test_noop_edit_writes_no_audit_entry(client, H):
    pid = demo(client, H)
    before = len(client.get(f"/api/projects/{pid}/audit", headers=H["olivia"]).json()["entries"])
    assert patch(client, H, pid, {"name": client.get(f"/api/projects/{pid}", headers=H["olivia"]).json()["project"]["name"]}).status_code == 200
    assert len(client.get(f"/api/projects/{pid}/audit", headers=H["olivia"]).json()["entries"]) == before


def test_environment_change_invalidates_assessment_and_forces_rediscovery(client, H):
    pid = demo(client, H)
    client.post(f"/api/projects/{pid}/plan", headers=H["olivia"])
    assert patch(client, H, pid, {"source": {"connector": "mock", "profile": "issues", "version": "25.09"}}).status_code == 200
    d = client.get(f"/api/projects/{pid}", headers=H["olivia"]).json()
    assert d["gate"]["allowed"] is False and d["gate"]["stale"] and d["readiness"] is None
    assert [x for x in d["lifecycle"] if x["key"] == "readiness"][0]["state"] == "PENDING"
    assert client.get(f"/api/projects/{pid}/steps", headers=H["olivia"]).json() == []            # plan discarded
    assert client.get(f"/api/projects/{pid}/readiness", headers=H["olivia"]).json()["stale"] is True
    # cannot re-assess on stale evidence, and cannot plan/execute
    r = client.post(f"/api/projects/{pid}/assess", headers=H["olivia"])
    assert r.status_code == 409 and "run connectivity and inventory" in r.json()["detail"]
    assert client.post(f"/api/projects/{pid}/plan", headers=H["olivia"]).status_code == 409
    # after fresh discovery the NEW profile (compatibility issues) is what gets assessed -> proves simulated state was reset
    res = discover(client, H, pid)
    assert res["status"] == "RED" and any("no_blocking_artifacts" in b for b in res["blockers"])
    assert client.get(f"/api/projects/{pid}/readiness", headers=H["olivia"]).json()["stale"] is False


def test_partial_discovery_is_not_enough(client, H):
    pid = demo(client, H)
    patch(client, H, pid, {"target": {"connector": "mock", "profile": "empty_target", "version": "25.11"}})
    client.post(f"/api/projects/{pid}/connectivity", headers=H["olivia"])           # connectivity only, no inventory
    assert client.post(f"/api/projects/{pid}/assess", headers=H["olivia"]).status_code == 409
    client.post(f"/api/projects/{pid}/inventory", headers=H["olivia"])
    assert client.post(f"/api/projects/{pid}/assess", headers=H["olivia"]).json()["status"] == "GREEN"


def test_stale_step_approval_does_not_survive_an_environment_change(client, H):
    pid = demo(client, H)
    client.post(f"/api/projects/{pid}/plan", headers=H["olivia"])
    wait_job(client, client.post(f"/api/projects/{pid}/execute", json={"mode": "all"}, headers=H["olivia"]).json()["id"], H["olivia"])
    assert client.post(f"/api/projects/{pid}/approvals", json={"subject": "step:import_snapshot"}, headers=H["alan"]).status_code == 201
    # execution has started -> environments locked, nothing invalidated
    assert patch(client, H, pid, {"target": {"connector": "mock", "profile": "empty_target", "version": "26.01"}}).status_code == 409


def test_old_approvals_are_voided_when_a_never_executed_plan_is_rebuilt(client, H):
    """Approve before any step ran (allowed), change environment, rebuild: the approval must not carry over."""
    from core.models import Step
    pid = demo(client, H)
    client.post(f"/api/projects/{pid}/plan", headers=H["olivia"])
    assert client.post(f"/api/projects/{pid}/approvals", json={"subject": "step:import_snapshot"}, headers=H["alan"]).status_code == 201
    patch(client, H, pid, {"target": {"connector": "mock", "profile": "empty_target", "version": "25.12"}})
    discover(client, H, pid)
    client.post(f"/api/projects/{pid}/plan", headers=H["olivia"])
    with client.app.state.wb.session() as s:
        wbk = client.app.state.wb
        assert wbk._valid_approval(s, wbk._project(s, pid), "step:import_snapshot") is None
    steps = {x["key"]: x for x in client.get(f"/api/projects/{pid}/steps", headers=H["olivia"]).json()}
    assert steps["backup_source"]["state"] == "READY" and steps["import_snapshot"]["state"] == "BLOCKED"


def test_edit_blocked_while_job_active_and_for_wrong_roles(client, H):
    from core.models import Job
    pid = demo(client, H)
    env = {"connector": "mock", "profile": "issues", "version": "25.09"}
    assert patch(client, H, pid, {"source": env}, who="alan").status_code == 403
    with client.app.state.wb.session() as s: s.add(Job(project_id=pid, mode="all", actor="x", status="RUNNING"))
    r = patch(client, H, pid, {"source": env})
    assert r.status_code == 409 and "job" in r.json()["detail"]
    assert patch(client, H, pid, {"name": "still ok while job runs"}).status_code == 200      # descriptive edits are harmless


def test_edit_applies_the_same_environment_guards_as_create(client, H):
    pid = demo(client, H)
    for bad in ({**LIVE, "url": "https://169.254.169.254"}, {**LIVE, "password_file_env": "DATABASE_URL"}, {**LIVE, "url": "https://evil.example.com"}):
        assert patch(client, H, pid, {"source": bad}).status_code == 422
    assert patch(client, H, pid, {"settings": {"remediation_approved": True}}).status_code == 422     # no side door
    assert patch(client, H, pid, {"name": ""}).status_code == 422
    assert patch(client, H, 9999, {"name": "x"}).status_code == 404
    assert patch(client, H, pid, {"source": LIVE}).status_code == 200                                      # valid live edit is fine
