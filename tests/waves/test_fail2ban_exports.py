# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the fail2ban wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.fail2ban
from reemote import provision


def test_waves_all_lists_the_fail2ban_namespace():
    assert "fail2ban" in provision.__all__


def test_fail2ban_wave_all_exports_vars_and_provision():
    assert provision.fail2ban.__all__ == ["Fail2banProvisionVars", "provision"]
    assert callable(provision.fail2ban.provision)
    assert (
            provision.fail2ban.Fail2banProvisionVars.model_fields["present"].default is True
    )


def test_fail2ban_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.fail2ban.provision")
    assert module.provision is provision.fail2ban.provision
    assert module.Fail2banProvisionVars is provision.fail2ban.Fail2banProvisionVars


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


def test_fail2ban_module_namespace_is_unchanged():
    assert reemote.fail2ban.__name__ == "reemote.modules.fail2ban"
    assert provision.fail2ban is not reemote.fail2ban
