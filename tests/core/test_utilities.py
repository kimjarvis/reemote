# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Unit tests for shared utility helpers."""

import pytest

from reemote.hosts import Host
from reemote.utilities import epel_repo_configured, is_ubuntu_or_redhat_or_alpine


def _repo(repoid: str, enabled: str | None = None) -> dict:
    options = {} if enabled is None else {"enabled": enabled}
    return {
        "repoid": repoid,
        "name": repoid,
        "options": options,
        "filename": "/etc/yum.repos.d/epel.repo",
    }


def test_epel_repo_configured_false_when_no_repositories():
    assert not epel_repo_configured([])


@pytest.mark.parametrize("enabled", [None, "1", "true", "yes"])
def test_epel_repo_configured_true_for_enabled_epel(enabled):
    assert epel_repo_configured([_repo("epel", enabled)])


def test_epel_repo_configured_is_case_insensitive_on_repoid():
    assert epel_repo_configured([_repo("EPEL", "1")])


@pytest.mark.parametrize("enabled", ["0", "false", "no", "FALSE"])
def test_epel_repo_configured_false_for_disabled_epel(enabled):
    assert not epel_repo_configured([_repo("epel", enabled)])


def test_epel_repo_configured_ignores_secondary_epel_sections():
    repos = [
        _repo("epel-debuginfo", "1"),
        _repo("epel-source", "1"),
        _repo("epel-testing", "1"),
    ]
    assert not epel_repo_configured(repos)


def test_epel_repo_configured_accepts_almalinux_style_repo_without_epel_release():
    repos = [
        {
            "repoid": "epel",
            "name": "EPEL",
            "options": {
                "baseurl": "https://epel.repo.almalinux.org/10/Everything/x86_64/",
                "enabled": "1",
            },
            "filename": "/etc/yum.repos.d/epel.repo",
        },
        _repo("epel-debuginfo", "0"),
        _repo("epel-source", "0"),
    ]
    assert epel_repo_configured(repos)


@pytest.mark.parametrize("family", ["Ubuntu", "RedHat", "Alpine"])
def test_is_ubuntu_or_redhat_or_alpine_accepts_the_three_families(family):
    assert is_ubuntu_or_redhat_or_alpine(Host(name="web1", family=family))


def test_is_ubuntu_or_redhat_or_alpine_rejects_unknown_family():
    assert not is_ubuntu_or_redhat_or_alpine(Host(name="web1", family="Debian"))
