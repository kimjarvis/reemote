# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the ``reemote.waves`` package."""

import ast
import importlib
import pathlib

import reemote
import reemote.waves.rustup
from reemote import waves


def test_waves_all_lists_the_wave_namespaces():
    assert "rustup" in waves.__all__


def test_rustup_wave_all_exports_vars_and_provision():
    assert waves.rustup.__all__ == ["RustupProvisionVars", "provision"]
    assert callable(waves.rustup.provision)
    assert waves.rustup.RustupProvisionVars.model_fields["present"].default is True


def test_rustup_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.waves.rustup.provision")
    assert module.provision is waves.rustup.provision
    assert module.RustupProvisionVars is waves.rustup.RustupProvisionVars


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


def test_rustup_module_namespace_is_unchanged():
    assert reemote.rustup.__name__ == "reemote.modules.rustup"
    assert waves.rustup is not reemote.rustup
