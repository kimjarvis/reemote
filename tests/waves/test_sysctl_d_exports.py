# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the ``sysctl_d`` wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.sysctl_d
from reemote import provision


def test_sysctl_d_wave_is_registered_in_waves_all():
    assert "sysctl_d" in provision.__all__


def test_sysctl_d_wave_all_exports_vars_and_provision():
    assert provision.sysctl_d.__all__ == ["SysctlDProvisionVars", "provision"]
    assert callable(provision.sysctl_d.provision)
    assert provision.sysctl_d.SysctlDProvisionVars.model_fields["present"].default is True


def test_sysctl_d_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.sysctl_d.provision")
    assert module.provision is provision.sysctl_d.provision
    assert module.SysctlDProvisionVars is provision.sysctl_d.SysctlDProvisionVars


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


def test_sysctl_d_module_namespace_is_unchanged():
    assert reemote.sysctl_d.__name__ == "reemote.modules.sysctl_d"
    assert provision.sysctl_d is not reemote.sysctl_d
