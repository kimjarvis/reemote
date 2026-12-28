# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the ufw wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.ufw
from reemote import provision


def test_waves_all_lists_the_ufw_namespace():
    assert "ufw" in provision.__all__


def test_ufw_wave_all_exports_vars_and_provision():
    assert provision.ufw.__all__ == ["UfwProvisionVars", "provision"]
    assert callable(provision.ufw.provision)
    assert provision.ufw.UfwProvisionVars.model_fields["present"].default is True


def test_ufw_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.ufw.provision")
    assert module.provision is provision.ufw.provision
    assert module.UfwProvisionVars is provision.ufw.UfwProvisionVars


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


def test_ufw_module_namespace_is_unchanged():
    assert reemote.ufw.__name__ == "reemote.modules.ufw"
    assert provision.ufw is not reemote.ufw
