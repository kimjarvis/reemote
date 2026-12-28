# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the npm wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.npm
from reemote import provision


def test_waves_all_lists_the_npm_namespace():
    assert "npm" in provision.__all__


def test_npm_wave_all_exports_vars_and_provision():
    assert provision.npm.__all__ == ["NpmProvisionVars", "provision"]
    assert callable(provision.npm.provision)
    assert provision.npm.NpmProvisionVars.model_fields["present"].default is True


def test_npm_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.npm.provision")
    assert module.provision is provision.npm.provision
    assert module.NpmProvisionVars is provision.npm.NpmProvisionVars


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


def test_npm_module_namespace_is_unchanged():
    assert reemote.npm.__name__ == "reemote.modules.npm"
    assert provision.npm is not reemote.npm
