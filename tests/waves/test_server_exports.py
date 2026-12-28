# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the ``server`` wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.server
from reemote import provision


def test_server_wave_is_registered_in_waves_all():
    assert "server" in provision.__all__


def test_server_wave_all_exports_vars_and_provision():
    assert provision.server.__all__ == ["ServerProvisionVars", "provision"]
    assert callable(provision.server.provision)
    assert provision.server.ServerProvisionVars.model_fields["present"].default is True


def test_server_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.server.provision")
    assert module.provision is provision.server.provision
    assert module.ServerProvisionVars is provision.server.ServerProvisionVars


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


def test_server_module_namespace_is_unchanged():
    assert reemote.server.__name__ == "reemote.modules.server"
    assert provision.server is not reemote.server
