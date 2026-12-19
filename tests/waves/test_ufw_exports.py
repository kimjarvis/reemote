# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the ufw wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.waves.ufw
from reemote import waves


def test_waves_all_lists_the_ufw_namespace():
    assert "ufw" in waves.__all__


def test_ufw_wave_all_exports_vars_and_provision():
    assert waves.ufw.__all__ == ["UfwProvisionVars", "provision"]
    assert callable(waves.ufw.provision)
    assert waves.ufw.UfwProvisionVars.model_fields["present"].default is True


def test_ufw_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.waves.ufw.provision")
    assert module.provision is waves.ufw.provision
    assert module.UfwProvisionVars is waves.ufw.UfwProvisionVars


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


def test_ufw_module_namespace_is_unchanged():
    assert reemote.ufw.__name__ == "reemote.modules.ufw"
    assert waves.ufw is not reemote.ufw
