# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Runnable Docker Compose v2 examples (connect to real inventory hosts).

This package marks the Docker Compose v2 example directory rather than being run
itself: each script it holds -- the version, projects, project-services,
compose, pull-or-build, rendered-config, service-exec and up-check examples --
carries its own module docstring and single ``uv run python`` instruction, and
every one connects to the real hosts named by its required ``--inventory``
file. The standalone ``provision_docker_compose_v2.py`` helper is the
prerequisite and teardown program for the supporting Docker and Compose
software; the example scripts assume it has already been run and only import
utility functions from it. The marker only documents the group so the directory
is importable and discoverable as a set of runnable examples.
"""
