# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the git wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.git
from reemote import provision


def test_waves_all_lists_the_git_namespace():
    assert "git" in provision.__all__


def test_git_wave_all_exports_vars_and_provision():
    assert provision.git.__all__ == ["GitProvisionVars", "provision"]
    assert callable(provision.git.provision)
    assert provision.git.GitProvisionVars.model_fields["present"].default is True


def test_git_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.git.provision")
    assert module.provision is provision.git.provision
    assert module.GitProvisionVars is provision.git.GitProvisionVars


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


def test_git_module_namespace_is_unchanged():
    assert reemote.git.__name__ == "reemote.modules.git"
    assert provision.git is not reemote.git
