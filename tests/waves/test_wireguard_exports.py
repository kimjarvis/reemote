# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the wireguard wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.waves.wireguard
from reemote import waves


def test_waves_all_lists_the_wireguard_namespace():
    assert "wireguard" in waves.__all__


def test_wireguard_wave_all_exports_vars_and_provision():
    assert waves.wireguard.__all__ == ["WireguardProvisionVars", "provision"]
    assert callable(waves.wireguard.provision)
    assert (
        waves.wireguard.WireguardProvisionVars.model_fields["present"].default is True
    )


def test_wireguard_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.waves.wireguard.provision")
    assert module.provision is waves.wireguard.provision
    assert (
        module.WireguardProvisionVars is waves.wireguard.WireguardProvisionVars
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


def test_wireguard_module_namespace_is_unchanged():
    assert reemote.wireguard.__name__ == "reemote.modules.wireguard"
    assert waves.wireguard is not reemote.wireguard
