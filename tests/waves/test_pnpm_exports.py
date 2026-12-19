# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the ``pnpm`` wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.waves.pnpm
from reemote import waves


def test_waves_all_lists_the_pnpm_namespace():
    assert "pnpm" in waves.__all__


def test_pnpm_wave_all_exports_vars_and_provision():
    assert waves.pnpm.__all__ == ["PnpmProvisionVars", "provision"]
    assert callable(waves.pnpm.provision)
    assert waves.pnpm.PnpmProvisionVars.model_fields["present"].default is True


def test_pnpm_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.waves.pnpm.provision")
    assert module.provision is waves.pnpm.provision
    assert module.PnpmProvisionVars is waves.pnpm.PnpmProvisionVars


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


def test_pnpm_module_namespace_is_unchanged():
    assert reemote.pnpm.__name__ == "reemote.modules.pnpm"
    assert waves.pnpm is not reemote.pnpm
