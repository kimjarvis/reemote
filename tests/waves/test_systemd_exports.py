# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the systemd wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.waves.systemd
from reemote import waves


def test_waves_all_lists_the_systemd_namespace():
    assert "systemd" in waves.__all__


def test_systemd_wave_all_exports_vars_and_provision():
    assert waves.systemd.__all__ == ["SystemdProvisionVars", "provision"]
    assert callable(waves.systemd.provision)
    assert waves.systemd.SystemdProvisionVars.model_fields["present"].default is True


def test_systemd_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.waves.systemd.provision")
    assert module.provision is waves.systemd.provision
    assert module.SystemdProvisionVars is waves.systemd.SystemdProvisionVars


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


def test_systemd_module_namespace_is_unchanged():
    assert reemote.systemd.__name__ == "reemote.modules.systemd"
    assert waves.systemd is not reemote.systemd
