# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the pam_u2f wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.pam_u2f
from reemote import provision


def test_waves_all_includes_the_pam_u2f_namespace():
    assert "pam_u2f" in provision.__all__
    assert provision.pam_u2f.__name__ == "reemote.provision.pam_u2f"


def test_pam_u2f_wave_all_exports_vars_and_provision():
    assert provision.pam_u2f.__all__ == ["PamU2fProvisionVars", "provision"]
    assert callable(provision.pam_u2f.provision)
    assert provision.pam_u2f.PamU2fProvisionVars.model_fields["present"].default is True


def test_pam_u2f_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.pam_u2f.provision")
    assert module.provision is provision.pam_u2f.provision
    assert module.PamU2fProvisionVars is provision.pam_u2f.PamU2fProvisionVars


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


def test_pam_u2f_module_namespace_is_unchanged():
    assert reemote.pam_u2f.__name__ == "reemote.modules.pam_u2f"
    assert provision.pam_u2f is not reemote.pam_u2f
