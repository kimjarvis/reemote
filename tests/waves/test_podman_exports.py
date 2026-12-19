# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the podman wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.waves.podman
from reemote import waves


def test_waves_all_lists_the_podman_namespace():
    assert "podman" in waves.__all__


def test_podman_wave_all_exports_vars_and_provision():
    assert waves.podman.__all__ == ["PodmanProvisionVars", "provision"]
    assert callable(waves.podman.provision)
    assert waves.podman.PodmanProvisionVars.model_fields["present"].default is True


def test_podman_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.waves.podman.provision")
    assert module.provision is waves.podman.provision
    assert module.PodmanProvisionVars is waves.podman.PodmanProvisionVars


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


def test_podman_module_namespace_is_unchanged():
    assert reemote.podman.__name__ == "reemote.modules.podman"
    assert waves.podman is not reemote.podman
