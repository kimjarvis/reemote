# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the go wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.waves.go
from reemote import waves


def test_waves_all_lists_the_go_namespace():
    assert "go" in waves.__all__


def test_go_wave_all_exports_vars_and_provision():
    assert waves.go.__all__ == ["GoProvisionVars", "provision"]
    assert callable(waves.go.provision)
    assert waves.go.GoProvisionVars.model_fields["present"].default is True


def test_go_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.waves.go.provision")
    assert module.provision is waves.go.provision
    assert module.GoProvisionVars is waves.go.GoProvisionVars


def test_waves_are_not_imported_into_reemote():
    tree = ast.parse(pathlib.Path(reemote.__file__).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] != "waves"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert not (
                    alias.name == "reemote.waves"
                    or alias.name.startswith("reemote.waves.")
                )


def test_go_module_namespace_is_unchanged():
    assert reemote.go.__name__ == "reemote.modules.go"
    assert waves.go is not reemote.go
