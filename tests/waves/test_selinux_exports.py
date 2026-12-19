# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the ``reemote.waves`` package."""

import ast
import importlib
import pathlib

import reemote
import reemote.waves.selinux
from reemote import waves


def test_waves_all_lists_the_wave_namespaces():
    assert "selinux" in waves.__all__


def test_selinux_wave_all_exports_vars_and_provision():
    assert waves.selinux.__all__ == ["SelinuxProvisionVars", "provision"]
    assert callable(waves.selinux.provision)
    assert waves.selinux.SelinuxProvisionVars.model_fields["present"].default is True


def test_selinux_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.waves.selinux.provision")
    assert module.provision is waves.selinux.provision
    assert module.SelinuxProvisionVars is waves.selinux.SelinuxProvisionVars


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


def test_selinux_module_namespace_is_unchanged():
    assert reemote.selinux.__name__ == "reemote.modules.selinux"
    assert waves.selinux is not reemote.selinux
