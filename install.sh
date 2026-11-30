#!/bin/sh
# ThermoBench one-line installer for the headless target host:
#
#   curl -sL https://raw.githubusercontent.com/gume/ThermoBench/main/install.sh | sh
#
# Everything is installed inside the service folder ($TB_HOME, default
# ~/thermobench). Nothing is installed on the host itself: with docker present
# the simulator and modules run as containers; otherwise a python virtualenv
# inside the folder is used.
#
# Env overrides: TB_HOME, TB_REPO, TB_BRANCH, TB_PORT, TB_MODULES, TB_MODE.
set -eu

TB_HOME="${TB_HOME:-$HOME/thermobench}"
TB_REPO="${TB_REPO:-https://github.com/gume/ThermoBench.git}"
TB_BRANCH="${TB_BRANCH:-main}"

echo "[install] service folder: $TB_HOME"
mkdir -p "$TB_HOME"

if [ -d "$TB_HOME/.git" ]; then
  echo "[install] refreshing existing clone ($TB_BRANCH)"
  git -C "$TB_HOME" fetch origin "$TB_BRANCH"
  git -C "$TB_HOME" checkout "$TB_BRANCH"
  git -C "$TB_HOME" reset --hard "origin/$TB_BRANCH"
elif command -v git >/dev/null 2>&1; then
  echo "[install] cloning $TB_REPO (branch $TB_BRANCH)"
  git clone --depth 1 --branch "$TB_BRANCH" "$TB_REPO" "$TB_HOME"
else
  echo "[install] git not found; downloading source tarball"
  curl -sL "$TB_REPO/archive/refs/heads/$TB_BRANCH.tar.gz" \
    | tar xz -C "$TB_HOME" --strip-components=1
fi

cd "$TB_HOME"

if [ ! -f config/tb.env ]; then
  cp config/tb.env.example config/tb.env
  echo "[install] created config/tb.env from example (edit TB_HOST/TB_PORT/TB_MODULES as needed)"
fi

bin/tbctl install
bin/tbctl up

echo "[install] done."
echo "[install] dashboard/API:   http://<this-host>:${TB_PORT:-8080}/  (TB_PORT in config/tb.env)"
echo "[install] runtime API:     http://<this-host>:${TB_RUNTIME_PORT:-8090}/rapi/health"
echo "[install] from your dev machine, tunnel the runtime port and use the API:"
echo "[install]   ssh -N -L ${TB_RUNTIME_PORT:-8090}:localhost:${TB_RUNTIME_PORT:-8090} <host>   # or your own tunnel"
echo "[install]   bin/tbctl rapi status | files?path= | logs?service=simulator | shot http://localhost:${TB_PORT:-8080}/ out.png"
echo "[install]   bin/tbctl push-api        # push this code over HTTP (no git needed), then restart"
echo "[install] manage locally:    cd $TB_HOME && bin/tbctl {status|logs|restart|down|refresh}"
