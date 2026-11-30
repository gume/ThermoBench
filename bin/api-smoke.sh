#!/usr/bin/env bash
# api-smoke — every operation `bin/tbctl` does, as plain curl calls.
#
#   bin/api-smoke.sh                 # safe: reads, build, restart, simulation control
#   bin/api-smoke.sh --full          # also stop/start the stack (down + up)
#   bin/api-smoke.sh --list          # print the calls without running them
#
# One base URL through your tunnel; the path picks the service:
#   TB_PORT         the one published port (default 8090)
#   TB_SIM_URL      simulator dashboard + REST API   (default http://localhost:8090)
#   TB_RUNTIME_URL  runtime agent (/rapi/*)          (default http://localhost:8090)
#
# The script is idempotent and leaves the simulation running, so it can be pointed at a
# stack someone is using. Only curl and jq are needed.
set -uo pipefail

TB_PORT="${TB_PORT:-8090}"
SIM="${TB_SIM_URL:-http://localhost:$TB_PORT}"
RAPI="${TB_RUNTIME_URL:-http://localhost:$TB_PORT}"
# the same port, reached as the edge (needs the `edge` app)
EDGE="${TB_EDGE_URL:-http://localhost:$TB_PORT}"
EDGE_DOMAIN="${TB_EDGE_DOMAIN:-localhost}"
FULL=0
LIST=0
for arg in "$@"; do
  case "$arg" in
    --full) FULL=1 ;;
    --list) LIST=1 ;;
    -h|--help) sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown argument: $arg (try --help)" >&2; exit 2 ;;
  esac
done

command -v curl >/dev/null || { echo "curl is required" >&2; exit 2; }
command -v jq   >/dev/null || { echo "jq is required"   >&2; exit 2; }

PASS=0; FAIL=0; SKIP=0; FAILED=()

pass() { PASS=$((PASS + 1)); printf '  ok    %s\n' "$1"; }
skip() { SKIP=$((SKIP + 1)); printf '  skip  %s\n        %s\n' "$1" "${2:-}"; }
fail() {
  FAIL=$((FAIL + 1)); FAILED+=("$1")
  printf '  FAIL  %s\n        %s\n' "$1" "$(printf '%s' "${2:-}" | head -c 300)"
}

# ok <label> <json> [jq test]   (default test: .ok)
ok() {
  if printf '%s' "$2" | jq -e "${3:-.ok}" >/dev/null 2>&1; then pass "$1"; else fail "$1" "$2"; fi
}

# call <label> <method> <url> [curl args...]          — expects {"ok": true}
call() {
  local label="$1" method="$2" url="$3"; shift 3
  if [ "$LIST" = 1 ]; then printf '  curl -sS -X %-6s %s %s\n' "$method" "$url" "$*"; return 0; fi
  ok "$label" "$(curl -sS -X "$method" "$@" "$url" 2>&1)"
}

# callj <label> <method> <url> <jq test> [curl args...]
callj() {
  local label="$1" method="$2" url="$3" test="$4"; shift 4
  if [ "$LIST" = 1 ]; then
    printf '  curl -sS -X %-6s %s %s | jq -e %s\n' "$method" "$url" "$*" "'$test'"
    return 0
  fi
  ok "$label" "$(curl -sS -X "$method" "$@" "$url" 2>&1)" "$test"
}

# text <label> <url> <needle>                          — for markdown/SVG responses
text() {
  local label="$1" url="$2" needle="$3"
  if [ "$LIST" = 1 ]; then printf '  curl -sS %s | grep -qF %s\n' "$url" "'$needle'"; return 0; fi
  local body code
  body="$(curl -sS -w $'\n%{http_code}' "$url" 2>&1)"
  code="${body##*$'\n'}"; body="${body%$'\n'*}"
  if [ "$code" = 200 ] && printf '%s' "$body" | grep -qF -- "$needle"; then
    pass "$label"
  else
    fail "$label" "HTTP $code, looked for '$needle'"
  fi
}

# status <label> <expected-code> <url> [curl args...]     — for non-JSON answers
status() {
  local label="$1" want="$2" url="$3"; shift 3
  if [ "$LIST" = 1 ]; then printf '  curl -sS -o /dev/null -w %%{http_code} %s %s | grep -qx %s\n' "$url" "$*" "$want"; return 0; fi
  local got
  # stderr goes away: a websocket upgrade legitimately ends in a curl timeout, and
  # the status code curl saw is still on stdout
  got="$(curl -sS -o /dev/null -w '%{http_code}' -m 15 "$@" "$url" 2>/dev/null)"
  if [ "$got" = "$want" ]; then pass "$label"; else fail "$label" "HTTP $got (wanted $want)"; fi
}

