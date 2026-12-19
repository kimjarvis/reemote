# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the gpg wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.waves.gpg
from reemote import waves


def test_waves_all_lists_the_gpg_namespace():
    assert "gpg" in waves.__all__


def test_gpg_wave_all_exports_vars_and_provision():
    assert waves.gpg.__all__ == ["GpgProvisionVars", "provision"]
    assert callable(waves.gpg.provision)
    assert waves.gpg.GpgProvisionVars.model_fields["present"].default is True


def test_gpg_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.waves.gpg.provision")
    assert module.provision is waves.gpg.provision
    assert module.GpgProvisionVars is waves.gpg.GpgProvisionVars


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


def test_gpg_module_namespace_is_unchanged():
    assert reemote.gpg.__name__ == "reemote.modules.gpg"
    assert waves.gpg is not reemote.gpg
