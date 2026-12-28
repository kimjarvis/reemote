# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the ``uv`` wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.uv
from reemote import provision


def test_waves_all_lists_the_uv_namespace():
    assert "uv" in provision.__all__


def test_uv_wave_all_exports_vars_and_provision():
    assert provision.uv.__all__ == ["UvProvisionVars", "provision"]
    assert callable(provision.uv.provision)
    assert provision.uv.UvProvisionVars.model_fields["present"].default is True


def test_uv_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.uv.provision")
    assert module.provision is provision.uv.provision
    assert module.UvProvisionVars is provision.uv.UvProvisionVars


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


def test_uv_module_namespace_is_unchanged():
    assert reemote.uv.__name__ == "reemote.modules.uv"
    assert provision.uv is not reemote.uv
