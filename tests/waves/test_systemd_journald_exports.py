# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the ``systemd_journald`` wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.systemd_journald
from reemote import provision


def test_systemd_journald_wave_is_registered_in_waves_all():
    assert "systemd_journald" in provision.__all__


def test_systemd_journald_wave_all_exports_vars_and_provision():
    assert provision.systemd_journald.__all__ == [
        "SystemdJournaldProvisionVars",
        "provision",
    ]
    assert callable(provision.systemd_journald.provision)
    assert (
            provision.systemd_journald.SystemdJournaldProvisionVars.model_fields[
            "present"
        ].default
            is True
    )


def test_systemd_journald_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.systemd_journald.provision")
    assert module.provision is provision.systemd_journald.provision
    assert (
            module.SystemdJournaldProvisionVars
            is provision.systemd_journald.SystemdJournaldProvisionVars
    )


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


def test_systemd_journald_module_namespace_is_unchanged():
    assert reemote.systemd_journald.__name__ == "reemote.modules.systemd_journald"
    assert provision.systemd_journald is not reemote.systemd_journald
