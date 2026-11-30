"""Tests for the L0 runtime agent (file API, upload, upload-tar, safety)."""
import io
import tarfile

import pytest

from runtime.agent import create_app


@pytest.fixture
def sandbox(tmp_path):
    (tmp_path / "scenarios").mkdir()
    (tmp_path / "scenarios" / "demo.yaml").write_text("name: x\n")
    (tmp_path / "thermobench").mkdir()
    (tmp_path / "thermobench" / "__init__.py").write_text("# pkg\n")
    (tmp_path / "secret.txt").write_text("hello world\n")
    return tmp_path


@pytest.fixture
def client(sandbox):
    app = create_app(tb_home=sandbox, mode="offline",
                     sim_url="http://127.0.0.1:9", shot_url="")
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def test_health(client, sandbox):
    j = client.get("/rapi/health").get_json()
    assert j["ok"] is True
    assert j["mode"] == "offline"
    assert j["tb_home"] == str(sandbox)
    assert j["host_dir"] == str(sandbox)  # offline: no container indirection
    assert j["default_apps"] == ["simulator", "edge"]   # core app + the single door
    assert j["apps"] == []                # nothing deployed in this sandbox
    assert j["available"] == []           # no apps/ folder either


def test_status_in_offline_mode_is_explicit(client):
    r = client.get("/rapi/status")
    j = r.get_json()
    assert j["ok"] is True
    assert j["mode"] == "offline"
    assert j["stack"]["containers"] == []
    assert "docker is not reachable" in j["stack"]["error"]
    assert "error" in j["simulator"]  # sim_url unreachable in tests


def test_files_listing_and_read(client, sandbox):
    j = client.get("/rapi/files?path=").get_json()
    names = [e["name"] for e in j["entries"]]
    assert "scenarios" in names and "secret.txt" in names

    j = client.get("/rapi/files?path=scenarios").get_json()
    assert j["entries"][0]["name"] == "demo.yaml"

    r = client.get("/rapi/file?path=secret.txt")
    j = r.get_json()
    assert j["content"] == "hello world\n"

    r = client.get("/rapi/file?path=secret.txt&download=1")
    assert r.status_code == 200
    assert r.data == b"hello world\n"


def test_path_traversal_blocked(client):
    assert client.get("/rapi/file?path=../outside.txt").status_code == 403
    assert client.get("/rapi/file?path=/etc/passwd").status_code in (403, 404)
    assert client.get("/rapi/files?path=../../..").status_code == 403
    assert client.post("/rapi/upload?path=../evil.txt", data=b"x").status_code == 403


def test_upload_and_missing(client):
    r = client.post("/rapi/upload?path=newdir/a.txt", data=b"abc")
    assert r.get_json()["ok"] is True
    assert (client.application.config["TB_HOME"] / "newdir" / "a.txt").read_bytes() == b"abc"
    assert client.get("/rapi/file?path=missing.txt").status_code == 404


def test_upload_tar_roundtrip(client, sandbox):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, content in [("pkg/mod.py", b"print(1)\n"), ("pkg/sub/deep.py", b"x=2\n")]:
            ti = tarfile.TarInfo(name)
            ti.size = len(content)
            tf.addfile(ti, io.BytesIO(content))
        # malicious members must be skipped
        evil = tarfile.TarInfo("../evil.txt")
        evil.size = 3
        tf.addfile(evil, io.BytesIO(b"bad"))
    r = client.post("/rapi/upload-tar", data=buf.getvalue(),
                    content_type="application/gzip")
    j = r.get_json()
    assert j["ok"] is True
    assert j["files_written"] == 2
    assert (sandbox / "pkg" / "mod.py").read_bytes() == b"print(1)\n"
    assert (sandbox / "pkg" / "sub" / "deep.py").exists()
    assert not (sandbox.parent / "evil.txt").exists()


def test_upload_tar_rejects_non_tar(client):
    r = client.post("/rapi/upload-tar", data=b"not a tar")
    assert r.status_code == 400


def test_upload_tar_normalizes_permissions(client, sandbox):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, content, mode in [("notes.txt", b"x", 0o600), ("bin/tbctl", b"#!/bin/sh\n", 0o600)]:
            ti = tarfile.TarInfo(name)
            ti.size = len(content)
            ti.mode = mode
            tf.addfile(ti, io.BytesIO(content))
    client.post("/rapi/upload-tar", data=buf.getvalue(), content_type="application/gzip")
    assert (sandbox / "notes.txt").stat().st_mode & 0o777 == 0o644
    assert (sandbox / "bin" / "tbctl").stat().st_mode & 0o777 == 0o755


