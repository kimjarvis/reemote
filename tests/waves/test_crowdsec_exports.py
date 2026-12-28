# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the crowdsec wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.crowdsec
from reemote import provision


def test_waves_all_lists_the_crowdsec_namespace():
    assert "crowdsec" in provision.__all__


def test_crowdsec_wave_all_exports_vars_and_provision():
    assert provision.crowdsec.__all__ == ["CrowdSecProvisionVars", "provision"]
    assert callable(provision.crowdsec.provision)
    assert (
            provision.crowdsec.CrowdSecProvisionVars.model_fields["present"].default is True
    )


def test_crowdsec_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.crowdsec.provision")
    assert module.provision is provision.crowdsec.provision
    assert module.CrowdSecProvisionVars is provision.crowdsec.CrowdSecProvisionVars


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


def test_crowdsec_module_namespace_is_unchanged():
    assert reemote.crowdsec.__name__ == "reemote.modules.crowdsec"
    assert provision.crowdsec is not reemote.crowdsec
