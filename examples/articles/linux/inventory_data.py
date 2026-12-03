# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Inventory helpers demonstrating host data, group defaults and web-server data."""

SSH = {
    "username": "your-user",
    "key_path": "~/.ssh/id_ed25519",
}


def host(name, group, **extra):
    """Build one Ubuntu inventory entry with optional host-level packages."""
    return {
        "host": name,
        "family": "Ubuntu",
        "connection": dict(SSH, address=name),
        "group": group,
        "tags": [group],
        **extra,
    }


def host_with_packages(name, group, packages):
    """Attach an immutable per-host package tuple to an inventory entry."""
    return host(name, group, packages=tuple(packages))


GROUP_PACKAGES = {
    "servers": ("tmux", "vim"),
    "workstations": ("git", "tmux", "vim"),
}


def host_with_group_default(name, group, packages=None, **extra):
    """Let a host-level package tuple override the group's default tuple."""
    data = dict(extra)
    data["packages"] = tuple(packages) if packages is not None else GROUP_PACKAGES[group]
    return host(name, group, **data)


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

GROUP_SERVERS = [
    host_with_group_default("podpile.home", "servers"),
    host_with_group_default("microos.home", "servers", packages=("tmux",)),
    host_with_group_default("code.example.com", "servers"),
]

GROUP_WORKSTATIONS = [
    host_with_group_default("nov.home", "workstations"),
    host_with_group_default("tux.home", "workstations", packages=("git",)),
]

GROUP_INVENTORY = GROUP_SERVERS + GROUP_WORKSTATIONS

WEBSERVERS = [
    host(
        "playground.home",
        "webservers",
        packages=("tmux",),
        welcome_message="Hello world!",
    ),
]