section() { [ "$LIST" = 1 ] || printf '\n[%s]\n' "$1"; }


# =================================================================================
section "who is out there (tbctl status)"
call  "runtime agent health"        GET "$RAPI/rapi/health"
call  "stack + simulator status"    GET "$RAPI/rapi/status"
call  "simulator status"            GET "$SIM/api/status"

section "self-description (tbctl docs)"
callj "simulator OpenAPI"           GET "$SIM/api/openapi.json"    '.openapi'
callj "runtime OpenAPI"             GET "$RAPI/rapi/openapi.json"  '.openapi'
call  "component catalogue"         GET "$SIM/api/component-types"
callj "scenario schema"             GET "$SIM/api/scenario/schema"   'has("$defs")'
call  "guide index"                 GET "$SIM/api/guides"
text  "one guide (markdown)"        "$SIM/api/guides/README.md" "ThermoBench documentation"

section "apps (tbctl apps / deploy)"
callj "list apps"                  GET  "$RAPI/rapi/apps" '.deployed'
call  "deploy the simulator app"   POST "$RAPI/rapi/apps/simulator/deploy?build=0"
call  "stop it"                    POST "$RAPI/rapi/apps/simulator/down"
call  "start it again"              POST "$RAPI/rapi/apps/simulator/up"

section "build images (tbctl install)"
call  "build the deployed images"   POST "$RAPI/rapi/install"

section "push code, read it, clean up (tbctl push-api)"
callj "write one file"              POST "$RAPI/rapi/upload?path=state/api-smoke.txt" \
      '.ok and .size > 0' --data-binary 'thermobench api smoke test'
callj "read it back"                GET  "$RAPI/rapi/file?path=state/api-smoke.txt" \
      '.content | contains("api smoke")'
call  "list the folder"             GET  "$RAPI/rapi/files?path=state"
call  "delete it again"             DELETE "$RAPI/rapi/file?path=state/api-smoke.txt"

SMOKE_DIR="$(mktemp -d)"; trap 'rm -rf "$SMOKE_DIR"' EXIT
mkdir -p "$SMOKE_DIR/state"
printf 'pushed as a tarball\n' > "$SMOKE_DIR/state/api-smoke-tar.txt"
tar czf "$SMOKE_DIR/push.tgz" -C "$SMOKE_DIR" state
callj "push a tarball"              POST "$RAPI/rapi/upload-tar" '.files_written > 0' \
      --data-binary "@$SMOKE_DIR/push.tgz"
callj "the tarball arrived"         GET  "$RAPI/rapi/file?path=state/api-smoke-tar.txt" \
      '.content | contains("tarball")'
call  "clean the tarball up"        DELETE "$RAPI/rapi/file?path=state/api-smoke-tar.txt"

section "logs and exec (tbctl logs, POST /rapi/exec)"
call  "simulator logs"              GET  "$RAPI/rapi/logs?service=simulator&tail=5"
callj "exec inside the simulator"   POST "$RAPI/rapi/exec" \
      '.stdout | contains("thermobench")' -H 'Content-Type: application/json' \
      -d '{"service":"simulator","cmd":"python3 -c \"import thermobench; print(thermobench.__name__)\""}'

section "screenshot (tbctl shot)"
# the screenshot app renders with a headless browser, so it is only there when deployed.
# The URL is resolved *inside* the stack: the browser runs in a container of the compose
# network, where localhost is itself and the dashboard is simulator:8080.
SHOT_URL_IN_NETWORK="http://simulator:8080/"
SHOT_STATE="$(curl -sS "$RAPI/rapi/apps" 2>/dev/null \
  | jq -r '.apps[]? | select(.name == "screenshot") | .state' 2>/dev/null)"
if [ "$LIST" = 1 ]; then
  printf '  curl -sS -o /tmp/api-smoke.png "%s/rapi/screenshot?url=http%%3A%%2F%%2Fsimulator%%3A8080%%2F"\n' "$RAPI"
elif [ "$SHOT_STATE" != "running" ]; then
  skip "screenshot" "app not deployed — POST $RAPI/rapi/apps/screenshot/deploy"
