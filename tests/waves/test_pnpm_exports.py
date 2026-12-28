# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the ``pnpm`` wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.pnpm
from reemote import provision


def test_waves_all_lists_the_pnpm_namespace():
    assert "pnpm" in provision.__all__


def test_pnpm_wave_all_exports_vars_and_provision():
    assert provision.pnpm.__all__ == ["PnpmProvisionVars", "provision"]
    assert callable(provision.pnpm.provision)
    assert provision.pnpm.PnpmProvisionVars.model_fields["present"].default is True


def test_pnpm_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.pnpm.provision")
    assert module.provision is provision.pnpm.provision
    assert module.PnpmProvisionVars is provision.pnpm.PnpmProvisionVars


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


def test_pnpm_module_namespace_is_unchanged():
    assert reemote.pnpm.__name__ == "reemote.modules.pnpm"
    assert provision.pnpm is not reemote.pnpm
