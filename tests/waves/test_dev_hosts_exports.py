# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the ``scripts.dev_hosts`` wave namespace."""

import ast
import importlib
import pathlib

import reemote
from reemote import provision
from scripts import dev_hosts


def test_waves_all_excludes_the_scripts_only_dev_hosts_namespace():
    assert "dev_hosts" not in provision.__all__
    assert not hasattr(provision, "dev_hosts")
    assert provision.__all__ == sorted(provision.__all__)


def test_dev_hosts_wave_all_exports_vars_and_provision():
    assert dev_hosts.__all__ == ["DevHostsProvisionVars", "provision"]
    assert callable(dev_hosts.provision)
    model_fields = dev_hosts.DevHostsProvisionVars.model_fields
    assert model_fields["guests_file"].is_required()
    assert model_fields["present"].default is True


def test_dev_hosts_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("scripts.dev_hosts.provision")
    assert module.provision is dev_hosts.provision
    assert module.DevHostsProvisionVars is dev_hosts.DevHostsProvisionVars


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
