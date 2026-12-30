"""REST client + inventory against a documentation-faithful fake Oracle server. NOT a real Oracle environment."""
import pytest
from connectors.base import ConnectorError
from connectors.oracle_rest import OracleRestClient, collect_inventory, count_leaves
from fake_oracle import FakeOracle


@pytest.fixture
def fake():
    f = FakeOracle().start(); yield f; f.stop()


def client(f, **kw):
    kw = {"secret": f.secret, "poll_interval": 0, "sleep": lambda s: None, **kw}
    return OracleRestClient(f.base, kw.pop("user", f.user), kw.pop("secret"), **kw)


def test_basic_and_bearer_auth(fake):
    assert client(fake).get("/HyperionPlanning/rest/")["items"]
    assert client(fake, scheme="bearer").get("/HyperionPlanning/rest/")["items"]
    fake.domain = "idm"
    assert client(fake, identity_domain="idm").get("/HyperionPlanning/rest/")["items"]


def test_bad_secret_is_auth_and_not_leaked(fake):
    with pytest.raises(ConnectorError) as e: client(fake, secret="WRONG-SECRET").get("/HyperionPlanning/rest/")
    assert e.value.kind == "AUTH" and "WRONG-SECRET" not in str(e.value)


def test_missing_secret_is_auth(fake):
    with pytest.raises(ConnectorError) as e: client(fake, secret="").get("/x")
    assert e.value.kind == "AUTH"


def test_403_404_500_classified(fake):
    fake.fail = {"/a": 403, "/b": 500}
    c = client(fake)
    for path, kind in (("/a", "AUTH"), ("/nope", "NOT_FOUND"), ("/b", "ORACLE_ERROR")):
        with pytest.raises(ConnectorError) as e: c.get(path)
        assert e.value.kind == kind


def test_get_retries_503_but_post_does_not(fake):
    fake.flaky = {"/HyperionPlanning/rest/": 2}
    assert client(fake).get("/HyperionPlanning/rest/")
    fake.fail = {"/interop/rest/v2/migration/snapshots/repeatexport": 503}
    n0 = len(fake.requests)
    with pytest.raises(ConnectorError): client(fake).post("/interop/rest/v2/migration/snapshots/repeatexport", {})
    assert len(fake.requests) - n0 == 1


def test_connection_refused_is_connectivity():
    c = OracleRestClient("http://127.0.0.1:1", "u", "s", sleep=lambda s: None, timeout=(1, 1))
    with pytest.raises(ConnectorError) as e: c.get("/x")
    assert e.value.kind == "CONNECTIVITY"


def test_cross_host_job_link_refused(fake):
    fake.redirect_job_to = "https://evil.example.com/steal"
    with pytest.raises(ConnectorError) as e:
        client(fake).wait_job(client(fake).post("/interop/rest/v2/migration/snapshots/repeatexport",
                                                {"snapshotName": "a", "targetSnapshotName": "b"}), "x")
    assert e.value.kind == "UNSUPPORTED"
    assert not any("evil" in r[1] for r in fake.requests)


def test_job_polling_success_failure_timeout(fake):
    c = client(fake)
    body = {"snapshotName": "Artifact Snapshot", "targetSnapshotName": "S1"}
    assert c.wait_job(c.post("/interop/rest/v2/migration/snapshots/repeatexport", body), "x")["status"] == 0
    polls = [r for r in fake.requests if r[1].endswith("/status/migration/1")]
    assert len(polls) == 3  # -1, -1, 0
    fake.job_final = 8
    with pytest.raises(ConnectorError) as e: c.wait_job(c.post("/interop/rest/v2/migration/snapshots/repeatexport", body), "x")
    assert e.value.kind == "ORACLE_ERROR" and "Invalid input" in str(e.value)
    fake.job_final, fake.jobs["1"] = 0, 10 ** 6
    slow = client(fake, poll_timeout=0)
    started = slow.post("/interop/rest/v2/migration/snapshots/repeatexport", body); fake.jobs["1"] = 10 ** 6
    with pytest.raises(ConnectorError) as e: slow.wait_job(started, "x")
    assert e.value.kind == "TIMEOUT"


def test_http200_failure_status_is_error(fake):
    with pytest.raises(ConnectorError) as e:
        client(fake).post("/interop/rest/v2/migration/snapshots/repeatexport", {"snapshotName": "a"})
    assert e.value.kind == "ORACLE_ERROR"


def test_count_leaves():
    assert count_leaves([{"type": "Folder", "children": [{"type": "x"}, {"type": "y"}]}, {"type": "z"}, {"type": "Folder"}]) == 3


def test_inventory_full(fake):
    inv = collect_inventory(client(fake), {"plan_type": "Plan1"})
    assert inv["application"] == "Vision" and inv["application_exists"] and inv["product"] == "PLANNING"
    assert inv["counts"]["dimensions"] == 230          # paginated across 3 pages
    assert inv["counts"]["substitution_variables"] == 2
    assert inv["counts"]["artifacts: Dimensions"] == 3 and inv["counts"]["artifacts: Forms"] == 1
    assert "users" in inv["not_collected"] and inv["control_totals"] == {} and inv["extraction_errors"] == []


def test_inventory_empty_environment_and_multi_app(fake):
    fake.apps = []
    inv = collect_inventory(client(fake), {})
    assert inv["application_exists"] is False and inv["extraction_errors"] == []
    fake.apps = [{"name": "A"}, {"name": "B"}]
    inv = collect_inventory(client(fake), {})
    assert not inv["application_exists"] and any("set 'application'" in x for x in inv["extraction_errors"])
    assert collect_inventory(client(fake), {"application": "B"})["application"] == "B"


def test_inventory_partial_failure_recorded_not_hidden(fake):
    fake.fail = {"/interop/rest/v2/migration/categories/list": 500}
    inv = collect_inventory(client(fake), {})
    assert inv["application_exists"] and any("artifact categories" in x for x in inv["extraction_errors"])


def test_inventory_auth_failure_raises(fake):
    with pytest.raises(ConnectorError) as e: collect_inventory(client(fake, secret="bad"), {})
    assert e.value.kind == "AUTH"
