# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the ``dev_hosts`` wave namespace."""

import ast
import importlib
import pathlib

import reemote
from reemote import provision


def test_waves_all_lists_the_dev_hosts_namespace():
    assert "dev_hosts" in provision.__all__
    assert provision.__all__ == sorted(provision.__all__)


def test_dev_hosts_wave_all_exports_vars_and_provision():
    assert provision.dev_hosts.__all__ == ["DevHostsProvisionVars", "provision"]
    assert callable(provision.dev_hosts.provision)
    model_fields = provision.dev_hosts.DevHostsProvisionVars.model_fields
    assert model_fields["guests_file"].is_required()
    assert model_fields["present"].default is True


def test_dev_hosts_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.dev_hosts.provision")
    assert module.provision is provision.dev_hosts.provision
    assert module.DevHostsProvisionVars is provision.dev_hosts.DevHostsProvisionVars


def test_provision_waves_are_not_imported_into_reemote():
    tree = ast.parse(pathlib.Path(reemote.__file__).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            parts = (node.module or "").split(".")
            assert parts[:1] != ["provision"]
            assert parts[:3] != ["reemote", "provision"]
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert not (
                    alias.name == "reemote.provision"
                    or alias.name.startswith("reemote.provision.")
                )
