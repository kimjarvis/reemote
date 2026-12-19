# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the systemd_networkd wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.waves.systemd_networkd
from reemote import waves


def test_waves_all_lists_the_systemd_networkd_namespace():
    assert "systemd_networkd" in waves.__all__


def test_systemd_networkd_wave_all_exports_vars_and_provision():
    assert waves.systemd_networkd.__all__ == [
        "SystemdNetworkdProvisionVars",
        "provision",
    ]
    assert callable(waves.systemd_networkd.provision)
    model = waves.systemd_networkd.SystemdNetworkdProvisionVars
    assert model.model_fields["present"].default is True


def test_systemd_networkd_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.waves.systemd_networkd.provision")
    assert module.provision is waves.systemd_networkd.provision
    assert (
        module.SystemdNetworkdProvisionVars
        is waves.systemd_networkd.SystemdNetworkdProvisionVars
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


def test_systemd_networkd_module_namespace_is_unchanged():
    assert reemote.systemd_networkd.__name__ == "reemote.modules.systemd_networkd"
    assert waves.systemd_networkd is not reemote.systemd_networkd
