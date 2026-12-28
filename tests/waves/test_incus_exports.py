# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the ``incus`` wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.incus
from reemote import provision


def test_waves_all_includes_incus():
    assert "incus" in provision.__all__


def test_incus_wave_all_exports_vars_and_provision():
    assert provision.incus.__all__ == ["IncusProvisionVars", "provision"]
    assert callable(provision.incus.provision)
    fields = provision.incus.IncusProvisionVars.model_fields
    assert fields["present"].default is True
    assert fields["reboot_if_needed"].default is False


def test_incus_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.incus.provision")
    assert module.provision is provision.incus.provision
    assert module.IncusProvisionVars is provision.incus.IncusProvisionVars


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


def test_incus_module_namespace_is_unchanged():
    assert reemote.incus.__name__ == "reemote.modules.incus"
    assert provision.incus is not reemote.incus
