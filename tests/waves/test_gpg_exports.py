# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the gpg wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.gpg
from reemote import provision


def test_waves_all_lists_the_gpg_namespace():
    assert "gpg" in provision.__all__


def test_gpg_wave_all_exports_vars_and_provision():
    assert provision.gpg.__all__ == ["GpgProvisionVars", "provision"]
    assert callable(provision.gpg.provision)
    assert provision.gpg.GpgProvisionVars.model_fields["present"].default is True


def test_gpg_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.gpg.provision")
    assert module.provision is provision.gpg.provision
    assert module.GpgProvisionVars is provision.gpg.GpgProvisionVars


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


def test_gpg_module_namespace_is_unchanged():
    assert reemote.gpg.__name__ == "reemote.modules.gpg"
    assert provision.gpg is not reemote.gpg