else
  code="$(curl -sS -o /tmp/api-smoke.png -w '%{http_code}' \
          "$RAPI/rapi/screenshot?url=http%3A%2F%2Fsimulator%3A8080%2F")"
  if [ "$code" = 200 ] && [ -s /tmp/api-smoke.png ]; then
    pass "screenshot -> /tmp/api-smoke.png ($(wc -c < /tmp/api-smoke.png) bytes)"
  else
    fail "screenshot" "HTTP $code (the browser fetches $SHOT_URL_IN_NETWORK)"
  fi
fi

section "test suite on the remote host (tbctl test)"
callj "pytest inside the container" POST "$RAPI/rapi/test?args=-q" \
      '.ok and (.output | contains("passed"))'

section "simulation control (tbctl api)"
callj "stop the clock"              POST "$SIM/api/sim/stop" '.running == false'
callj "step 5 steps while stopped"  POST "$SIM/api/sim/step" '.ok' \
      -H 'Content-Type: application/json' -d '{"steps":5}'
callj "start the clock"             POST "$SIM/api/sim/start" '.running == true'
callj "restart and keep running"    POST "$SIM/api/sim/restart" '.running == true' \
      -H 'Content-Type: application/json' -d '{"run":true}'
call  "state of everything"         GET  "$SIM/api/state"
call  "flat sensors"                GET  "$SIM/api/sensors"
call  "component descriptions"      GET  "$SIM/api/components"
call  "one component"               GET  "$SIM/api/components/boiler1"
call  "its controls"                GET  "$SIM/api/components/boiler1/controls"
call  "write a control"             POST "$SIM/api/components/boiler1/controls/setpoint" \
      -H 'Content-Type: application/json' -d '{"value":60}'
call  "its params"                  GET  "$SIM/api/components/boiler1/params"
call  "write a param"               POST "$SIM/api/components/boiler1/params/hysteresis_c" \
      -H 'Content-Type: application/json' -d '{"value":2.0}'
call  "series for the chart"        GET  "$SIM/api/series"
callj "event log (what happened)"   GET  "$SIM/api/history?limit=5" \
      '(.events | length) > 0 and (.events[0].time | test("Z$"))'
callj "the write is in the command log" GET "$SIM/api/commands?limit=5" \
      '(.commands | length) > 0 and .commands[-1].ok'
call  "diagram layout"              GET  "$SIM/api/diagram"
text  "diagram as SVG"              "$SIM/api/diagram.svg" "<svg"
call  "active scenario"             GET  "$SIM/api/scenario"
call  "connections"                 GET  "$SIM/api/connections"

if [ "$LIST" = 1 ]; then
  printf '  curl -sS %s/api/scenario | jq -c .scenario > /tmp/s.json\n' "$SIM"
  printf '  curl -sS -X POST "%s/api/scenario?run=1" -H "Content-Type: application/json" --data-binary @/tmp/s.json\n' "$SIM"
else
  curl -sS "$SIM/api/scenario" | jq -c '.scenario' > /tmp/api-smoke-scenario.json
  callj "upload the active scenario again" POST "$SIM/api/scenario?run=1" \
        '.ok and (.components | length > 0)' \
        -H 'Content-Type: application/json' --data-binary @/tmp/api-smoke-scenario.json
fi

section "external apps (the registry)"
call  "register an external app"    POST "$RAPI/rapi/apps/register" \
      -H 'Content-Type: application/json' \
      -d '{"name":"api-smoke","kind":"controller","url":"http://10.0.0.9:8080"}'
callj "it is listed"                GET  "$RAPI/rapi/apps" \
      '[.external[].name] | index("api-smoke") != null'
call  "unregister it again"         POST "$RAPI/rapi/apps/api-smoke/unregister"

section "single port (edge app: the only published port)"
if [ "$LIST" = 0 ] && ! curl -sS -m 5 -o /dev/null "$EDGE/rapi/edge" 2>/dev/null; then
  skip "the edge is not reachable" "$EDGE — forward TB_PORT or: bin/tbctl deploy edge"
