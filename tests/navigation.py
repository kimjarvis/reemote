# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read the navigation tree from ``zensical.toml`` for article tests."""

from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "zensical.toml"


def load_nav() -> list:
    """Return the configured navigation tree from ``zensical.toml``."""
    return tomllib.loads(CONFIG_PATH.read_text(encoding="utf-8"))["project"]["nav"]


def nav_entries() -> list[tuple[str, str]]:
    """Return ``(label, target)`` for every leaf in the navigation tree."""
    entries: list[tuple[str, str]] = []

    def walk(items: list) -> None:
        for item in items:
            if isinstance(item, str):
                entries.append(("", item))
                continue
            for label, value in item.items():
                if isinstance(value, list):
                    walk(value)
                else:
                    entries.append((label, value))

    walk(load_nav())
    return entries


def nav_targets() -> set[str]:
    """Return every page path referenced by the navigation tree."""
    return {target for _, target in nav_entries()}
