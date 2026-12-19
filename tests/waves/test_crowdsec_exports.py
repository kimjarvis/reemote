# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the crowdsec wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.waves.crowdsec
from reemote import waves


def test_waves_all_lists_the_crowdsec_namespace():
    assert "crowdsec" in waves.__all__


def test_crowdsec_wave_all_exports_vars_and_provision():
    assert waves.crowdsec.__all__ == ["CrowdSecProvisionVars", "provision"]
    assert callable(waves.crowdsec.provision)
    assert (
        waves.crowdsec.CrowdSecProvisionVars.model_fields["present"].default is True
    )


def test_crowdsec_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.waves.crowdsec.provision")
    assert module.provision is waves.crowdsec.provision
    assert module.CrowdSecProvisionVars is waves.crowdsec.CrowdSecProvisionVars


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


def test_crowdsec_module_namespace_is_unchanged():
    assert reemote.crowdsec.__name__ == "reemote.modules.crowdsec"
    assert waves.crowdsec is not reemote.crowdsec
