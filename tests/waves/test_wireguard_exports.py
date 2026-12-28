# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the wireguard wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.wireguard
from reemote import provision


def test_waves_all_lists_the_wireguard_namespace():
    assert "wireguard" in provision.__all__


def test_wireguard_wave_all_exports_vars_and_provision():
    assert provision.wireguard.__all__ == ["WireguardProvisionVars", "provision"]
    assert callable(provision.wireguard.provision)
    assert (
            provision.wireguard.WireguardProvisionVars.model_fields["present"].default is True
    )


def test_wireguard_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.wireguard.provision")
    assert module.provision is provision.wireguard.provision
    assert (
            module.WireguardProvisionVars is provision.wireguard.WireguardProvisionVars
    )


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


def test_wireguard_module_namespace_is_unchanged():
    assert reemote.wireguard.__name__ == "reemote.modules.wireguard"
    assert provision.wireguard is not reemote.wireguard
