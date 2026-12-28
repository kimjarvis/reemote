# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the ``lxc`` wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.lxc
from reemote import provision


def test_waves_all_lists_the_lxc_namespace():
    assert "lxc" in provision.__all__


def test_lxc_wave_all_exports_vars_and_provision():
    assert provision.lxc.__all__ == ["LxcProvisionVars", "provision"]
    assert callable(provision.lxc.provision)
    assert provision.lxc.LxcProvisionVars.model_fields["present"].default is True


def test_lxc_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.lxc.provision")
    assert module.provision is provision.lxc.provision
    assert module.LxcProvisionVars is provision.lxc.LxcProvisionVars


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


def test_lxc_module_namespace_is_unchanged():
    assert reemote.lxc.__name__ == "reemote.modules.lxc"
    assert provision.lxc is not reemote.lxc
