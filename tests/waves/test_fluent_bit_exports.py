# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the fluent_bit wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.fluent_bit
from reemote import provision


def test_waves_all_lists_the_fluent_bit_namespace():
    assert "fluent_bit" in provision.__all__


def test_fluent_bit_wave_all_exports_vars_and_provision():
    assert provision.fluent_bit.__all__ == ["FluentBitProvisionVars", "provision"]
    assert callable(provision.fluent_bit.provision)
    assert (
            provision.fluent_bit.FluentBitProvisionVars.model_fields["present"].default is True
    )


def test_fluent_bit_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.fluent_bit.provision")
    assert module.provision is provision.fluent_bit.provision
    assert module.FluentBitProvisionVars is provision.fluent_bit.FluentBitProvisionVars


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


def test_fluent_bit_module_namespace_is_unchanged():
    assert reemote.fluent_bit.__name__ == "reemote.modules.fluent_bit"
    assert provision.fluent_bit is not reemote.fluent_bit
