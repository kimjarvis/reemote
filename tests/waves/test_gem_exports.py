# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the gem wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.gem
from reemote import provision


def test_waves_all_lists_the_gem_namespace():
    assert "gem" in provision.__all__


def test_gem_wave_all_exports_vars_and_provision():
    assert provision.gem.__all__ == ["GemProvisionVars", "provision"]
    assert callable(provision.gem.provision)
    assert provision.gem.GemProvisionVars.model_fields["present"].default is True


def test_gem_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.gem.provision")
    assert module.provision is provision.gem.provision
    assert module.GemProvisionVars is provision.gem.GemProvisionVars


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


def test_gem_module_namespace_is_unchanged():
    assert reemote.gem.__name__ == "reemote.modules.gem"
    assert provision.gem is not reemote.gem