#!/bin/sh
# ThermoBench minimal runtime installer for a headless host.
#
#   mkdir -p /opt/thermobench && cd /opt/thermobench
#   curl -sL https://raw.githubusercontent.com/gume/ThermoBench/main/install.sh | sh
#
# It installs two things: the runtime agent (the management API, which publishes no
# port itself) and the edge app, because the edge is what owns the single published
# port. From then on everything is on that one port:
#
#   curl -s localhost:8090/rapi/health      the runtime API (Swagger: /rapi/docs)
#   curl -s localhost:8090/api/status       the simulator
#   curl -X POST localhost:8090/rapi/deploy -d '{"apps":["simulator","mqtt","heatpumpsn"]}'
#
# Nothing else is on the host: no python, no git, no per-app ports.
#
# Requirements: docker with the compose plugin, reachable by this user. There is
# no python/venv fallback — the isolation has to come from containers. Everything
# lives inside the folder this script runs from (the actual folder, never $HOME);
# nothing is installed on the host OS.
#
# Env overrides: TB_REPO, TB_BRANCH, TB_PORT (the one published port, default
# 8090), TB_EDGE_DOMAIN, TB_APPS, and TB_RUNTIME_PROJECT/TB_AGENT_CONTAINER/
# TB_STACK_PROJECT for a second install on the same host.
# TB_HOME is always the folder the script runs from.
set -eu

TB_HOME="$PWD"
TB_REPO="${TB_REPO:-https://github.com/gume/ThermoBench}"
TB_BRANCH="${TB_BRANCH:-main}"
TB_PORT="${TB_PORT:-8090}"
TB_STACK_PROJECT="${TB_STACK_PROJECT:-thermobench}"
TB_EDGE_DOMAIN="${TB_EDGE_DOMAIN:-localhost}"
# the core app plus the single door; everything else is opt-in
TB_APPS="${TB_APPS:-simulator edge}"

log() { printf '[install] %s\n' "$*"; }
die() { printf '[install] ERROR: %s\n' "$*" >&2; exit 1; }

# ---- 1. the service folder ------------------------------------------------------
if [ "$(cd "$TB_HOME" 2>/dev/null && pwd -P || echo "$TB_HOME")" = "$(cd "$HOME" && pwd -P)" ]; then
  die "refusing to install into the user home root ($HOME); cd to a dedicated folder first"
fi
mkdir -p "$TB_HOME"
cd "$TB_HOME"
log "service folder: $TB_HOME"

# ---- 2. docker is mandatory -----------------------------------------------------
command -v docker >/dev/null 2>&1 || die "docker is required and was not found in PATH"
docker info >/dev/null 2>&1 || die "the docker daemon is not reachable by $(id -un) (group 'docker'?)"
docker compose version >/dev/null 2>&1 || die "the docker compose plugin is required (docker compose version)"
log "docker: $(docker version --format '{{.Server.Version}}' 2>/dev/null || echo present), compose plugin ok"

# ---- 3. one agent per host ------------------------------------------------------
# The agent container has a fixed name, so a second install would take over the
# first one's container (and its mounts) instead of starting next to it.
agent_name="${TB_AGENT_CONTAINER:-thermobench-runtime}"
if docker inspect "$agent_name" >/dev/null 2>&1; then
  running_from="$(docker inspect "$agent_name" --format \
    '{{range .Mounts}}{{if eq .Destination "/srv/thermobench"}}{{.Source}}{{end}}{{end}}')"
  if [ -n "$running_from" ] && [ "$running_from" != "$TB_HOME" ]; then
    die "a runtime agent is already running here from $running_from (container $agent_name).
  One install per host. Remove that one, or run this one next to it with different
  names and ports:
    TB_RUNTIME_PROJECT=thermobench-runtime-2 TB_AGENT_CONTAINER=thermobench-runtime-2 \
    TB_STACK_PROJECT=thermobench2 TB_PORT=8091 sh -s < install.sh"
  fi
fi

