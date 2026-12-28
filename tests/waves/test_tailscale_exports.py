# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the ``reemote.provision.tailscale`` namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.tailscale
from reemote import provision


def test_tailscale_is_listed_in_waves_all():
    assert "tailscale" in provision.__all__
    assert provision.__all__ == sorted(provision.__all__)


def test_tailscale_wave_all_exports_vars_and_provision():
    assert provision.tailscale.__all__ == ["TailscaleProvisionVars", "provision"]
    assert callable(provision.tailscale.provision)
    assert (
            provision.tailscale.TailscaleProvisionVars.model_fields["present"].default
            is True
    )


def test_tailscale_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.tailscale.provision")
    assert module.provision is provision.tailscale.provision
    assert module.TailscaleProvisionVars is provision.tailscale.TailscaleProvisionVars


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


def test_tailscale_module_namespace_is_unchanged():
    assert reemote.tailscale.__name__ == "reemote.modules.tailscale"
    assert provision.tailscale is not reemote.tailscale
