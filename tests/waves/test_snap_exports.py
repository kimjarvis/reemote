# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the snap wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.waves.snap
from reemote import waves


def test_waves_all_lists_the_snap_namespace():
    assert "snap" in waves.__all__


def test_snap_wave_all_exports_vars_and_provision():
    assert waves.snap.__all__ == ["SnapProvisionVars", "provision"]
    assert callable(waves.snap.provision)
    assert waves.snap.SnapProvisionVars.model_fields["present"].default is True


def test_snap_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.waves.snap.provision")
    assert module.provision is waves.snap.provision
    assert module.SnapProvisionVars is waves.snap.SnapProvisionVars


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


def test_snap_module_namespace_is_unchanged():
    assert reemote.snap.__name__ == "reemote.modules.snap"
    assert waves.snap is not reemote.snap