# ---- 4. fetch the runtime only --------------------------------------------------
# The repository is the distribution channel: the tarball carries the agent, the
# manager script and the compose file for this one container. App sources stay
# out of the folder until you deploy them.
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
# TB_REPO may be given as a clone URL ("....git") or as a plain repository URL
repo_url="${TB_REPO%.git}"
url="$repo_url/archive/refs/heads/$TB_BRANCH.tar.gz"
log "downloading $url"
if ! curl -fsSL "$url" -o "$tmp/src.tar.gz"; then
  die "cannot download $url (check TB_REPO/TB_BRANCH and network access)"
fi
tar xzf "$tmp/src.tar.gz" -C "$tmp"
src="$(find "$tmp" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
[ -d "$src/runtime" ] || die "unexpected archive layout (no runtime/ in $src)"

# Files this script owns are replaced on every run: the repository is the
# distribution channel, so a second run is an upgrade. config/tb.env is yours and
# is never rewritten silently (see the migration below).
install_owned() {
  dest="$TB_HOME/$1"
  if [ -e "$dest" ]; then
    log "refreshing $1"
    rm -rf "$dest"
  else
    log "installing $1"
  fi
  mkdir -p "$(dirname "$dest")"
  cp -a "$src/$1" "$dest"
}
install_owned runtime
install_owned bin
install_owned docker-compose.runtime.yml
install_owned docs
install_owned config/tb.env.example

# ---- 4b. the app catalogue ------------------------------------------------------
# Only the manifests, a few KB each: they are what /rapi/apps and the admin page list,
# so a fresh deployment shows every app it *could* install instead of only the ones it
# already has. The code of an app still arrives when it is deployed, and an app that
# is already here keeps its sources - only its app.json is refreshed, which is how a
# new version becomes visible to `POST /rapi/upgrade`.
for manifest in "$src"/apps/*/app.json; do
  [ -f "$manifest" ] || continue
  app_name="$(basename "$(dirname "$manifest")")"
  mkdir -p "apps/$app_name"
  cp -f "$manifest" "apps/$app_name/app.json"
done
log "app catalogue: $(ls -d apps/*/ 2>/dev/null | wc -l | tr -d ' ') apps known"

write_env() {
  cat > config/tb.env <<EOF
# ThermoBench config on this host (git-ignored, created by install.sh).
# Empty TB_RUNTIME_URL = local mode: this machine runs the stack.
: "\${TB_RUNTIME_URL:=}"
# the one published port: dashboard, REST API, /rapi/* and /mqtt all live on it
: "\${TB_PORT:=$TB_PORT}"
# absolute path of this folder on the host: the agent container mounts it under the
# same name, so compose builds the apps from paths the docker CLI can read
TB_HOST_DIR="$TB_HOME"
# compose project and container of the agent (change both for a second install)
: "\${TB_RUNTIME_PROJECT:=${TB_RUNTIME_PROJECT:-thermobench-runtime}}"
: "\${TB_AGENT_CONTAINER:=$agent_name}"
# compose project of the app stack (containers are <project>-<service>)
: "\${TB_STACK_PROJECT:=$TB_STACK_PROJECT}"
# the suffix of the named routes on that port (ha.<domain>, mqtt.<domain>, ...)
: "\${TB_EDGE_DOMAIN:=$TB_EDGE_DOMAIN}"
# apps deployed by \`POST /rapi/deploy\` with no body:
TB_APPS="$TB_APPS"
EOF
}

if [ ! -f config/tb.env ]; then
  write_env
  log "created config/tb.env (edit the port and the app set there)"
elif grep -qE 'TB_RUNTIME_PORT|TB_EDGE_PORT|TB_HA_PORT|TB_MQTT_PORT|TB_PORT:=8081' config/tb.env; then
  # an install from before the single port: keep a copy, write the new one
  cp config/tb.env config/tb.env.bak
  write_env
  log "config/tb.env upgraded to the single port (the old one is config/tb.env.bak)"
fi
chmod +x bin/tbctl 2>/dev/null || true

# ---- 5. start the agent ---------------------------------------------------------
log "starting the runtime agent (its own compose project: thermobench-runtime)"
TB_HOST_DIR="$TB_HOME" TB_PORT="$TB_PORT" TB_APPS="$TB_APPS" \
  TB_RUNTIME_PROJECT="${TB_RUNTIME_PROJECT:-thermobench-runtime}" \
  TB_AGENT_CONTAINER="$agent_name" TB_STACK_PROJECT="$TB_STACK_PROJECT" \
  TB_EDGE_DOMAIN="$TB_EDGE_DOMAIN" \
  docker compose -f docker-compose.runtime.yml up -d --build

