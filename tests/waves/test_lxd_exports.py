# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the ``lxd`` wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.waves.lxd
from reemote import waves


def test_waves_all_lists_the_lxd_namespace():
    assert "lxd" in waves.__all__


def test_lxd_wave_all_exports_vars_and_provision():
    assert waves.lxd.__all__ == ["LxdProvisionVars", "provision"]
    assert callable(waves.lxd.provision)
    assert waves.lxd.LxdProvisionVars.model_fields["present"].default is True


def test_lxd_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.waves.lxd.provision")
    assert module.provision is waves.lxd.provision
    assert module.LxdProvisionVars is waves.lxd.LxdProvisionVars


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


def test_lxd_module_namespace_is_unchanged():
    assert reemote.lxd.__name__ == "reemote.modules.lxd"
    assert waves.lxd is not reemote.lxd
