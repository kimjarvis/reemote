# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the ``postgresql`` wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.waves.postgresql
from reemote import waves


def test_postgresql_is_listed_in_waves_all():
    assert "postgresql" in waves.__all__


def test_postgresql_wave_all_exports_vars_and_provision():
    assert waves.postgresql.__all__ == ["PostgresqlProvisionVars", "provision"]
    assert callable(waves.postgresql.provision)
    assert (
        waves.postgresql.PostgresqlProvisionVars.model_fields["present"].default
        is True
    )


def test_postgresql_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.waves.postgresql.provision")
    assert module.provision is waves.postgresql.provision
    assert module.PostgresqlProvisionVars is waves.postgresql.PostgresqlProvisionVars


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


def test_postgresql_module_namespace_is_unchanged():
    assert reemote.postgresql.__name__ == "reemote.modules.postgresql"
    assert waves.postgresql is not reemote.postgresql
