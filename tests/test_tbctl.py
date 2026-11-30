"""Structural guards for bin/tbctl: one remote channel (HTTP), no dead dispatch.

These are cheap text checks on the shipped script. They exist because the runtime
manager drifted from the runtime API once already: a command could be advertised
in the help text, listed in the dispatch table and still have no implementation
(`tbctl stop` did exactly that), and ssh-based commands lived on after the API
had taken over.
"""
import re
from pathlib import Path

TBCTL = Path(__file__).resolve().parents[1] / "bin" / "tbctl"
TEXT = TBCTL.read_text()

DEFINED = set(re.findall(r"^cmd_([a-z_]+)\(\)", TEXT, re.M))
ALIASES = {k: v for k, v in re.findall(r"^\s+([a-z]+)\)\s*cmd=([a-z]+)\s*;", TEXT, re.M)}
LIFECYCLE = max(re.findall(r'case "\$cmd" in\s*\n\s+([a-z|]+)\)', TEXT),
                key=len).split("|")


def test_the_script_is_present_and_executable():
    assert TBCTL.is_file()
    assert TBCTL.stat().st_mode & 0o111


def test_remote_management_is_http_only():
    """No ssh, rsync or shared-filesystem path may come back."""
    for needle in ("remote_sh", "SSH_ARGS", "TB_HOST", "TB_REMOTE_HOME", "TB_SSH_PORT",
                   "install-remote", "cmd_sync", "cmd_deploy", "cmd_ssh", "cmd_tunnel"):
        assert needle not in TEXT, f"{needle} is back in bin/tbctl"


def test_remote_mode_is_decided_by_the_runtime_url():
    assert 'TB_RUNTIME_URL:=}' in TEXT
    assert 'RAPI="${TB_RUNTIME_URL:-http://localhost:$TB_RUNTIME_PORT}"' in TEXT


def test_every_dispatched_command_exists():
    assert "down" in LIFECYCLE and "up" in LIFECYCLE, LIFECYCLE
    for name in LIFECYCLE:
        assert name in ALIASES or name in DEFINED, \
            f"tbctl {name!r} is dispatched but cmd_{name} does not exist"


def test_short_aliases_are_defined():
    assert ALIASES.get("start") == "up"
    assert ALIASES.get("stop") == "down"
    assert ALIASES.get("pods") == "controllers"
    for target in ALIASES.values():
        assert target in DEFINED, f"alias target cmd_{target} does not exist"


def test_help_advertises_only_real_commands():
    header = TEXT.split("set -euo pipefail", 1)[0]
    for name in re.findall(r"^#   ([a-z][a-z-]*)[ |]", header, re.M):
        assert name.replace("-", "_") in DEFINED or name in ALIASES, \
            f"help advertises {name!r}, which is not implemented"