def test_screenshot_503_without_module(client):
    r = client.get("/rapi/screenshot?url=http://localhost:8080/")
    assert r.status_code == 503


def test_rapi_test_reports_failure_when_compose_unavailable(sandbox):
    # docker mode but the sandbox is not a compose project -> the agent must
    # report a clean failure instead of crashing or hanging
    app = create_app(tb_home=sandbox, mode="docker", sim_url="http://127.0.0.1:9", shot_url="")
    app.config["TESTING"] = True
    with app.test_client() as c:
        r = c.post("/rapi/test")
        j = r.get_json()
        assert j["ok"] is False
        assert j["returncode"] != 0
        assert "host path" in j["output"]


def test_logs_need_docker(client):
    r = client.get("/rapi/logs?service=simulator")
    assert r.status_code == 503
    assert "docker" in r.get_json()["error"]


def test_ha_status_offline(client, sandbox):
    j = client.get("/rapi/ha").get_json()
    assert j["ok"] is True
    assert j["reachable"] is False        # no Home Assistant in this sandbox
    assert j["onboarded"] is False
    assert j["config_dir"] == str(sandbox / "volumes" / "homeassistant")
    assert "heatpumpsn" in j["scripts"]


def test_ha_scripts_listing(client):
    j = client.get("/rapi/ha/scripts").get_json()
    names = [s["name"] for s in j["scripts"]]
    # wire is the whole chain; the rest are the individual steps
    assert names == ["wire", "mqtt", "bridge", "heatpumpsn", "mcp", "onboard"]
    assert all(s["description"] for s in j["scripts"])


def test_ha_script_without_token_is_a_400(client):
    r = client.post("/rapi/ha/scripts/mqtt", json={})
    assert r.status_code == 400
    assert "token" in r.get_json()["error"]


def test_ha_start_without_module_is_a_400(client):
    r = client.post("/rapi/ha/start")
    assert r.status_code == 400
    assert r.get_json()["ok"] is False


def test_ha_mcp_status_offline(client):
    j = client.get("/rapi/ha/mcp").get_json()
    assert j["ok"] is True
    assert j["installed"] is False          # nothing installed in this sandbox
    assert j["transport"] == "streamable-http"
    assert j["url"] == "http://ha.localhost:8090/api/mcp"
    assert j["token_set"] is False


def test_ha_mcp_status_can_hide_the_token(client):
    j = client.get("/rapi/ha/mcp?reveal=0").get_json()
    assert "token" not in j and "headers" not in j


# ---- every tbctl operation has an API form ------------------------------------
def test_delete_file_round_trip(client, sandbox):
    """The cleanup counterpart of /rapi/upload (used by scripts/api-smoke.sh)."""
    assert client.post("/rapi/upload?path=state/scratch.txt", data=b"x").status_code == 200
    assert (sandbox / "state" / "scratch.txt").read_text() == "x"
    j = client.delete("/rapi/file?path=state/scratch.txt").get_json()
    assert j == {"ok": True, "removed": "state/scratch.txt"}
    assert not (sandbox / "state" / "scratch.txt").exists()
    assert client.delete("/rapi/file?path=state/scratch.txt").status_code == 404
    assert client.delete("/rapi/file?path=../etc/passwd").status_code == 403


def test_install_needs_docker_and_a_deployed_app(client):
    """/rapi/install builds the deployed set; it never invents one."""
    r = client.post("/rapi/install")
    assert r.status_code == 503           # offline: no docker here
    r = client.post("/rapi/refresh")
    assert r.status_code == 409           # and nothing is deployed
    assert "POST /rapi/deploy" in r.get_json()["error"]


def test_every_rapi_route_is_in_the_openapi_document(client):
    """No endpoint without documentation: the smoke script and the docs rely on it."""
    spec = client.get("/rapi/openapi.json").get_json()
    documented = spec["paths"]
    missing = []
    for rule in client.application.url_map.iter_rules():
        if not str(rule).startswith("/rapi"):
            continue
        path = rule.rule
        for converter in ("<path:path>", "<path:name>", "<name>", "<service>", "<cid>"):
            path = path.replace(converter, "{name}")
        for method in rule.methods - {"HEAD", "OPTIONS"}:
            entry = documented.get(path)
            if not entry or method.lower() not in entry:
                missing.append(f"{method} {path}")
    assert not missing, f"undocumented routes: {sorted(set(missing))}"
