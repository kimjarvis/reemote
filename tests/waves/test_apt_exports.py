# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the apt wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.apt
from reemote import provision


def test_waves_all_lists_the_apt_namespace():
    assert "apt" in provision.__all__


def test_apt_wave_all_exports_vars_and_provision():
    assert provision.apt.__all__ == ["AptProvisionVars", "provision"]
    assert callable(provision.apt.provision)
    assert provision.apt.AptProvisionVars.model_fields["present"].default is True


def test_apt_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.apt.provision")
    assert module.provision is provision.apt.provision
    assert module.AptProvisionVars is provision.apt.AptProvisionVars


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


def test_apt_module_namespace_is_unchanged():
    assert reemote.apt.__name__ == "reemote.modules.apt"
    assert provision.apt is not reemote.apt
