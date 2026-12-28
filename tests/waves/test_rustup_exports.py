# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the ``reemote.provision`` package."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.rustup
from reemote import provision


def test_waves_all_lists_the_wave_namespaces():
    assert "rustup" in provision.__all__


def test_rustup_wave_all_exports_vars_and_provision():
    assert provision.rustup.__all__ == ["RustupProvisionVars", "provision"]
    assert callable(provision.rustup.provision)
    assert provision.rustup.RustupProvisionVars.model_fields["present"].default is True


def test_rustup_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.rustup.provision")
    assert module.provision is provision.rustup.provision
    assert module.RustupProvisionVars is provision.rustup.RustupProvisionVars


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


def test_rustup_module_namespace_is_unchanged():
    assert reemote.rustup.__name__ == "reemote.modules.rustup"
    assert provision.rustup is not reemote.rustup
