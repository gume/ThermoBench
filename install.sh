#!/bin/sh
# ThermoBench one-line installer for the headless target host.
#
# Usage — create a dedicated folder on the target, cd into it, then:
#
#   mkdir -p /opt/thermobench && cd /opt/thermobench
#   curl -sL https://raw.githubusercontent.com/gume/ThermoBench/main/install.sh | sh
#
# The service is installed into the ACTUAL folder the installer runs from
# ($PWD), or $TB_HOME if set. It refuses to install into the user home root.
# Everything stays inside that folder; nothing is installed on the host OS:
# with docker present the simulator and modules run as containers, otherwise a
# python virtualenv inside the folder is used.
#
# Env overrides: TB_HOME, TB_REPO, TB_BRANCH, TB_PORT, TB_RUNTIME_PORT, TB_MODULES, TB_MODE.
set -eu

TB_HOME="${TB_HOME:-$PWD}"
TB_REPO="${TB_REPO:-https://github.com/gume/ThermoBench.git}"
TB_BRANCH="${TB_BRANCH:-main}"

# refuse the user home root as the service folder
if [ "$(cd "$TB_HOME" 2>/dev/null && pwd -P || echo "$TB_HOME")" = "$(cd "$HOME" && pwd -P)" ]; then
  echo "[install] refusing to install into the user home root ($HOME)." >&2
  echo "[install] cd to a dedicated folder first (e.g. mkdir -p /opt/thermobench && cd /opt/thermobench) or set TB_HOME." >&2
  exit 1
fi

echo "[install] service folder: $TB_HOME"
mkdir -p "$TB_HOME"

if [ -d "$TB_HOME/.git" ]; then
  echo "[install] refreshing existing clone ($TB_BRANCH)"
  git -C "$TB_HOME" fetch origin "$TB_BRANCH"
  git -C "$TB_HOME" checkout "$TB_BRANCH"
  git -C "$TB_HOME" reset --hard "origin/$TB_BRANCH"
else
  # fetch into a temp dir, then merge into $TB_HOME (which may already contain
  # files such as this install.sh)
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' EXIT
  if command -v git >/dev/null 2>&1; then
    echo "[install] cloning $TB_REPO (branch $TB_BRANCH)"
    git clone --depth 1 --branch "$TB_BRANCH" "$TB_REPO" "$tmp/src"
    cp -a "$tmp/src/." "$TB_HOME/"
  else
    echo "[install] git not found; downloading source tarball"
    curl -sL "$TB_REPO/archive/refs/heads/$TB_BRANCH.tar.gz" | tar xz -C "$tmp" --strip-components=1
    cp -a "$tmp/." "$TB_HOME/"
  fi
fi

cd "$TB_HOME"

if [ ! -f config/tb.env ]; then
  cp config/tb.env.example config/tb.env
  echo "[install] created config/tb.env from example (edit TB_PORT/TB_RUNTIME_PORT/TB_MODULES as needed)"
fi

bin/tbctl install
bin/tbctl up

echo "[install] done."
echo "[install] dashboard/API:   http://<this-host>:${TB_PORT:-8081}/  (TB_PORT in config/tb.env)"
echo "[install] runtime API:     http://<this-host>:${TB_RUNTIME_PORT:-8091}/rapi/health"
echo "[install] if a port is already in use on this host (check: ss -tln), change it in config/tb.env and re-run: bin/tbctl restart"
echo "[install] from your dev machine, open your own tunnel to the two ports:"
echo "[install]   ssh -N -L ${TB_PORT:-8081}:localhost:${TB_PORT:-8081} -L ${TB_RUNTIME_PORT:-8091}:localhost:${TB_RUNTIME_PORT:-8091} <host>"
echo "[install]   echo 'TB_RUNTIME_URL=http://localhost:${TB_RUNTIME_PORT:-8091}' >> <repo>/config/tb.env  # remote mode"
echo "[install]   bin/tbctl status | push-api | test | rapi logs?service=simulator | shot out.png"
echo "[install] everything else is one HTTP call on the runtime API; no ssh needed from there on"
echo "[install] manage locally here: cd $TB_HOME && bin/tbctl {status|logs|restart|down|start|refresh}"
