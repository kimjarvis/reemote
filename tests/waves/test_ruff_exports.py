# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the ``ruff`` wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.ruff
from reemote import provision


def test_ruff_wave_is_registered_in_waves_all():
    assert "ruff" in provision.__all__


def test_ruff_wave_all_exports_vars_and_provision():
    assert provision.ruff.__all__ == ["RuffProvisionVars", "provision"]
    assert callable(provision.ruff.provision)
    assert provision.ruff.RuffProvisionVars.model_fields["present"].default is True


def test_ruff_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.ruff.provision")
    assert module.provision is provision.ruff.provision
    assert module.RuffProvisionVars is provision.ruff.RuffProvisionVars


def test_waves_are_not_imported_into_reemote():
    tree = ast.parse(pathlib.Path(reemote.__file__).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] != "provision"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert not (
                    alias.name == "reemote.provision"
                    or alias.name.startswith("reemote.provision.")
                )


def test_ruff_module_namespace_is_unchanged():
    assert reemote.ruff.__name__ == "reemote.modules.ruff"
    assert provision.ruff is not reemote.ruff
