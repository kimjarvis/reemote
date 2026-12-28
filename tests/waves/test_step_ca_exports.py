# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the step_ca wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.step_ca
from reemote import provision


def test_waves_all_includes_step_ca():
    assert "step_ca" in provision.__all__


def test_step_ca_wave_all_exports_vars_and_provision():
    assert provision.step_ca.__all__ == ["StepCaProvisionVars", "provision"]
    assert callable(provision.step_ca.provision)
    assert provision.step_ca.StepCaProvisionVars.model_fields["present"].default is True


def test_step_ca_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.step_ca.provision")
    assert module.provision is provision.step_ca.provision
    assert module.StepCaProvisionVars is provision.step_ca.StepCaProvisionVars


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


def test_step_ca_module_namespace_is_unchanged():
    assert reemote.step_ca.__name__ == "reemote.modules.step_ca"
    assert provision.step_ca is not reemote.step_ca
