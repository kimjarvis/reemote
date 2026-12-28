# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the ``zfs`` wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.zfs
from reemote import provision


def test_waves_all_lists_the_zfs_namespace():
    assert "zfs" in provision.__all__


def test_zfs_wave_all_exports_vars_and_provision():
    assert provision.zfs.__all__ == ["ZfsProvisionVars", "provision"]
    assert callable(provision.zfs.provision)
    assert provision.zfs.ZfsProvisionVars.model_fields["present"].default is True


def test_zfs_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.zfs.provision")
    assert module.provision is provision.zfs.provision
    assert module.ZfsProvisionVars is provision.zfs.ZfsProvisionVars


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


def test_zfs_module_namespace_is_unchanged():
    assert reemote.zfs.__name__ == "reemote.modules.zfs"
    assert provision.zfs is not reemote.zfs
