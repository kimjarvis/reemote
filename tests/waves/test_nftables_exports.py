# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the nftables wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.nftables
from reemote import provision


def test_waves_all_lists_the_nftables_namespace():
    assert "nftables" in provision.__all__


def test_nftables_wave_all_exports_vars_and_provision():
    assert provision.nftables.__all__ == ["NftablesProvisionVars", "provision"]
    assert callable(provision.nftables.provision)
    model = provision.nftables.NftablesProvisionVars
    assert model.model_fields["present"].default is True


def test_nftables_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.nftables.provision")
    assert module.provision is provision.nftables.provision
    assert (
            module.NftablesProvisionVars is provision.nftables.NftablesProvisionVars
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


def test_nftables_module_namespace_is_unchanged():
    assert reemote.nftables.__name__ == "reemote.modules.nftables"
    assert provision.nftables is not reemote.nftables
