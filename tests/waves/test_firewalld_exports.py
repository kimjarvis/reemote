# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the firewalld wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.waves.firewalld
from reemote import waves


def test_waves_all_lists_the_firewalld_namespace():
    assert "firewalld" in waves.__all__


def test_firewalld_wave_all_exports_vars_and_provision():
    assert waves.firewalld.__all__ == ["FirewalldProvisionVars", "provision"]
    assert callable(waves.firewalld.provision)
    assert (
        waves.firewalld.FirewalldProvisionVars.model_fields["present"].default is True
    )


def test_firewalld_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.waves.firewalld.provision")
    assert module.provision is waves.firewalld.provision
    assert (
        module.FirewalldProvisionVars is waves.firewalld.FirewalldProvisionVars
    )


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


def test_firewalld_module_namespace_is_unchanged():
    assert reemote.firewalld.__name__ == "reemote.modules.firewalld"
    assert waves.firewalld is not reemote.firewalld
