"""The folders depend on each other in one direction only: `api -> agent -> safety -> config`.

Inside `agent/`, each folder also has its own list: `hooks -> middleware -> tools -> state`.

This test reads the `import` lines of the code; it runs nothing. When it fails, the file is
probably in the wrong folder, or it asks for something its caller should give it.
"""

import ast
from collections import defaultdict
from graphlib import TopologicalSorter
from pathlib import Path

import robofleet_fleet_agent

SOURCE = Path(robofleet_fleet_agent.__file__).parent

# What each folder may import. `main.py` starts the service, `evals/` measures it from outside.
ALLOWED = {
    "config": set(),
    "database_setup": {"config"},
    "safety": {"config"},
    "agent": {"config", "database_setup", "safety"},
    "api": {"config", "safety", "agent"},
    "evals": {"config", "safety", "agent"},
    "main": {"config", "api"},
}

# The same for each folder and file of `agent/`: what it may import of `agent/`, then of the rest.
# `build_agent.py` and `run_agent.py` put the parts together: only `approval/` may import them.
ALLOWED_IN_AGENT = {
    "limits": set(),
    "fleet_request": {"tools"},  # its `data_sources.py` only: see the last test
    "state": {"config"},
    "context": {"state"},
    "memory": {"config"},
    "models": {"limits", "config"},
    "retries": set(),
    "tools": {"fleet_request", "state", "config", "database_setup"},
    "prompts": set(),
    "middleware": {"fleet_request", "state", "tools", "config"},
    "hooks": {"fleet_request", "middleware", "tools", "config"},
    "structured_output": {"fleet_request", "limits", "tools", "safety"},
    "approval": {
        "build_agent",
        "run_agent",
        "fleet_request",
        "structured_output",
        "tools",
        "config",
    },
    "build_agent": {
        "approval",
        "context",
        "hooks",
        "middleware",
        "prompts",
        "retries",
        "structured_output",
        "tools",
        "config",
    },
    "run_agent": {
        "approval",
        "build_agent",
        "fleet_request",
        "limits",
        "structured_output",
        "tools",
    },
}

Module = tuple[str, ...]  # ("agent", "tools", "backend", "robot_access")


def _imports_of(file: Path) -> set[Module]:
    """The modules of this package that a file imports, wherever the `import` is in the file."""
    folder = file.relative_to(SOURCE).parts[:-1]
    found: set[Module] = set()
    for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names = [name.name.split(".") for name in node.names]
            found |= {tuple(parts[1:]) for parts in names if parts[0] == SOURCE.name}
        if not isinstance(node, ast.ImportFrom):
            continue
        parts = tuple(node.module.split(".")) if node.module else ()
        if node.level:  # `from ..config.settings import X`
            parts = folder[: len(folder) - node.level + 1] + parts
        elif parts[0] == SOURCE.name:
            parts = parts[1:]
        else:
            continue
        for name in node.names:  # `from . import x`: x may be a module
            path = SOURCE.joinpath(*parts, name.name)
            is_module = path.is_dir() or path.with_suffix(".py").is_file()
            found.add((*parts, name.name) if is_module else parts)
    return found - {()}


IMPORTS: dict[Module, set[Module]] = {
    file.relative_to(SOURCE).with_suffix("").parts: _imports_of(file)
    for file in SOURCE.rglob("*.py")
    if file.name != "__init__.py"
}


def _may_import(module: Module, imported: Module) -> bool:
    if imported[0] != module[0] and imported[0] not in ALLOWED[module[0]]:
        return False
    if module[0] != "agent":
        return True
    place = imported[1] if imported[0] == "agent" else imported[0]
    return place == module[1] or place in ALLOWED_IN_AGENT[module[1]]


def test_a_folder_imports_only_the_folders_it_may() -> None:
    forbidden = [
        f"{'/'.join(module)}.py imports {'/'.join(imported)}"
        for module, imports in IMPORTS.items()
        for imported in imports
        if not _may_import(module, imported)
    ]
    assert forbidden == []


def test_no_two_folders_and_no_two_files_import_each_other() -> None:
    folders: dict[Module, set[Module]] = defaultdict(set)
    for module, imports in IMPORTS.items():
        for imported in imports:
            # `api` and `agent`, `agent/hooks` and `agent/tools`, `tools/backend` and `telemetry`
            for depth in (1, 2, 3):
                here, there = module[:depth], imported[:depth]
                both_are_folders = len(module) > depth and len(imported) > depth
                if both_are_folders and here != there and here[:-1] == there[:-1]:
                    folders[here].add(there)
    for graph in (ALLOWED, folders, IMPORTS):
        TopologicalSorter(graph).prepare()  # raises CycleError, which names the cycle


def test_the_request_object_imports_no_connection() -> None:
    # Every tool imports it: it knows the data sources by their description only.
    data_sources = ("agent", "tools", "data_sources")
    assert IMPORTS["agent", "fleet_request"] == {data_sources}
    assert IMPORTS[data_sources] == set()
