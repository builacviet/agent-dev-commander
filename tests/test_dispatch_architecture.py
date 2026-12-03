"""Dependency boundaries and credential-free installed-layout compatibility."""

import ast
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_package_dependencies_and_application_has_no_concrete_io():
    allowed = {
        "application": {"application"},
        "interfaces": {"application", "composition"},
        "composition": {"application", "infrastructure"},
        "infrastructure": {"application", "infrastructure"},
    }
    concrete = {"argparse", "fcntl", "os", "subprocess", "shutil", "http", "sys"}
    graph = {}
    for path in (ROOT / "commander").rglob("*.py"):
        if path.name == "__init__.py":
            continue
        layer = path.relative_to(ROOT / "commander").parts[0]
        module = ".".join(path.relative_to(ROOT).with_suffix("").parts)
        tree = ast.parse(path.read_text())
        imports = []
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert node.level == 0, path
                imports.append(node.module)
            elif isinstance(node, ast.Import):
                imports.extend(alias.name for alias in node.names)
        graph[module] = {name for name in imports if name.startswith("commander.")}
        for name in imports:
            assert not name.startswith("scripts"), path
            if name.startswith("commander."):
                assert name.split(".")[1] in allowed[layer], (path, name)
            if layer == "application":
                assert name.split(".")[0] not in concrete, (path, name)
        if layer == "application":
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    assert not any(
                        token in node.value
                        for token in (
                            "--porcelain",
                            "rev-parse",
                            "refs/heads/",
                            "github.com/",
                        )
                    ), path
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    assert node.func.attr not in {
                        "git",
                        "open",
                        "read_text",
                        "write_text",
                        "exists",
                        "mkdir",
                        "glob",
                        "stat",
                        "resolve",
                        "iterdir",
                        "home",
                        "is_dir",
                        "is_symlink",
                    }, path
        if layer == "composition":
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    assert node.func.attr not in {"execute", "inspect", "validate"}, (
                        path
                    )

    def visit(module, ancestors):
        assert module not in ancestors, module
        for dependency in graph.get(module, ()):
            visit(dependency, ancestors | {module})

    for module in graph:
        visit(module, set())


def test_explicit_package_allowlist_and_installed_entrypoints(tmp_path):
    rules = (ROOT / ".dockerignore").read_text().splitlines()
    assert rules[0] == "*"
    included = {
        line[1:]
        for line in rules
        if line.startswith("!commander/") and line.endswith(".py")
    }
    sources = {
        str(path.relative_to(ROOT)) for path in (ROOT / "commander").rglob("*.py")
    }
    assert included == sources
    assert not any("**" in line or line == "!commander/*" for line in rules)
    assert (
        "COPY commander/ /opt/commander-monitor/commander/"
        in (ROOT / "Dockerfile").read_text()
    )
    installed = tmp_path / "opt" / "commander-monitor"
    for name in included | {
        "scripts/codex_dispatch.py",
        "scripts/commander_monitor.py",
    }:
        destination = installed / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, destination)
    # No source checkout or PYTHONPATH is needed by either installed entrypoint.
    for argv, cwd in (
        ([str(installed / "scripts/codex_dispatch.py"), "--help"], tmp_path),
        (["-m", "scripts.commander_monitor", "--help"], installed),
    ):
        result = subprocess.run(
            [sys.executable, *argv],
            cwd=cwd,
            env={},
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert "usage:" in result.stdout
