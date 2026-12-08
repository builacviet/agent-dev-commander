"""Check source launch compatibility and the actual Docker context boundary."""

import os
import subprocess
import sys

import pytest
from packaging_fixture import PROBE_FILES, ROOT, prepare, runtime_files


@pytest.mark.parametrize(
    "launcher", ("codex_dispatch", "commander_monitor", "one_command_dispatch")
)
@pytest.mark.parametrize("module", (False, True))
def test_source_launchers(launcher, module, tmp_path):
    args = (
        ["-m", f"scripts.{launcher}"]
        if module
        else [str(ROOT / "app/scripts" / f"{launcher}.py")]
    )
    result = subprocess.run(
        [sys.executable, *args, "--help"],
        check=False,
        cwd=ROOT / "app" if module else tmp_path,
        env={"PATH": os.environ["PATH"], "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr


def test_runtime_copy_boundary():
    copies = [
        line
        for line in (ROOT / "Dockerfile").read_text().splitlines()
        if line.startswith("COPY ")
    ]
    assert copies == [
        "COPY app/commander/ /opt/commander-monitor/commander/",
        "COPY app/scripts/commander_monitor.py app/scripts/codex_dispatch.py app/scripts/one_command_dispatch.py /opt/commander-monitor/scripts/",
        "COPY app/entrypoint.sh /usr/local/bin/entrypoint.sh",
    ]
    assert not any(
        line.strip().startswith("!")
        for line in (ROOT / ".dockerignore").read_text().splitlines()
    )


@pytest.mark.skipif(
    os.environ.get("COMMANDER_PACKAGING_DOCKER") != "1",
    reason="Actual Docker context check requires explicitly authorized hosted Docker",
)
def test_actual_docker_context(tmp_path):
    context = tmp_path / "context"
    prepare(context)
    # Use the actual ignore file, with a scratch exporter that reveals what Docker
    # received. No hand-written approximation of Docker's matching semantics.
    (context / "Dockerfile").write_text("FROM scratch\nCOPY . /\n")
    exported = tmp_path / "exported"
    subprocess.run(
        [
            "docker",
            "build",
            "--no-cache",
            "--output",
            f"type=local,dest={exported}",
            str(context),
        ],
        check=True,
        timeout=120,
    )
    actual = {
        path.relative_to(exported).as_posix()
        for path in exported.rglob("*")
        if path.is_file()
    }
    expected = {path.relative_to(ROOT).as_posix() for path in runtime_files()}
    expected.update(PROBE_FILES)
    # Docker reserves these two context-control files; engine versions can omit
    # them from COPY while still sending them to the builder.
    assert actual - {"Dockerfile", ".dockerignore"} == expected
    for name in expected:
        assert (exported / name).read_bytes() == (context / name).read_bytes()


def test_monitor_script_checkout_preserves_integrity(tmp_path):
    """Windows checkout must preserve the bytes covered by the SRI hash."""
    import base64
    import hashlib

    script = "app/commander/interfaces/monitor/static/monitor.js"
    subprocess.run(
        [
            "git",
            "-c",
            "core.autocrlf=true",
            "checkout-index",
            "--force",
            f"--prefix={tmp_path.as_posix()}/",
            script,
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        timeout=10,
    )
    digest = base64.b64encode(
        hashlib.sha256((tmp_path / script).read_bytes()).digest()
    ).decode()
    html = (ROOT / script).with_name("index.html").read_text()
    assert f'integrity="sha256-{digest}"' in html
