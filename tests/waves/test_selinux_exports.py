# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the ``reemote.provision`` package."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.selinux
from reemote import provision


def test_waves_all_lists_the_wave_namespaces():
    assert "selinux" in provision.__all__


def test_selinux_wave_all_exports_vars_and_provision():
    assert provision.selinux.__all__ == ["SelinuxProvisionVars", "provision"]
    assert callable(provision.selinux.provision)
    assert provision.selinux.SelinuxProvisionVars.model_fields["present"].default is True


def test_selinux_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.selinux.provision")
    assert module.provision is provision.selinux.provision
    assert module.SelinuxProvisionVars is provision.selinux.SelinuxProvisionVars


def test_waves_are_not_imported_into_reemote():
    tree = ast.parse(pathlib.Path(reemote.__file__).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] != "waves"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert not (
                    alias.name == "reemote.provision"
                    or alias.name.startswith("reemote.provision.")
                )


def test_selinux_module_namespace_is_unchanged():
    assert reemote.selinux.__name__ == "reemote.modules.selinux"
    assert provision.selinux is not reemote.selinux
