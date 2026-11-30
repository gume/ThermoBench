"""Every app builds from its own folder.

Compose resolves a relative `build:` context from the *project directory* (the
service folder), never from the file that declares it. So `build: .` inside
`apps/foo/docker-compose.yml` builds the service root — the simulator — and the app
runs the wrong image while looking perfectly healthy. That is exactly what happened
to the HeatpumpsN controller: `thermobench-heatpumpsn` was a second simulator.
"""
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def app_composes() -> list[Path]:
    return sorted((ROOT / "apps").glob("*/docker-compose.yml"))


def builds(path: Path) -> list[tuple[str, str, str | None]]:
    """(service, context, dockerfile) for every service that builds something."""
    data = yaml.safe_load(path.read_text()) or {}
    out = []
    for name, service in (data.get("services") or {}).items():
        build = (service or {}).get("build")
        if build is None:
            continue
        if isinstance(build, str):
            out.append((str(name), build, None))
        else:
            out.append((str(name), str(build.get("context", ".")),
                        build.get("dockerfile")))
    return out


def test_there_are_apps_to_check():
    assert [p.parent.name for p in app_composes()], "no apps/*/docker-compose.yml"


def test_every_build_context_exists():
    for path in app_composes():
        for service, context, _ in builds(path):
            resolved = (ROOT / context).resolve()
            assert resolved.is_dir(), f"{path.parent.name}/{service}: {context} missing"


def test_no_app_builds_the_service_root():
    """The service root belongs to the simulator; another app must not use it."""
    for path in app_composes():
        for service, context, _ in builds(path):
            resolved = (ROOT / context).resolve()
            assert resolved != ROOT.resolve(), (
                f"{path.parent.name}/{service} builds {context!r}, which is the service "
                "root (the simulator). Name the app folder, e.g. ./apps/"
                f"{path.parent.name}")


def test_every_build_context_is_inside_its_own_app():
    for path in app_composes():
        app_dir = path.parent.resolve()
        for service, context, _ in builds(path):
            resolved = (ROOT / context).resolve()
            assert resolved == app_dir or app_dir in resolved.parents, (
                f"{path.parent.name}/{service} builds {context!r}, which is outside "
                f"apps/{path.parent.name}")


@pytest.mark.parametrize("path", app_composes(), ids=lambda p: p.parent.name)
def test_a_named_dockerfile_is_there(path):
    for service, context, dockerfile in builds(path):
        if dockerfile:
            assert (ROOT / context / dockerfile).is_file(), \
                f"{path.parent.name}/{service}: {context}/{dockerfile} missing"


def test_the_controller_image_comes_from_the_controller_sources():
    """The failure this file exists for, stated as the expected configuration."""
    path = ROOT / "apps" / "heatpumpsn" / "docker-compose.yml"
    [(service, context, dockerfile)] = builds(path)
    assert service == "heatpumpsn"
    assert (ROOT / context).resolve() == (ROOT / "apps" / "heatpumpsn").resolve()
    assert (ROOT / context / (dockerfile or "Dockerfile")).is_file()
