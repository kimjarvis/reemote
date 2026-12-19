# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the hardware wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.waves.hardware
from reemote import waves


def test_waves_all_lists_hardware_namespace():
    assert "hardware" in waves.__all__


def test_hardware_wave_all_exports_vars_and_provision():
    assert waves.hardware.__all__ == ["HardwareProvisionVars", "provision"]
    assert callable(waves.hardware.provision)
    model = waves.hardware.HardwareProvisionVars
    assert model.model_fields["present"].default is True
    assert model.model_fields["remove_base_tools"].default is False


def test_hardware_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.waves.hardware.provision")
    assert module.provision is waves.hardware.provision
    assert module.HardwareProvisionVars is waves.hardware.HardwareProvisionVars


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


def test_hardware_module_namespace_is_unchanged():
    assert reemote.hardware.__name__ == "reemote.modules.hardware"
    assert waves.hardware is not reemote.hardware
