"""Live connector: REST via a documentation-faithful fake Oracle HTTP server, EPM Automate via a fake command runner.
This is NOT a test against a real Oracle environment."""
import pytest
from connectors.epm_automate import LiveEpmConnector
from connectors.base import ConnectorError
from fake_oracle import FakeOracle

CFG = {"user": "svc", "password_file_env": "PWF", "secret_env": "SEC", "identity_domain": "idm"}
SRC = {"user": "srcsvc", "password_file_env": "SPWF", "secret_env": "SSEC"}


@pytest.fixture
def fake():
    f = FakeOracle(domain="idm").start(); yield f; f.stop()


def make(fake, cfg=None, rc_for=None, which=lambda b: "/usr/bin/epmautomate", env=None):
    calls = []
    def runner(cmd):
        calls.append(cmd[1:])
        return (1, "", "boom") if rc_for and cmd[1] == rc_for else (0, "ok", "")
    env = env or {"PWF": "/secure/t.epw", "SEC": fake.secret, "SPWF": "/secure/s.epw", "SSEC": fake.secret}
    c = LiveEpmConnector({"url": fake.base, **(cfg or CFG)}, runner=runner, env=env, which=which,
                         sleep=lambda s: None, poll_interval=0)
    return c, calls


def test_export_uses_repeatexport_and_polls(fake):
    c, calls = make(fake)
    r = c.export_snapshot("EPMWB_1")
    assert r == {"snapshot": "EPMWB_1", "based_on": "Artifact Snapshot"}
    body = [x for x in fake.requests if x[1].endswith("/repeatexport")][0][3]
    assert body == {"snapshotName": "Artifact Snapshot", "targetSnapshotName": "EPMWB_1"} and calls == []


def test_export_failure_surfaces_oracle_detail(fake):
    fake.job_final = 8
    c, _ = make(fake)
    with pytest.raises(ConnectorError, match="Invalid input"): c.export_snapshot("S")


def test_copy_runs_against_target_then_logs_out(fake):
    tgt, calls = make(fake)
    src, _ = make(fake, SRC)
    tgt.copy_snapshot_from(src, "EPMWB_1")
    assert calls == [["login", "svc", "/secure/t.epw", fake.base, "idm"],
                     ["copySnapshotFromInstance", "EPMWB_1", "srcsvc", "/secure/s.epw", fake.base],
                     ["logout"]]


def test_copy_failure_hints_maintenance_and_logs_out(fake):
    tgt, calls = make(fake, rc_for="copySnapshotFromInstance")
    src, _ = make(fake, SRC)
    with pytest.raises(ConnectorError) as e: tgt.copy_snapshot_from(src, "S")
    assert e.value.kind == "ORACLE_ERROR" and calls[-1] == ["logout"]


def test_copy_needs_live_source(fake):
    tgt, _ = make(fake)
    with pytest.raises(ConnectorError) as e: tgt.copy_snapshot_from(object(), "S")
    assert e.value.kind == "UNSUPPORTED"


def test_import_sequence_uses_documented_name_and_logs_out_on_failure(fake):
    c, calls = make(fake)
    c.import_snapshot("EPMWB_1")
    assert calls == [["login", "svc", "/secure/t.epw", fake.base, "idm"], ["importSnapshot", "EPMWB_1"], ["logout"]]
    c, calls = make(fake, rc_for="importSnapshot")
    with pytest.raises(ConnectorError) as e: c.import_snapshot("S")
    assert e.value.kind == "ORACLE_ERROR" and calls[-1] == ["logout"]


def test_login_failure_is_auth_and_missing_pwf_is_auth(fake):
    c, _ = make(fake, rc_for="login")
    with pytest.raises(ConnectorError) as e: c.import_snapshot("S")
    assert e.value.kind == "AUTH"
    c, calls = make(fake, env={"SEC": fake.secret})
    with pytest.raises(ConnectorError) as e: c.import_snapshot("S")
    assert e.value.kind == "AUTH" and calls == []


def test_download_upload_are_unsupported_not_faked(fake):
    c, _ = make(fake)
    for f in (lambda: c.download_snapshot("S", "/tmp"), lambda: c.upload_snapshot("f.zip")):
        with pytest.raises(ConnectorError) as e: f()
        assert e.value.kind == "UNSUPPORTED"


def test_connectivity_all_pass(fake):
    c, _ = make(fake)
    assert {r.name: r.status for r in c.check_connectivity()} == {
        "network": "PASS", "https": "FAIL", "authentication": "PASS", "epm_api": "PASS", "epm_automate": "PASS"}
    # (https FAIL is expected only because the local fake server is http)


def test_connectivity_bad_secret_and_missing_binary(fake):
    c, _ = make(fake, env={"PWF": "/p", "SEC": "wrong"}, which=lambda b: None)
    r = {x.name: x for x in c.check_connectivity()}
    assert r["authentication"].status == "FAIL" and r["epm_api"].status == "FAIL"
    assert r["epm_automate"].status == "FAIL" and "wrong" not in " ".join(x.detail for x in r.values())


def test_connectivity_unreachable():
    c = LiveEpmConnector({"url": "http://127.0.0.1:1", **CFG}, runner=lambda c: (0, "", ""), env={"SEC": "x"},
                         which=lambda b: None, sleep=lambda s: None)
    r = c.check_connectivity()
    assert [(x.name, x.status) for x in r] == [("network", "FAIL")]


def test_inventory_and_target_ready_come_from_rest(fake):
    c, _ = make(fake, {**CFG, "plan_type": "Plan1"})
    inv = c.get_inventory()
    assert inv["counts"]["dimensions"] == 230 and inv["application"] == "Vision"
    assert c.check_target_ready()["application_exists"] is True
    fake.apps = []
    assert c.check_target_ready()["application_exists"] is False


def test_secret_never_in_commands(fake):
    c, calls = make(fake)
    c.import_snapshot("S"); c.export_snapshot("S")
    assert fake.secret not in str(calls)
