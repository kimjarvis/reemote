# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Runnable Docker Compose v2 examples (connect to real inventory hosts).

This package marks the Docker Compose v2 example directory rather than being run
itself: each script it holds -- the version, projects, project-services,
compose, pull-or-build, rendered-config, service-exec and up-check examples,
plus their provision and deprovision companions -- carries its own module
docstring and single ``uv run python`` instruction, and every one connects to the
real hosts in the project inventory. The marker only documents the group so the
directory is importable and discoverable as a set of runnable examples.
"""
