"""The API describes itself: OpenAPI, scenario schema and the component catalogue."""
from thermobench.component import component_types


def test_openapi_document(api_client):
    r = api_client.get("/api/openapi.json")
    assert r.status_code == 200
    spec = r.get_json()
    assert spec["openapi"].startswith("3.0")
    assert spec["info"]["title"] == "ThermoBench simulator API"
    # the paths a client needs to get from zero to a running scenario
    for path in ("/api/component-types", "/api/scenario/schema", "/api/scenario",
                 "/api/sim/start", "/api/components", "/api/components/{cid}/controls/{name}",
                 "/api/sensors", "/api/diagram.svg"):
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
