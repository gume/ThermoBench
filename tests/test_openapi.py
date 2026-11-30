"""The API describes itself: OpenAPI, scenario schema and the component catalogue."""
from thermobench.component import component_types
from thermobench.openapi import QUICKSTART_SCENARIO


def test_openapi_document(api_client):
    r = api_client.get("/api/openapi.json")
    assert r.status_code == 200
    spec = r.get_json()
    assert spec["openapi"].startswith("3.0")
    assert spec["info"]["title"] == "ThermoBench simulator API"
    # the paths a client needs to get from zero to a running scenario
    for path in ("/api/component-types", "/api/scenario/schema", "/api/scenario",
                 "/api/sim/start", "/api/components", "/api/components/{cid}/controls/{name}",
                 "/api/sensors", "/api/diagram.svg", "/api/guides", "/api/guides/{name}"):
        assert path in spec["paths"], path
    assert "post" in spec["paths"]["/api/scenario"]
    # the quick start explains the workflow
    description = spec["info"]["description"]
    for phrase in ("Build your own scenario", "Upload and run it",
                   "Find the controls and sensors"):
        assert phrase in description
    # schemas referenced by the operations exist
    schemas = spec["components"]["schemas"]
    for name in ("Scenario", "ScenarioSummary", "ComponentType", "SensorMap", "Error"):
        assert name in schemas


def test_swagger_ui(api_client):
    r = api_client.get("/docs")
    assert r.status_code == 200
    assert b"SwaggerUIBundle" in r.data
    assert b"/api/openapi.json" in r.data
    # alias under the API prefix
    assert api_client.get("/api/docs").status_code == 200


def test_component_types_catalogue(api_client):
    r = api_client.get("/api/component-types")
    j = r.get_json()
    assert j["ok"] is True
    assert set(j["types"]) == set(component_types())
    mixer = j["types"]["mixer"]
    assert "pulse_open" in mixer["controls"]
    assert mixer["controls"]["pulse_open"]["momentary"] is True
    assert "supply_temp" in mixer["sensors"]
    assert "hot_temp" in mixer["input_ports"]
    assert "before_pump" in mixer["params"]


def test_scenario_schema(api_client):
    r = api_client.get("/api/scenario/schema")
    assert r.status_code == 200
    schema = r.get_json()
    assert schema["title"] == "ThermoBench scenario"
    assert "components" in schema["properties"]
    assert "mqtt" in schema["properties"]
    assert schema["$defs"]["Component"]["properties"]["type"]["enum"] == sorted(
        component_types())
    catalogue = schema["x-component-types"]
    assert set(catalogue) == set(component_types())
    # the boiler documented in the schema carries its controls
    assert "setpoint" in catalogue["boiler"]["controls"]


def test_the_documented_quickstart_scenario_is_valid_and_runs(api_client):
    """The example in the spec must load, start and produce heat (docs cannot drift)."""
    r = api_client.post("/api/scenario", data=QUICKSTART_SCENARIO,
                        content_type="text/yaml", query_string={"run": "0"})
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["name"] == "my_house"
    api_client.post("/api/sim/step", json={"steps": 120})
    sensors = api_client.get("/api/sensors").get_json()["sensors"]
    assert sensors["boiler1.supply_temp"] > 20.0
    assert sensors["room1.temperature"] > 18.0
    # it is the same text the spec shows to clients
    spec = api_client.get("/api/openapi.json").get_json()
    assert QUICKSTART_SCENARIO.strip() in spec["info"]["description"]
