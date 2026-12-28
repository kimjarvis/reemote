# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the ``mysql`` wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.mysql
from reemote import provision


def test_mysql_is_listed_in_waves_all():
    assert "mysql" in provision.__all__


def test_mysql_wave_all_exports_vars_and_provision():
    assert provision.mysql.__all__ == ["MysqlProvisionVars", "provision"]
    assert callable(provision.mysql.provision)
    assert provision.mysql.MysqlProvisionVars.model_fields["present"].default is True


def test_mysql_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.mysql.provision")
    assert module.provision is provision.mysql.provision
    assert module.MysqlProvisionVars is provision.mysql.MysqlProvisionVars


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


def test_mysql_module_namespace_is_unchanged():
    assert reemote.mysql.__name__ == "reemote.modules.mysql"
    assert provision.mysql is not reemote.mysql