else
  callj "routes (host map)"        GET "$RAPI/rapi/edge" '.hosts | length >= 5'
  callj "routes, probed live"      GET "$RAPI/rapi/edge?probe=1" '.hosts[0].status.code'
  call  "the one port carries the API"  GET "$EDGE/rapi/health"
  call  "and the simulator"             GET "$EDGE/api/status"
  call  "api.<domain> -> runtime API"   GET "$EDGE/rapi/health" -H "Host: api.$EDGE_DOMAIN"
  call  "sim.<domain> -> simulator"     GET "$EDGE/api/status"  -H "Host: sim.$EDGE_DOMAIN"
  status "ha.<domain> -> Home Assistant" 200 "$EDGE/manifest.json" -H "Host: ha.$EDGE_DOMAIN"
  # mosquitto only completes the handshake for the "mqtt" subprotocol
  status "mqtt.<domain> -> websocket"    101 "$EDGE/mqtt" -H "Host: mqtt.$EDGE_DOMAIN" \
         -H 'Connection: Upgrade' -H 'Upgrade: websocket' \
         -H 'Sec-WebSocket-Version: 13' -H 'Sec-WebSocket-Protocol: mqtt' \
         -H 'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ=='
  status "an unknown name gets the map"  200 "$EDGE/" -H "Host: nothing.$EDGE_DOMAIN"
fi

section "Home Assistant (tbctl ha)"
call  "app status"                  GET  "$RAPI/rapi/ha"
call  "integration scripts"         GET  "$RAPI/rapi/ha/scripts"
call  "deploy/start the app"       POST "$RAPI/rapi/ha/start"
call  "onboard (idempotent)"         POST "$RAPI/rapi/ha/onboard" \
        -H 'Content-Type: application/json' -d '{}'
call  "republish the bridge"        POST "$RAPI/rapi/ha/scripts/bridge"
callj "MCP endpoint (token hidden)" GET  "$RAPI/rapi/ha/mcp?reveal=0" '.url'

# The point of the bridge is entities a client can see in Home Assistant. Without the
# MQTT integration Home Assistant quietly ignores every discovery message, so a
# "bridge ran" check proves nothing: read the entities back through Home Assistant's
# own API.
section "entities are really in Home Assistant"
HA_TOKEN="$(curl -sS "$RAPI/rapi/ha?reveal=1" 2>/dev/null | jq -r '.token // empty')"
if [ "$LIST" = 1 ]; then
  printf '  curl -sS -X POST "%s/rapi/ha/scripts/wire"\n' "$RAPI"
  printf '  curl -sS -H "Host: ha.%s" -H "Authorization: Bearer $HA_TOKEN" %s/api/states\n' \
         "$EDGE_DOMAIN" "$EDGE"
elif [ -z "$HA_TOKEN" ]; then
  skip "Home Assistant token" "run POST $RAPI/rapi/ha/onboard first"
else
  callj "wire (idempotent)"         POST "$RAPI/rapi/ha/scripts/wire" '.wired == true'
  STATES="$(curl -sS -H "Host: ha.$EDGE_DOMAIN" -H "Authorization: Bearer $HA_TOKEN" \
            "$EDGE/api/states" 2>/dev/null)"
  if [ -z "$STATES" ]; then
    fail "Home Assistant states" "nothing came back from ha.$EDGE_DOMAIN"
  else
    ok "scenario entities in HA"    "$STATES" \
       '[.[] | select(.entity_id | test("^[a-z_]+[.]thermobench_"))] | length > 0'
    ok "controller entities in HA"  "$STATES" \
       '[.[] | select(.entity_id | test("heatpumpsn"))] | length >= 15'
    # the probes only carry numbers while a scenario with the controller's mqtt mapping
    # runs (heatpumpsn_house); on another scenario the entities are there and empty
    PROBE="$(printf '%s' "$STATES" | jq -r '[.[] | select(.entity_id | test("heatpumpsn.*_temperature"))][0].state // ""' 2>/dev/null)"
    case "$PROBE" in
      ''|unknown|unavailable|none)
        skip "a controller probe reads a number" \
             "the running scenario has no mqtt mapping for the controller probes (heatpumpsn_house does)" ;;
      *)
        printf '%s' "$PROBE" | grep -Eq '^-?[0-9.]+$' \
          && pass "a controller probe reads a number ($PROBE °C)" \
          || fail "a controller probe reads a number" "got '$PROBE'" ;;
    esac
  fi
fi

if [ "$FULL" = 1 ]; then
  section "stack down/up (tbctl down / up) — --full only"
  call "stop the services"          POST "$RAPI/rapi/down"
  call "bring them back"            POST "$RAPI/rapi/up"
  call "start the simulation"       POST "$SIM/api/sim/start"
fi

# =================================================================================
[ "$LIST" = 1 ] && exit 0
printf '\n%d passed, %d failed' "$PASS" "$FAIL"
[ "$SKIP" -gt 0 ] && printf ', %d skipped' "$SKIP"
printf '\n'
if [ "$FAIL" -gt 0 ]; then
  printf 'failed: %s\n' "${FAILED[*]}" >&2
  exit 1
fi
