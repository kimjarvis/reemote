# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the docker_compose_v2 wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.docker_compose_v2
from reemote import provision


def test_waves_all_lists_the_docker_compose_v2_namespace():
    assert "docker_compose_v2" in provision.__all__


def test_docker_compose_v2_wave_all_exports_vars_and_provision():
    assert provision.docker_compose_v2.__all__ == [
        "DockerComposeV2ProvisionVars",
        "provision",
    ]
    assert callable(provision.docker_compose_v2.provision)
    assert (
            provision.docker_compose_v2.DockerComposeV2ProvisionVars.model_fields[
            "present"
        ].default
            is True
    )


def test_docker_compose_v2_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.docker_compose_v2.provision")
    assert module.provision is provision.docker_compose_v2.provision
    assert (
            module.DockerComposeV2ProvisionVars
            is provision.docker_compose_v2.DockerComposeV2ProvisionVars
    )


def test_waves_are_not_imported_into_reemote():
    tree = ast.parse(pathlib.Path(reemote.__file__).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] != "provision"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert not (
                    alias.name == "reemote.provision"
                    or alias.name.startswith("reemote.provision.")
                )


def test_docker_compose_v2_module_namespace_is_unchanged():
    assert reemote.docker_compose_v2.__name__ == "reemote.modules.docker_compose_v2"
    assert provision.docker_compose_v2 is not reemote.docker_compose_v2
