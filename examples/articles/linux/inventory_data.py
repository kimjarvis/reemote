# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Inventory helpers demonstrating host data, tag defaults and web-server data.

This is a pure data module, not a deploy:
``host``/``host_with_packages``/``host_with_tag_default`` build Ubuntu
inventory entries and show how an immutable host-level package tuple overrides
a ``TAG_PACKAGES`` default, producing the
``SERVERS``/``WORKSTATIONS``/``WEBSERVERS`` groups the article quotes. It
defines no ``main`` and runs no command.
"""

SSH = {
    "username": "your-user",
    "key_path": "~/.ssh/id_ed25519",
}


def host(name, tag, **extra):
    """Build one Ubuntu inventory entry with optional host-level packages."""
    return {
        "host": name,
        "family": "Ubuntu",
        "connection": dict(SSH, address=name),
        "tags": [tag],
        **extra,
    }


def host_with_packages(name, tag, packages):
    """Attach an immutable per-host package tuple to an inventory entry."""
    return host(name, tag, packages=tuple(packages))


TAG_PACKAGES = {
    "servers": ("tmux", "vim"),
    "workstations": ("git", "tmux", "vim"),
}


def host_with_tag_default(name, tag, packages=None, **extra):
    """Let a host-level package tuple override the tag's default tuple."""
    data = dict(extra)
    data["packages"] = tuple(packages) if packages is not None else TAG_PACKAGES[tag]
    return host(name, tag, **data)


SERVERS = [
    host_with_packages("podpile.home", "servers", ("tmux", "vim")),
    host_with_packages("microos.home", "servers", ("tmux",)),
    host_with_packages("code.example.com", "servers", ("tmux", "vim")),
]

WORKSTATIONS = [
    host_with_packages("nov.home", "workstations", ("git", "tmux", "vim")),
    host_with_packages("tux.home", "workstations", ("git",)),
]

INVENTORY = SERVERS + WORKSTATIONS

TAG_SERVERS = [
    host_with_tag_default("podpile.home", "servers"),
    host_with_tag_default("microos.home", "servers", packages=("tmux",)),
    host_with_tag_default("code.example.com", "servers"),
]

TAG_WORKSTATIONS = [
    host_with_tag_default("nov.home", "workstations"),
    host_with_tag_default("tux.home", "workstations", packages=("git",)),
]

TAG_INVENTORY = TAG_SERVERS + TAG_WORKSTATIONS

WEBSERVERS = [
    host(
        "playground.home",
        "webservers",
        packages=("tmux",),
        welcome_message="Hello world!",
    ),
]
