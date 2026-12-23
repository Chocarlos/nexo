from __future__ import annotations

import pytest

from nexo.graph_file_metadata import integer_metadata, relative_graph_path, static_loc_ceilings


def test_literal_ceiling_is_read_without_executing_project_code():
    source = "raise RuntimeError('never run')\nLOC_CEILINGS: dict[str,int] = {'src/a.py': 23}\n"
    assert static_loc_ceilings(source) == {"src/a.py": 23}


@pytest.mark.parametrize(
    "source", ["LOC_CEILINGS = load_rules()", "LOC_CEILINGS = {'x.py': call()}", "not valid python ("]
)
def test_dynamic_or_invalid_ceilings_are_unknown(source):
    assert static_loc_ceilings(source) == {}


@pytest.mark.parametrize(
    "mutation",
    [
        "LOC_CEILINGS.update({'a.py': 33})",
        "LOC_CEILINGS['a.py'] = 33",
        "del LOC_CEILINGS['a.py']",
        "LOC_CEILINGS |= {'a.py': 33}",
        "alias = LOC_CEILINGS\nalias.clear()",
    ],
)
def test_mutated_dictionary_is_not_presented_as_literal_ceiling(mutation):
    assert static_loc_ceilings("LOC_CEILINGS = {'a.py': 17}\n" + mutation) == {}


def test_checker_can_read_declared_budget_without_invalidating_it():
    source = "LOC_CEILINGS = {'a.py': 17}\ndef check():\n    return sorted(LOC_CEILINGS.items())\n"
    assert static_loc_ceilings(source) == {"a.py": 17}


def test_cached_metadata_does_not_accept_invalid_paths_or_numbers():
    assert integer_metadata(
        {
            "../outside.py": 3,
            "C:/outside.py": 3,
            "/outside.py": 3,
            "a.py": True,
            "b.py": -1,
            "c.py": "12",
            "pkg\\ok.py": 12,
        }
    ) == {"pkg/ok.py": 12}
    assert integer_metadata({"a.py": 0}, minimum=1) == {}


@pytest.mark.parametrize("path", ["../outside.py", "a/../../outside.py", "C:\\outside.py", "/outside.py", ""])
def test_source_path_must_be_relative_to_project(path):
    assert relative_graph_path(path) is None
