# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the systemd wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.systemd
from reemote import provision


def test_waves_all_lists_the_systemd_namespace():
    assert "systemd" in provision.__all__


def test_systemd_wave_all_exports_vars_and_provision():
    assert provision.systemd.__all__ == ["SystemdProvisionVars", "provision"]
    assert callable(provision.systemd.provision)
    assert provision.systemd.SystemdProvisionVars.model_fields["present"].default is True


def test_systemd_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.systemd.provision")
    assert module.provision is provision.systemd.provision
    assert module.SystemdProvisionVars is provision.systemd.SystemdProvisionVars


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


def test_systemd_module_namespace_is_unchanged():
    assert reemote.systemd.__name__ == "reemote.modules.systemd"
    assert provision.systemd is not reemote.systemd
