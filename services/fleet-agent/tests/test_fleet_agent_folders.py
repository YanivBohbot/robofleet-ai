"""The folders depend on each other in one direction only: `api -> agent -> tools -> config`.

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
    "memory": {"config"},
    "database_setup": {"config"},
    "tools": {"config", "memory", "database_setup"},
    "safety": {"config", "tools"},
    "monitoring": {"config", "tools"},
    "agent": {"config", "memory", "tools", "safety", "monitoring"},
    "api": {"config", "memory", "tools", "safety", "monitoring", "agent"},
    "evals": {"config", "memory", "tools", "safety", "agent"},
    "main": {"config", "api"},
}

Module = tuple[str, ...]  # ("tools", "backend", "records")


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


def test_a_folder_imports_only_the_folders_it_may() -> None:
    forbidden = [
        f"{'/'.join(module)}.py imports {'/'.join(imported)}"
        for module, imports in IMPORTS.items()
        for imported in imports
        if imported[0] != module[0] and imported[0] not in ALLOWED[module[0]]
    ]
    assert forbidden == []


def test_no_two_folders_and_no_two_files_import_each_other() -> None:
    folders: dict[Module, set[Module]] = defaultdict(set)
    for module, imports in IMPORTS.items():
        for imported in imports:
            for depth in (1, 2):  # `api` and `agent`, then `tools/backend` and `tools/telemetry`
                here, there = module[:depth], imported[:depth]
                both_are_folders = len(module) > depth and len(imported) > depth
                if both_are_folders and here != there and here[:-1] == there[:-1]:
                    folders[here].add(there)
    for graph in (ALLOWED, folders, IMPORTS):
        TopologicalSorter(graph).prepare()  # raises CycleError, which names the cycle


def test_the_request_object_imports_no_connection() -> None:
    # Every tool imports it: it knows the data sources by their description only.
    assert IMPORTS["tools", "fleet_request"] == {("tools", "data_sources")}
    assert IMPORTS["tools", "data_sources"] == set()