# ---- 6. wait for the agent (it publishes no port: ask it inside the container) --
# Nothing here may read stdin: the usual invocation is `curl ... | sh`, so a
# `docker exec -i` would swallow the rest of this script.
agent_get() {   # agent_get PATH -> body, read from inside the agent container
  docker exec "$agent_name" python3 -c '
import sys, urllib.request
with urllib.request.urlopen("http://localhost:8090" + sys.argv[1], timeout=10) as r:
    sys.stdout.write(r.read().decode()[:400])
' "$1"
}
i=0
while [ "$i" -lt 60 ]; do
  if agent_get /rapi/health >/dev/null 2>&1; then
    break
  fi
  i=$((i + 1))
  sleep 2
done
if ! agent_get /rapi/health >/dev/null 2>&1; then
  die "the agent did not start; check: docker logs $agent_name"
fi
log "agent up (it publishes no port; the edge does)"

# ---- 7. deploy the default apps, so the published port has an owner ------------
# The agent is not reachable from outside on its own: the edge app publishes the
# port and routes to it. TB_APPS defaults to "simulator edge", so this one call
# brings up the door and the core app.
apps_json=""
for a in $TB_APPS; do
  apps_json="${apps_json:+$apps_json,}\"$a\""
done
log "deploying: $TB_APPS (builds images; may take a few minutes)"
if ! docker exec "$agent_name" python3 -c '
import sys, json, urllib.request
body = json.dumps({"apps": json.loads(sys.argv[1])}).encode()
req = urllib.request.Request("http://localhost:8090/rapi/deploy", data=body,
                             headers={"Content-Type": "application/json"}, method="POST")
try:
    print(urllib.request.urlopen(req, timeout=3600).read().decode()[-600:])
except urllib.error.HTTPError as e:
    print(e.read().decode()[:600]); sys.exit(1)
' "[$apps_json]"; then
  die "deploying [$apps_json] failed. Fix the cause, then:
    docker compose -p $TB_STACK_PROJECT up -d edge
  (the edge is what publishes port $TB_PORT; the agent alone has no host port)"
fi

# ---- 8. wait for the door ------------------------------------------------------
i=0
while [ "$i" -lt 90 ]; do
  if curl -fsS "http://localhost:$TB_PORT/rapi/health" >/dev/null 2>&1; then
    break
  fi
  i=$((i + 1))
  sleep 2
done
if ! curl -fsS "http://localhost:$TB_PORT/rapi/health" >/dev/null 2>&1; then
  die "the edge is not answering on port $TB_PORT; check: docker logs $TB_STACK_PROJECT-edge"
fi

echo
curl -fsS "http://localhost:$TB_PORT/rapi/health" | tr -d '\n' | cut -c1-400
echo
log "done. One port, $TB_PORT, is the whole stack."
echo "[install] from your machine:  ssh -N -L $TB_PORT:localhost:$TB_PORT <user>@<this-host>"
echo "[install] then open:"
echo "[install]   http://localhost:$TB_PORT/                 dashboard and simulator REST API"
echo "[install]   http://localhost:$TB_PORT/rapi/docs        runtime API (Swagger)"
echo "[install]   http://localhost:$TB_PORT/mqtt             MQTT over WebSocket"
echo "[install]   http://ha.$TB_EDGE_DOMAIN:$TB_PORT/        Home Assistant, once deployed"
echo "[install]   http://api.$TB_EDGE_DOMAIN:$TB_PORT/rapi/health   the same API by name"
echo "[install] nothing else is published: no 8081, no 8124, no 1884."
echo "[install] more apps:  curl -X POST localhost:$TB_PORT/rapi/deploy -d '{\"apps\":[\"mqtt\",\"heatpumpsn\",\"homeassistant\"]}'"
echo "[install] or:  echo 'TB_RUNTIME_URL=http://localhost:$TB_PORT' >> config/tb.env && bin/tbctl deploy mqtt heatpumpsn homeassistant"
