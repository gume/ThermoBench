"""Structural guards for bin/tbctl: one channel (HTTP), no dead dispatch.

These are cheap text checks on the shipped script. They exist because the runtime
client drifted once already: a command could be advertised in the help text,
listed in the dispatch table and still have no implementation (`tbctl stop` did
exactly that), and ssh-based commands lived on after the API had taken over.
"""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

TBCTL = Path(__file__).resolve().parents[1] / "bin" / "tbctl"
TEXT = TBCTL.read_text()
NOT_COMMENTS = "\n".join(line for line in TEXT.splitlines()
                         if not line.lstrip().startswith("#"))

DEFINED = set(re.findall(r"^cmd_([a-z_]+)\(\)", TEXT, re.M))
ALIASES = {k: v for k, v in re.findall(r"^\s+([a-z]+)\)\s*cmd=([a-z]+)\s*;", TEXT, re.M)}
DISPATCH = max(re.findall(r'case "\$cmd" in\s*\n\s+([a-z|]+)\)', TEXT),
               key=len).split("|")


def test_the_script_is_present_and_executable():
    assert TBCTL.is_file()
    assert TBCTL.stat().st_mode & 0o111


def test_the_client_only_speaks_http():
    """No ssh, no rsync, no docker on the client side: it is an API client."""
    for needle in ("ssh", "scp", "rsync", "TB_HOST", "TB_REMOTE_HOME", "TB_SSH_PORT",
                   "docker compose", "install-remote", "cmd_sync", "cmd_deploy_remote"):
        assert needle not in NOT_COMMENTS, f"{needle!r} does not belong in bin/tbctl"


def test_the_runtime_url_is_the_only_endpoint():
    # the API URL is the thing you configure; the port follows from it
    assert 'TB_RUNTIME_URL:=http://localhost:8090' in TEXT
    assert 'RAPI="${TB_RUNTIME_URL%/}"' in TEXT


def test_one_port_for_everything():
    """The client knows a single port: the one in the API URL, else 8090.

    A tunnel on any port (`TB_RUNTIME_URL=http://localhost:8099`) must be enough on
    its own: the dashboard, the door and the admin page live on the same port as the
    API, so a second setting would only be a way to get them wrong.
    """
    assert 'TB_PORT:=$_url_port' in TEXT
    assert '_url_port=8090' in TEXT            # no port in the URL: the default
    assert 'SIM="${TB_SIM_URL%/}"' in TEXT
    assert 'EDGE="${TB_EDGE_URL%/}"' in TEXT
    for gone in ("TB_RUNTIME_PORT", "TB_EDGE_PORT", "TB_HA_PORT", "TB_MQTT_PORT"):
        assert gone not in NOT_COMMENTS, f"{gone} is back: there is one port"


def test_every_dispatched_command_exists():
    assert "up" in DISPATCH and "deploy" in DISPATCH and "apps" in DISPATCH, DISPATCH
    for name in DISPATCH:
        assert name in ALIASES or name in DEFINED, \
            f"tbctl {name!r} is dispatched but cmd_{name} does not exist"


def test_short_aliases_are_defined():
    assert ALIASES.get("start") == "up"
    assert ALIASES.get("stop") == "down"
    for target in ALIASES.values():
        assert target in DEFINED, f"alias target cmd_{target} does not exist"


def test_the_special_commands_are_handled():
    for name in ("app", "push-api", "rapi", "api", "shot", "ha", "docs", "help"):
        assert re.search(r"^\s+%s[|)]" % re.escape(name), TEXT, re.M), \
            f"tbctl {name!r} is not handled in the dispatch table"


def test_help_advertises_only_real_commands():
    header = TEXT.split("set -euo pipefail", 1)[0]
    for name in re.findall(r"^#   ([a-z][a-z-]*)[ |<]", header, re.M):
        if name in ("app", "push-api", "rapi", "api", "shot", "ha", "docs"):
            continue                      # handled in the dispatch table, no cmd_ function
        assert name.replace("-", "_") in DEFINED or name in ALIASES, \
            f"help advertises {name!r}, which is not implemented"


# ---- the port you configure is the port everything follows ----------------------
def run_tbctl(args, **overrides):
    """Run the client for its side-effect-free commands (no HTTP happens)."""
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash is not available")
    env = {k: v for k, v in os.environ.items()
           if k not in ("TB_PORT", "TB_SIM_URL", "TB_EDGE_URL", "TB_RUNTIME_URL")}
    env.update({"TB_HOME": str(TBCTL.parents[1]), **overrides})
    return subprocess.run([bash, str(TBCTL), *args], env=env,
                          capture_output=True, text=True, timeout=60)


def test_the_admin_url_follows_the_configured_port():
    """TB_RUNTIME_URL on a tunnel port is enough: no second port setting."""
    out = run_tbctl(["admin"], TB_RUNTIME_URL="http://localhost:8099")
    assert out.returncode == 0, out.stderr
    assert "http://localhost:8099/rapi/admin" in out.stdout, out.stdout


def test_the_default_port_stays_the_release_one():
    out = run_tbctl(["admin"], TB_RUNTIME_URL="http://localhost")
    assert out.returncode == 0, out.stderr
    assert "http://localhost:8090/rapi/admin" in out.stdout, out.stdout
