# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the ``reemote.waves.tailscale`` namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.waves.tailscale
from reemote import waves


def test_tailscale_is_listed_in_waves_all():
    assert "tailscale" in waves.__all__
    assert waves.__all__ == sorted(waves.__all__)


def test_tailscale_wave_all_exports_vars_and_provision():
    assert waves.tailscale.__all__ == ["TailscaleProvisionVars", "provision"]
    assert callable(waves.tailscale.provision)
    assert (
        waves.tailscale.TailscaleProvisionVars.model_fields["present"].default
        is True
    )


def test_tailscale_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.waves.tailscale.provision")
    assert module.provision is waves.tailscale.provision
    assert module.TailscaleProvisionVars is waves.tailscale.TailscaleProvisionVars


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


def test_tailscale_module_namespace_is_unchanged():
    assert reemote.tailscale.__name__ == "reemote.modules.tailscale"
    assert waves.tailscale is not reemote.tailscale
