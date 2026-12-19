# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the dnf wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.waves.dnf
from reemote import waves


def test_waves_all_lists_the_dnf_namespace():
    assert "dnf" in waves.__all__


def test_dnf_wave_all_exports_vars_and_provision():
    assert waves.dnf.__all__ == ["DnfProvisionVars", "provision"]
    assert callable(waves.dnf.provision)
    assert waves.dnf.DnfProvisionVars.model_fields["present"].default is True


def test_dnf_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.waves.dnf.provision")
    assert module.provision is waves.dnf.provision
    assert module.DnfProvisionVars is waves.dnf.DnfProvisionVars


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


def test_dnf_module_namespace_is_unchanged():
    assert reemote.dnf.__name__ == "reemote.modules.dnf"
    assert waves.dnf is not reemote.dnf
