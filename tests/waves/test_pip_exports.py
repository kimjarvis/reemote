# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the ``pip`` wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.waves.pip
from reemote import waves


def test_waves_all_lists_the_pip_namespace():
    assert "pip" in waves.__all__


def test_pip_wave_all_exports_vars_and_provision():
    assert waves.pip.__all__ == ["PipProvisionVars", "provision"]
    assert callable(waves.pip.provision)
    assert waves.pip.PipProvisionVars.model_fields["present"].default is True


def test_pip_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.waves.pip.provision")
    assert module.provision is waves.pip.provision
    assert module.PipProvisionVars is waves.pip.PipProvisionVars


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


def test_pip_module_namespace_is_unchanged():
    assert reemote.pip.__name__ == "reemote.modules.pip"
    assert waves.pip is not reemote.pip
