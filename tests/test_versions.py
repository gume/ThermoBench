"""App versions: what each app is, what is installed, and what needs a rebuild.

Every app carries a `version` in its `app.json`. The agent remembers the version it
built each container from (`state/apps.json`), so `GET /rapi/versions` can say "this
is stale" without guessing, `POST /rapi/upgrade` can rebuild just the stale ones, and
the admin dashboard can show the whole picture.
"""
import json
import re
from pathlib import Path

import pytest

from runtime.agent import AGENT_VERSION, create_app

ROOT = Path(__file__).resolve().parents[1]


def make_sandbox(tmp_path, versions=("2.0.0", "1.0.0"), installed="1.0.0",
                 deployed=("simulator",)):
    for name, version in zip(("simulator", "mqtt"), versions):
        d = tmp_path / "apps" / name
        d.mkdir(parents=True)
        (d / "app.json").write_text(json.dumps({
            "name": name, "version": version, "kind": "core" if name == "simulator" else "service",
            "description": f"the {name} app", "services": [name]}))
        (d / "docker-compose.yml").write_text("services: {}\n")
    (tmp_path / "docker-compose.yml").write_text("name: thermobench\nservices: {}\n")
    state = tmp_path / "state"
    state.mkdir()
    (state / "apps.json").write_text(json.dumps({
        "deployed": list(deployed), "versions": {n: installed for n in deployed}}))
    return tmp_path


@pytest.fixture
def client(tmp_path):
    app = create_app(tb_home=make_sandbox(tmp_path), mode="offline",
                     sim_url="http://127.0.0.1:9", shot_url="", apps=["simulator"])
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


# ---- the versions themselves ------------------------------------------------------
def test_every_shipped_app_has_a_version():
    apps = sorted(p for p in (ROOT / "apps").iterdir() if (p / "app.json").is_file())
    assert apps, "no apps found"
    for app_dir in apps:
        meta = json.loads((app_dir / "app.json").read_text())
        version = meta.get("version")
        assert version, f"apps/{app_dir.name}/app.json has no version"
        assert re.fullmatch(r"\d+\.\d+\.\d+", version), (app_dir.name, version)


def test_the_runtime_version_is_its_own():
    assert re.fullmatch(r"\d+\.\d+\.\d+", AGENT_VERSION)


def test_health_reports_the_runtime_version(client):
    j = client.get("/rapi/health").get_json()
    assert j["version"] == AGENT_VERSION


# ---- what is stale ----------------------------------------------------------------
def test_an_app_built_from_another_version_is_stale(client):
    j = client.get("/rapi/versions").get_json()
    assert j["ok"] is True
    assert j["runtime"]["version"] == AGENT_VERSION
    apps = {a["name"]: a for a in j["apps"]}
    assert apps["simulator"]["version"] == "2.0.0"          # available
    assert apps["simulator"]["installed"] == "1.0.0"        # built earlier
    assert apps["simulator"]["up_to_date"] is False
    assert apps["mqtt"]["up_to_date"] is None               # not deployed: neither
    assert j["stale"] == ["simulator"]


def test_an_app_at_the_same_version_is_current(tmp_path):
    app = create_app(tb_home=make_sandbox(tmp_path, installed="2.0.0"), mode="offline",
                     sim_url="http://127.0.0.1:9", shot_url="", apps=["simulator"])
    with app.test_client() as c:
        j = c.get("/rapi/versions").get_json()
    assert j["stale"] == []
    assert {a["name"]: a for a in j["apps"]}["simulator"]["up_to_date"] is True


def test_an_app_deployed_before_versions_existed_is_stale(tmp_path):
    """The first upgrade after this change has to rebuild everything once."""
    app = create_app(tb_home=make_sandbox(tmp_path, installed=""), mode="offline",
                     sim_url="http://127.0.0.1:9", shot_url="", apps=["simulator"])
    with app.test_client() as c:
        j = c.get("/rapi/versions").get_json()
    assert j["stale"] == ["simulator"]
    assert {a["name"]: a for a in j["apps"]}["simulator"]["installed"] is None


def test_the_app_listing_shows_available_and_installed(client):
    apps = {a["name"]: a for a in client.get("/rapi/apps").get_json()["apps"]}
    assert apps["simulator"]["version"] == "2.0.0"
    assert apps["simulator"]["installed"] == "1.0.0"
    assert apps["mqtt"]["installed"] is None


# ---- upgrading -------------------------------------------------------------------
def test_upgrade_deploys_the_stale_set(client):
    j = client.post("/rapi/upgrade", json={}).get_json()
    assert j["ok"] is True
    assert j["upgraded"] == ["simulator"]
    # offline: the source is refreshed but no container is built, so it stays stale
    assert j["results"][0]["note"].startswith("offline mode")
    assert j["versions"]["stale"] == ["simulator"]


