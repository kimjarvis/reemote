# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the sysctl wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.sysctl
from reemote import provision


def test_waves_all_lists_the_sysctl_namespace():
    assert "sysctl" in provision.__all__


def test_sysctl_wave_all_exports_vars_and_provision():
    assert provision.sysctl.__all__ == ["SysctlProvisionVars", "provision"]
    assert callable(provision.sysctl.provision)
    assert provision.sysctl.SysctlProvisionVars.model_fields["present"].default is True


def test_sysctl_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.sysctl.provision")
    assert module.provision is provision.sysctl.provision
    assert module.SysctlProvisionVars is provision.sysctl.SysctlProvisionVars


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


def test_sysctl_module_namespace_is_unchanged():
    assert reemote.sysctl.__name__ == "reemote.modules.sysctl"
    assert provision.sysctl is not reemote.sysctl
