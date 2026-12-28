# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the ``lxd`` wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.lxd
from reemote import provision


def test_waves_all_lists_the_lxd_namespace():
    assert "lxd" in provision.__all__


def test_lxd_wave_all_exports_vars_and_provision():
    assert provision.lxd.__all__ == ["LxdProvisionVars", "provision"]
    assert callable(provision.lxd.provision)
    assert provision.lxd.LxdProvisionVars.model_fields["present"].default is True


def test_lxd_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.lxd.provision")
    assert module.provision is provision.lxd.provision
    assert module.LxdProvisionVars is provision.lxd.LxdProvisionVars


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


def test_lxd_module_namespace_is_unchanged():
    assert reemote.lxd.__name__ == "reemote.modules.lxd"
    assert provision.lxd is not reemote.lxd