def test_upgrade_can_be_pointed_at_named_apps(client):
    j = client.post("/rapi/upgrade", json={"apps": ["mqtt"]}).get_json()
    assert j["upgraded"] == ["mqtt"]


def test_upgrade_reports_unknown_apps_instead_of_failing(client):
    j = client.post("/rapi/upgrade", json={"apps": ["ghost"]}).get_json()
    assert j["upgraded"] == []
    assert j["skipped"] == [{"app": "ghost", "reason": "unknown app"}]


def test_upgrading_nothing_is_not_an_error(tmp_path):
    app = create_app(tb_home=make_sandbox(tmp_path, installed="2.0.0"), mode="offline",
                     sim_url="http://127.0.0.1:9", shot_url="", apps=["simulator"])
    with app.test_client() as c:
        j = c.post("/rapi/upgrade", json={}).get_json()
    assert j["ok"] is True and j["upgraded"] == []


# ---- the admin dashboard ----------------------------------------------------------
def test_the_admin_page_is_served_by_the_agent(client):
    r = client.get("/rapi/admin")
    assert r.status_code == 200
    assert r.mimetype == "text/html"
    page = r.get_data(as_text=True)
    assert "ThermoBench admin" in page
    assert r.headers["Cache-Control"] == "no-store"


def test_the_admin_page_reads_the_endpoints_it_claims_to(client):
    page = client.get("/rapi/admin").get_data(as_text=True)
    for needle in ("/rapi/versions", "/rapi/status", "/api/status", "/api/scenario",
                   "/api/history", "/api/commands"):
        assert needle in page, f"the admin page does not use {needle}"


def test_the_admin_page_needs_no_network_assets(client):
    """It is served through a tunnel to a headless host: everything must be inline."""
    page = client.get("/rapi/admin").get_data(as_text=True)
    assert "<script src" not in page
    assert "<link rel=\"stylesheet\"" not in page
    assert "https://" not in page


# ---- the catalogue: apps that are known but not installed ------------------------
def catalogue_sandbox(tmp_path):
    """What a fresh install looks like: a manifest for every app, code for none of
    them (install.sh installs the manifests, code arrives on deploy)."""
    for name, version in (("simulator", "1.2.0"), ("edge", "1.1.0"),
                          ("heatpumpsn", "1.0.0")):
        d = tmp_path / "apps" / name
        d.mkdir(parents=True)
        (d / "app.json").write_text(json.dumps({
            "name": name, "version": version, "kind": "service",
            "compose": f"apps/{name}/docker-compose.yml",
            "services": [name]}))
    edge = tmp_path / "apps" / "edge"
    (edge / "docker-compose.yml").write_text("services: {}\n")   # only edge has code
    (tmp_path / "docker-compose.yml").write_text("services: {}\n")
    state = tmp_path / "state"
    state.mkdir()
    (state / "apps.json").write_text(json.dumps({"deployed": ["edge"],
                                                "versions": {"edge": "1.1.0"}}))
    return tmp_path


def test_every_known_app_is_listed_even_without_its_code(tmp_path):
    app = create_app(tb_home=catalogue_sandbox(tmp_path), mode="offline",
                     sim_url="http://127.0.0.1:9", shot_url="", apps=["edge"])
    app.config["TESTING"] = True
    with app.test_client() as c:
        apps = {a["name"]: a for a in c.get("/rapi/apps").get_json()["apps"]}
    assert sorted(apps) == ["edge", "heatpumpsn", "simulator"]
    # a catalogue entry has a version to offer and nothing installed
    assert apps["heatpumpsn"]["version"] == "1.0.0"
    assert apps["heatpumpsn"]["deployed"] is False
    assert apps["heatpumpsn"]["installed"] is None


def test_the_versions_report_counts_catalogue_entries_as_not_installed(tmp_path):
    app = create_app(tb_home=catalogue_sandbox(tmp_path), mode="offline",
                     sim_url="http://127.0.0.1:9", shot_url="", apps=["edge"])
    app.config["TESTING"] = True
    with app.test_client() as c:
        report = c.get("/rapi/versions").get_json()
    by_name = {a["name"]: a for a in report["apps"]}
    assert by_name["edge"]["up_to_date"] is True
    assert by_name["simulator"]["up_to_date"] is None      # not installed, not stale
    assert report["stale"] == []


def test_a_catalogue_entry_is_told_apart_from_a_deployed_app(tmp_path):
    """The folder exists in both cases; only the declared compose file tells."""
    from runtime.agent import app_needs_code
    home = catalogue_sandbox(tmp_path)
    edge = {"compose": "apps/edge/docker-compose.yml"}
    heatpumpsn = {"compose": "apps/heatpumpsn/docker-compose.yml"}
    assert app_needs_code(home, edge) is False             # compose file is there
    assert app_needs_code(home, heatpumpsn) is True        # manifest only
    assert app_needs_code(home, {}) is False               # nothing declared
