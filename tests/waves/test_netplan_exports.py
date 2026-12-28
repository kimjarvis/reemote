# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the netplan wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.netplan
from reemote import provision


def test_waves_all_lists_the_netplan_namespace():
    assert "netplan" in provision.__all__


def test_netplan_wave_all_exports_vars_and_provision():
    assert provision.netplan.__all__ == ["NetplanProvisionVars", "provision"]
    assert callable(provision.netplan.provision)
    model = provision.netplan.NetplanProvisionVars
    assert model.model_fields["present"].default is True
    assert model.model_fields["remove_base_package"].default is False


def test_netplan_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.netplan.provision")
    assert module.provision is provision.netplan.provision
    assert module.NetplanProvisionVars is provision.netplan.NetplanProvisionVars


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


def test_netplan_module_namespace_is_unchanged():
    assert reemote.netplan.__name__ == "reemote.modules.netplan"
    assert provision.netplan is not reemote.netplan
