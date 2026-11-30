#!/bin/sh
# ThermoBench minimal runtime installer for a headless host.
#
#   mkdir -p /opt/thermobench && cd /opt/thermobench
#   curl -sL https://raw.githubusercontent.com/gume/ThermoBench/main/install.sh | sh
#
# This installs ONLY the runtime agent — the management API that everything else
# goes through. It is deliberately small: no app source, no simulator, no Home
# Assistant, no git. After it finishes you deploy what you need through the API:
#
#   curl -X POST localhost:8091/rapi/deploy                      # the default apps
#   curl -X POST localhost:8091/rapi/deploy -d '{"apps":["simulator","mqtt","heatpumpsn"]}'
#
# Requirements: docker with the compose plugin, reachable by this user. There is
# no python/venv fallback — the isolation has to come from containers. Everything
# lives inside the folder this script runs from (the actual folder, never $HOME);
# nothing is installed on the host OS.
#
# Env overrides: TB_REPO, TB_BRANCH, TB_PORT, TB_RUNTIME_PORT, TB_EDGE_PORT,
# TB_EDGE_DOMAIN, TB_APPS, and TB_RUNTIME_PROJECT/TB_AGENT_CONTAINER/
# TB_STACK_PROJECT for a second install on the same host.
# TB_HOME is always the folder the script runs from.
set -eu

TB_HOME="$PWD"
TB_REPO="${TB_REPO:-https://github.com/gume/ThermoBench}"
TB_BRANCH="${TB_BRANCH:-main}"
TB_PORT="${TB_PORT:-8081}"
TB_STACK_PROJECT="${TB_STACK_PROJECT:-thermobench}"
TB_EDGE_PORT="${TB_EDGE_PORT:-8099}"
TB_EDGE_DOMAIN="${TB_EDGE_DOMAIN:-localhost}"
TB_RUNTIME_PORT="${TB_RUNTIME_PORT:-8091}"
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
    TB_STACK_PROJECT=thermobench2 TB_RUNTIME_PORT=8092 TB_PORT=8082 sh -s < install.sh"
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

install_path() {
  dest="$TB_HOME/$1"
  if [ -e "$dest" ]; then
    log "keeping existing $1"
  else
    mkdir -p "$(dirname "$dest")"
    cp -a "$src/$1" "$dest"
    log "installed $1"
  fi
}
install_path runtime
install_path bin
install_path docker-compose.runtime.yml
install_path docs
install_path config/tb.env.example

if [ ! -f config/tb.env ]; then
  cat > config/tb.env <<EOF
# ThermoBench config on this host (git-ignored, created by install.sh).
# Empty TB_RUNTIME_URL = local mode: this machine runs the stack.
: "\${TB_RUNTIME_URL:=}"
: "\${TB_PORT:=$TB_PORT}"
: "\${TB_RUNTIME_PORT:=$TB_RUNTIME_PORT}"
# absolute path of this folder on the host: the agent container mounts it under the
# same name, so compose builds the apps from paths the docker CLI can read
TB_HOST_DIR="$TB_HOME"
# compose project and container of the agent (change both for a second install)
: "\${TB_RUNTIME_PROJECT:=${TB_RUNTIME_PROJECT:-thermobench-runtime}}"
: "\${TB_AGENT_CONTAINER:=$agent_name}"
# compose project of the app stack (containers are <project>-<service>)
: "\${TB_STACK_PROJECT:=$TB_STACK_PROJECT}"
# the single door: one port for every service, chosen by Host name
: "\${TB_EDGE_PORT:=$TB_EDGE_PORT}"
: "\${TB_EDGE_DOMAIN:=$TB_EDGE_DOMAIN}"
# apps deployed by \`POST /rapi/deploy\` with no body:
TB_APPS="$TB_APPS"
EOF
  log "created config/tb.env (edit ports/apps there)"
fi
chmod +x bin/tbctl 2>/dev/null || true

# ---- 5. start the agent ---------------------------------------------------------
log "starting the runtime agent (its own compose project: thermobench-runtime)"
TB_HOST_DIR="$TB_HOME" TB_RUNTIME_PORT="$TB_RUNTIME_PORT" TB_APPS="$TB_APPS" \
  TB_RUNTIME_PROJECT="${TB_RUNTIME_PROJECT:-thermobench-runtime}" \
  TB_AGENT_CONTAINER="$agent_name" TB_STACK_PROJECT="$TB_STACK_PROJECT" \
  TB_EDGE_PORT="$TB_EDGE_PORT" TB_EDGE_DOMAIN="$TB_EDGE_DOMAIN" \
  docker compose -f docker-compose.runtime.yml up -d --build

# ---- 6. wait for it -------------------------------------------------------------
i=0
while [ "$i" -lt 60 ]; do
  if curl -fsS "http://localhost:$TB_RUNTIME_PORT/rapi/health" >/dev/null 2>&1; then
    break
  fi
  i=$((i + 1))
  sleep 2
done
if ! curl -fsS "http://localhost:$TB_RUNTIME_PORT/rapi/health" >/dev/null 2>&1; then
  die "the agent did not answer on port $TB_RUNTIME_PORT; check: docker logs $agent_name"
fi

echo
curl -fsS "http://localhost:$TB_RUNTIME_PORT/rapi/health" | tr -d '\n' | cut -c1-400
echo
log "done. The runtime is up; nothing else is installed yet."
echo "[install] runtime API:  http://<this-host>:$TB_RUNTIME_PORT/rapi/health   (Swagger: /rapi/docs)"
echo "[install] deploy apps:  curl -X POST localhost:$TB_RUNTIME_PORT/rapi/deploy"
echo "[install]               bin/tbctl deploy            # simulator only (the default)"
echo "[install]               bin/tbctl deploy mqtt heatpumpsn homeassistant"
echo "[install] two ports matter, with different jobs:"
echo "[install]   $TB_RUNTIME_PORT  runtime API (/rapi/*) - bin/tbctl and curl; the only way in until apps exist"
echo "[install]   $TB_EDGE_PORT  the edge door - what a browser uses once the apps are deployed"
echo "[install]   (8090 is the agent's listener and 80 is Caddy's, both inside the containers: never forward those)"
echo "[install] from your dev machine, forward both:"
echo "[install]   ssh -N -L $TB_RUNTIME_PORT:localhost:$TB_RUNTIME_PORT -L $TB_EDGE_PORT:localhost:$TB_EDGE_PORT <host>"
echo "[install] then, on the dev machine:"
echo "[install]   echo 'TB_RUNTIME_URL=http://localhost:$TB_RUNTIME_PORT' >> <repo>/config/tb.env"
echo "[install]   bin/tbctl deploy && bin/tbctl status && bin/tbctl routes"
echo "[install] in the browser, through the door:"
echo "[install]   http://sim.$TB_EDGE_DOMAIN:$TB_EDGE_PORT/            dashboard"
echo "[install]   http://api.$TB_EDGE_DOMAIN:$TB_EDGE_PORT/rapi/docs    runtime API (Swagger)"
echo "[install] plain per-app ports, if you prefer them: forward 8081 (simulator) and 8124 (Home Assistant)"
