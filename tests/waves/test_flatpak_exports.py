# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the flatpak wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.flatpak
from reemote import provision


def test_waves_all_lists_the_flatpak_namespace():
    assert "flatpak" in provision.__all__


def test_flatpak_wave_all_exports_vars_and_provision():
    assert provision.flatpak.__all__ == ["FlatpakProvisionVars", "provision"]
    assert callable(provision.flatpak.provision)
    assert (
            provision.flatpak.FlatpakProvisionVars.model_fields["present"].default is True
    )


def test_flatpak_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.flatpak.provision")
    assert module.provision is provision.flatpak.provision
    assert module.FlatpakProvisionVars is provision.flatpak.FlatpakProvisionVars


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


def test_flatpak_module_namespace_is_unchanged():
    assert reemote.flatpak.__name__ == "reemote.modules.flatpak"
    assert provision.flatpak is not reemote.flatpak
