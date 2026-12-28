# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the buildx wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.buildx
from reemote import provision


def test_waves_all_lists_the_wave_namespaces():
    assert "buildx" in provision.__all__


def test_buildx_wave_all_exports_vars_and_provision():
    assert provision.buildx.__all__ == ["BuildxProvisionVars", "provision"]
    assert callable(provision.buildx.provision)
    assert provision.buildx.BuildxProvisionVars.model_fields["present"].default is True


def test_buildx_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.buildx.provision")
    assert module.provision is provision.buildx.provision
    assert module.BuildxProvisionVars is provision.buildx.BuildxProvisionVars


def test_waves_are_not_imported_into_reemote():
    tree = ast.parse(pathlib.Path(reemote.__file__).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] != "provision"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert not (
                    alias.name == "reemote.provision"
                    or alias.name.startswith("reemote.provision.")
                )


def test_buildx_module_namespace_is_unchanged():
    assert reemote.buildx.__name__ == "reemote.modules.buildx"
    assert provision.buildx is not reemote.buildx
