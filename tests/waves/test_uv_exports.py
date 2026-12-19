# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the ``uv`` wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.waves.uv
from reemote import waves


def test_waves_all_lists_the_uv_namespace():
    assert "uv" in waves.__all__


def test_uv_wave_all_exports_vars_and_provision():
    assert waves.uv.__all__ == ["UvProvisionVars", "provision"]
    assert callable(waves.uv.provision)
    assert waves.uv.UvProvisionVars.model_fields["present"].default is True


def test_uv_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.waves.uv.provision")
    assert module.provision is waves.uv.provision
    assert module.UvProvisionVars is waves.uv.UvProvisionVars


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


def test_uv_module_namespace_is_unchanged():
    assert reemote.uv.__name__ == "reemote.modules.uv"
    assert waves.uv is not reemote.uv
