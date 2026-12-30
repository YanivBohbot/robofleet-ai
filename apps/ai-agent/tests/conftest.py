"""Shared pytest setup of the fleet agent tests.

Role in the test suite: this file sits at the root of `tests/`, so pytest puts this folder on
`sys.path`; the test modules in the sub-folders (mirroring `src/`) can then import the shared
doubles with `from fleet_agent_fakes import ...`. Test file names start with `test_fleet_agent_`
so they stay unique across the repository (no `__init__.py`, rootdir-based imports) and so
`pytest -k fleet_agent` selects them.
"""
