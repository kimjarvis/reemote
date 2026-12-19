# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the flatpak wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.waves.flatpak
from reemote import waves


def test_waves_all_lists_the_flatpak_namespace():
    assert "flatpak" in waves.__all__


def test_flatpak_wave_all_exports_vars_and_provision():
    assert waves.flatpak.__all__ == ["FlatpakProvisionVars", "provision"]
    assert callable(waves.flatpak.provision)
    assert (
        waves.flatpak.FlatpakProvisionVars.model_fields["present"].default is True
    )


def test_flatpak_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.waves.flatpak.provision")
    assert module.provision is waves.flatpak.provision
    assert module.FlatpakProvisionVars is waves.flatpak.FlatpakProvisionVars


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


def test_flatpak_module_namespace_is_unchanged():
    assert reemote.flatpak.__name__ == "reemote.modules.flatpak"
    assert waves.flatpak is not reemote.flatpak
