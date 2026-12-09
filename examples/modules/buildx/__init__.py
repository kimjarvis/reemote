# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Runnable Docker Buildx examples (connect to real inventory hosts).

This package marks the Docker Buildx example directory rather than being run
itself: each script it contains carries its own module docstring and single
``uv run python`` instruction, and every one connects to the real hosts in the
project inventory. The package marker only documents the group so the directory
is importable and discoverable as a set of runnable examples.
"""
