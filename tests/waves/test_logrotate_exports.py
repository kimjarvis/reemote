# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the logrotate wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.logrotate
from reemote import provision


def test_waves_all_lists_the_logrotate_namespace():
    assert "logrotate" in provision.__all__


def test_logrotate_wave_all_exports_vars_and_provision():
    assert provision.logrotate.__all__ == ["LogrotateProvisionVars", "provision"]
    assert callable(provision.logrotate.provision)
    assert (
            provision.logrotate.LogrotateProvisionVars.model_fields["present"].default
            is True
    )


def test_logrotate_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.logrotate.provision")
    assert module.provision is provision.logrotate.provision
    assert module.LogrotateProvisionVars is provision.logrotate.LogrotateProvisionVars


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


def test_logrotate_module_namespace_is_unchanged():
    assert reemote.logrotate.__name__ == "reemote.modules.logrotate"
    assert provision.logrotate is not reemote.logrotate
