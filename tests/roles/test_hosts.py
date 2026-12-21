# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``hosts`` role (design doc §17.5).

The role is library code now, so it is imported (``from reemote.roles import
...``) and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, hosts(v), host_factory=...)``. The load-bearing
assertion is the same as every migrated role's: run the role, then run it
*again* against the same persistent hosts, and the second pass must report no
change anywhere -- here that covers both ``files.install`` content guards and
both ``files.file`` metadata companions.

Three simulation bridges are set explicitly, in ``make_hosts``:

* ``default_ipv4_addr`` seeds the ``DefaultIpv4Address`` fact seam (the
  ``ansible_default_ipv4`` counterpart), one distinct address per target host;
  the empty-dict case models a host with no default route.
* ``login_path_visible`` answers the traversal-visibility question the
  file-read facts ask before an elevated re-probe, so the in-memory host
  never receives a probe shell it cannot model.
* ``os_hostname`` and ``os_fqdn`` seed the ``server.Hostname`` (``uname
  -n``) and ``server.Fqdn`` (``hostname -f``) seams with the host's own
  label, the derivation's identity case (D10); the dedicated short-label
  tests below reseed one or both with an FQDN to drive each real path.

The role targets every family the inventory schema allows -- ``Ubuntu``,
``RedHat`` and ``Alpine`` all run the same family-agnostic stream. The primary
inventory is the single Ubuntu target the tree snapshots pin; a RedHat and an
Alpine section each drive their own one-host inventory to prove the widening,
and a directly built off-schema host proves the guard. The escalation tool is
the one per-family difference (deviation D9): the sudo-only Ubuntu/RedHat
rendering the snapshots pin versus the ``doas -n`` the Alpine host has to be
asked with, pinned below on the rendered command lines.

No fixtures are needed: the role reads no package state and fetches nothing
controller-side -- both bodies are rendered control-side from the vars and
the barrier result.
"""

from typing import Any

import pytest
from pydantic import ValidationError

from reemote import run_waves
from reemote.roles import HostsEntry, HostsVars, hosts
from reemote.roles.hosts import (
    BECOME_METHODS,
    DEFAULT_BECOME_METHODS,
    HOSTNAME_PATH,
    HOSTS_PATH,
    TARGET_FAMILIES,
    HostsPlan,
    canonical_hostnames,
    privilege_kwargs,
    render_hosts,
    resolve_hosts,
    short_hostname,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from tests.simulated_host import SimulatedHost

TARGET = "web1.example.com"
ADDRESS = "192.168.1.100"
DEFAULT_SEAM = {
    "address": ADDRESS,
    "mask_bits": 24,
    "interface": "eth0",
    "gateway": "192.168.1.1",
}
# The RedHat and Alpine targets each ride their own default-route address, so
# every rendered body is host-specific and a leak between hosts is visible.
CENTOS_ADDRESS = "10.0.2.80"
CENTOS_SEAM = {
    "address": CENTOS_ADDRESS,
    "mask_bits": 24,
    "interface": "eth0",
    "gateway": "10.0.2.1",
}
ALPINE_ADDRESS = "172.16.5.10"
ALPINE_SEAM = {
    "address": ALPINE_ADDRESS,
    "mask_bits": 24,
    "interface": "eth0",
    "gateway": "172.16.5.1",
}
SEAMS = {TARGET: DEFAULT_SEAM, "centos": CENTOS_SEAM, "alpine": ALPINE_SEAM}

REQUEST_NAMES = (
    "Set up /etc/hostname.",
    "Ensure /etc/hostname ownership and mode.",
    "Set up /etc/hosts.",
    "Ensure /etc/hosts ownership and mode.",
)

# The role's default /etc/hosts body for this host: header, loopback line,
# the default-route line (address from the barrier, FQDN plus short name),
# two blank lines, the fixed IPv6 block, one trailing newline. Byte-equal to
# an Ansible-defaults render of the upstream templates/hosts.j2 except for
# the header text (deviation D3 in the role module).
EXPECTED_HOSTS = """# Reemote managed
127.0.0.1 localhost.localdomain localhost
192.168.1.100 web1.example.com web1


# The following lines are desirable for IPv6 capable hosts
::1     ip6-localhost ip6-loopback
fe00::0 ip6-localnet
ff00::0 ip6-mcastprefix
ff02::1 ip6-allnodes
ff02::2 ip6-allrouters
"""
EXPECTED_HOSTNAME = "web1\n"


def make_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A one-host Ubuntu inventory, the target of the pinned trees.

    The role now targets every family the inventory schema allows, so the
    other families live in their own one-host sections below (a shared
    multi-host inventory would only repeat the identical stream three times in
    every tree). Keeping the primary inventory to the single Ubuntu target
    holds the ``report.tree()`` snapshots to one host.

    The role variables ride on the entry's ``roles`` mapping under ``"hosts"``,
    written with the model's bare field names, which is what
    ``resolve_vars(HostsVars, "hosts", inventory)`` binds. The target's name is
    dotted so every render proves the short-name split. With no overrides the
    role defaults apply.
    """
    entry: dict[str, Any] = {
        "host": TARGET,
        "family": "Ubuntu",
        "connection": {
            "address": "192.0.2.10",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "roles": {"hosts": dict(overrides)},
    }
    return [entry]


def make_family_inventory(
    family: str, name: str, **overrides: Any
) -> list[dict[str, Any]]:
    """A one-host inventory for a non-Ubuntu target family.

    The RedHat (``centos``) and Alpine (``alpine``) sections drive the same
    stream on a host of that family; ``SEAMS`` already names each, so
    ``make_hosts`` seeds the right default-route address.
    """
    entry: dict[str, Any] = {
        "host": name,
        "family": family,
        "connection": {
            "address": "192.0.2.40",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "roles": {"hosts": dict(overrides)},
    }
    return [entry]


def _regular_file(host: SimulatedHost, path: str, text: str, mode: int = 644) -> None:
    """Seed an existing regular file: content, existence and stat metadata."""
    data = text.encode("utf-8")
    host.remote_files[path] = data
    host.existing_files.add(path)
    host.file_stats[path] = {
        "user": "root",
        "group": "root",
        "mode": mode,
        "size": len(data),
    }


def expected_pair(
    name: str,
    address: str,
    running: str | None = None,
    fqdn: str | None = None,
) -> tuple[str, str]:
    """The default ``/etc/hostname`` and ``/etc/hosts`` bodies for one host.

    The role renders ``default_ipv4_hostnames`` as the ``canonical_hostnames``
    pair (D10) when unset -- ``(name, short)`` for a dotted label, the pair of
    whichever read is dotted for a short one -- so a one-word name with no FQDN
    to its back repeats on its default-route line. ``/etc/hostname`` always
    holds the *label's* short name. Used to seed a converged host of any
    family and to assert what each family wrote.
    """
    short = short_hostname(name)
    entries = (
        HostsVars().ipv4_loopback,
        HostsEntry(
            address=address, hostnames=canonical_hostnames(name, running, fqdn)
        ),
    )
    return f"{short}\n", render_hosts(entries)


def make_hosts(
    inventory: list[dict[str, Any]],
    *,
    converged: bool = False,
    mode: int = 644,
    no_route: bool = False,
) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts.

    Every target-family host gets the role-relevant seeding: its own
    default-address seam (from ``SEAMS``, by host name), the traversal gate,
    and both name seams (D10) -- ``os_hostname`` and ``os_fqdn`` -- seeded
    with the host's own label: the identity case, so a one-word label's
    derived pair is its own name twice exactly as upstream renders it.
    ``converged`` pre-places both rendered files with that host's own
    content (what a rerun sees), ``mode`` drifts their file mode, and
    ``no_route`` empties every default-address seam.
    """
    hosts_map: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if entry.get("family") in ("Ubuntu", "RedHat", "Alpine"):
            seam = {} if no_route else dict(SEAMS[host.name])
            host.default_ipv4_addr = seam
            host.os_hostname = host.name
            host.os_fqdn = host.name
            # The file-read facts' traversal gate, answered offline seam-first
            # so the simulated shell never sees a hidden-parent probe.
            host.login_path_visible = lambda path: True
            if converged:
                hn, hs = expected_pair(
                    host.name,
                    SEAMS[host.name]["address"],
                    host.os_hostname,
                    host.os_fqdn,
                )
                _regular_file(host, HOSTNAME_PATH, hn, mode)
                _regular_file(host, HOSTS_PATH, hs, mode)
        hosts_map[host.name] = host
    return hosts_map


async def run_role(
    inventory: list[dict[str, Any]],
    hosts_map: dict[str, SimulatedHost],
    *,
    dry: bool = False,
) -> Any:
    """Resolve the role's variables and run one wave pass against persistent hosts.

    The same ``Host`` objects come back for every entry, so state survives from
    one pass to the next -- which is the whole point of the second run.
    """
    v = resolve_vars(HostsVars, "hosts", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts_map[entry["host"]]

    report, _hosts = await run_waves(
        inventory, hosts(v), host_factory=factory, dry=dry
    )
    return report


def changed_entries(report: Any) -> list[Any]:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


def entry_named(report: Any, name: str, host: str = TARGET) -> Any:
    """The one log entry with *name* on *host*."""
    return next(
        entry
        for entry in report.merged().log
        if entry.name == name and entry.host == host
    )


def host_records(report: Any, host: str) -> list[Any]:
    """Every record (request step or barrier) attributed to *host*."""
    return [record for record in report.records if record.host == host]


# --- the first pass writes both files -----------------------------------------


async def test_first_pass_writes_both_files():
    inventory = make_inventory()
    hosts_map = make_hosts(inventory)
    report = await run_role(inventory, hosts_map)
    host = hosts_map[TARGET]

    # Both installs ran and changed; the companions no-op because the install
    # commands already carried owner/group/mode.
    assert entry_named(report, REQUEST_NAMES[0]).changed
    assert not entry_named(report, REQUEST_NAMES[1]).changed
    assert entry_named(report, REQUEST_NAMES[2]).changed
    assert not entry_named(report, REQUEST_NAMES[3]).changed

    assert host.remote_files[HOSTNAME_PATH] == EXPECTED_HOSTNAME.encode("utf-8")
    assert host.remote_files[HOSTS_PATH] == EXPECTED_HOSTS.encode("utf-8")
    stats = host.file_stats[HOSTS_PATH]
    assert stats["user"] == "root"
    assert stats["group"] == "root"
    assert stats["mode"] == 644


async def test_barrier_then_one_request_wave():
    """The whole task list is one pass: one fact barrier, then four requests.

    The old two-deploy split (gather, then factory) is the
    ``DefaultIpv4Address`` barrier instead: the driver runs it mid-stream and
    resumes the body with the address.
    """
    inventory = make_inventory()
    hosts_map = make_hosts(inventory)
    report = await run_role(inventory, hosts_map)

    barriers = [
        record.barrier for record in host_records(report, TARGET) if record.barrier
    ]
    assert len(barriers) == 1
    assert type(barriers[0]).__name__ == "FactRequest"

    ordered = [entry.name for entry in report.merged().log if entry.host == TARGET]
    assert ordered == list(REQUEST_NAMES)


async def test_redhat_host_runs_the_same_stream():
    """The family widening: a RedHat host is a target and converges.

    The upstream tasks are plain Linux file management, so the RedHat host
    runs the identical barrier-plus-four-requests stream, writes its own
    default-route address, and no-ops on a rerun -- exactly like Ubuntu.
    """
    inventory = make_family_inventory("RedHat", "centos")
    hosts_map = make_hosts(inventory)
    report = await run_role(inventory, hosts_map)
    host = hosts_map["centos"]

    ordered = [entry.name for entry in report.merged().log if entry.host == "centos"]
    assert ordered == list(REQUEST_NAMES)
    hn, hs = expected_pair("centos", CENTOS_ADDRESS)
    assert host.remote_files[HOSTNAME_PATH] == hn.encode("utf-8")
    assert host.remote_files[HOSTS_PATH] == hs.encode("utf-8")
    assert host.file_stats[HOSTS_PATH]["mode"] == 644

    second = await run_role(inventory, hosts_map)
    assert changed_entries(second) == []


async def test_alpine_host_runs_the_same_stream():
    """Alpine is a target too: the same family-agnostic file stream.

    Nothing in the role is systemd- or package-manager-bound, so the Alpine
    host (openrc, apk) runs the identical two-wave stream and converges.
    """
    inventory = make_family_inventory("Alpine", "alpine")
    hosts_map = make_hosts(inventory)
    report = await run_role(inventory, hosts_map)
    host = hosts_map["alpine"]

    ordered = [entry.name for entry in report.merged().log if entry.host == "alpine"]
    assert ordered == list(REQUEST_NAMES)
    hn, hs = expected_pair("alpine", ALPINE_ADDRESS)
    assert host.remote_files[HOSTNAME_PATH] == hn.encode("utf-8")
    assert host.remote_files[HOSTS_PATH] == hs.encode("utf-8")

    second = await run_role(inventory, hosts_map)
    assert changed_entries(second) == []


async def test_short_label_derives_both_spellings_from_the_running_name():
    """D10 in full: a one-word label takes the pair from ``uname -n``.

    The row-1020 failure: ``inventory.json`` labels its entries short, so the
    upstream default rendered one spelling twice and the host's own FQDN never
    entered the file -- ``hostname -f`` stopped resolving afterwards. Here the
    ``Hostname`` barrier reads ``centos.example.com`` and the default-route
    line carries both spellings, while ``/etc/hostname`` keeps the label's
    short name. A kernel name already dotted answers alone: the ``Fqdn`` read
    is skipped and the tree carries no such barrier. A rerun converges.
    """
    inventory = make_family_inventory("RedHat", "centos")
    hosts_map = make_hosts(inventory)
    hosts_map["centos"].os_hostname = "centos.example.com"
    report = await run_role(inventory, hosts_map)
    host = hosts_map["centos"]

    tree = report.tree(show_commands=True)
    assert "barrier: Hostname \u2192" in tree
    assert "barrier: Fqdn \u2192" not in tree
    body = host.remote_files[HOSTS_PATH].decode("utf-8")
    assert f"{CENTOS_ADDRESS} centos.example.com centos\n" in body
    assert host.remote_files[HOSTNAME_PATH] == b"centos\n"

    second = await run_role(inventory, hosts_map)
    assert changed_entries(second) == []


async def test_short_kernel_name_falls_back_to_the_fqdn_read():
    """The dual read's second leg: short ``uname -n`` defers to ``hostname -f``.

    The re-initialized demo hosts carry the short kernel name (``centos``)
    with the FQDN living only in the resolver's answer, so the ``Hostname``
    result is undotted and the body crosses a second barrier for
    ``hostname -f``. Whichever read is dotted supplies the pair; ``/etc/hostname``
    keeps the label's short name and a rerun converges through the same reads.
    """
    inventory = make_family_inventory("RedHat", "centos")
    hosts_map = make_hosts(inventory)
    hosts_map["centos"].os_fqdn = "centos.example.com"
    report = await run_role(inventory, hosts_map)
    host = hosts_map["centos"]

    tree = report.tree(show_commands=True)
    assert "barrier: Hostname \u2192" in tree
    assert "barrier: Fqdn \u2192" in tree
    body = host.remote_files[HOSTS_PATH].decode("utf-8")
    assert f"{CENTOS_ADDRESS} centos.example.com centos\n" in body
    assert host.remote_files[HOSTNAME_PATH] == b"centos\n"

    second = await run_role(inventory, hosts_map)
    assert changed_entries(second) == []


async def test_running_name_fact_is_skipped_when_the_names_are_explicit():
    """The D10 read is gated to the derivation path alone.

    A short label with an explicit ``default_ipv4_hostnames`` (and a set
    address) has nothing to derive, so the body emits no barrier at all --
    the fact must not tax a host that pinned its pair.
    """
    inventory = make_family_inventory(
        "RedHat",
        "centos",
        default_ipv4_hostnames=("db.example.com",),
        default_ipv4_address="10.9.8.7",
    )
    hosts_map = make_hosts(inventory)
    report = await run_role(inventory, hosts_map)

    assert not [r for r in host_records(report, "centos") if r.barrier]
    body = hosts_map["centos"].remote_files[HOSTS_PATH].decode("utf-8")
    assert "10.9.8.7 db.example.com\n" in body
    assert "Hostname" not in report.tree(show_commands=True)
    assert "Fqdn" not in report.tree(show_commands=True)


def test_off_family_host_emits_nothing():
    """The family guard is the body's opening ``if``, not a ``when`` on each op.

    The inventory schema admits only the three target families, so the guard
    is defensive: it fires for a ``Host`` built outside the schema, and the
    body returns before its first ``yield`` -- no request, no barrier.
    """
    inventory = make_inventory()
    v = resolve_vars(HostsVars, "hosts", inventory)
    host = SimulatedHost(name="bsdbox", family="FreeBSD")

    with pytest.raises(StopIteration):
        next(hosts(v)(host))

    assert host.remote_files == {}
    assert host.existing_files == set()


# --- the escalation tool (deviation D9) ---------------------------------------


async def test_escalation_tool_defaults_per_family():
    """The template tasks ask for the family's tool, not one hard-coded sudo.

    A stock Alpine image ships no sudo at all, only a passwordless ``doas``,
    which is why the default is per family: the sudo-only spelling that the
    Ubuntu and RedHat hosts take would die on Alpine with ``sh: sudo: not
    found`` (exit 127) before the install ran.
    """
    trees = {}
    for family, name in (
        ("Ubuntu", TARGET),
        ("RedHat", "centos"),
        ("Alpine", "alpine"),
    ):
        inventory = make_family_inventory(family, name)
        hosts_map = make_hosts(inventory)
        report = await run_role(inventory, hosts_map)
        trees[family] = report.tree(show_commands=True)

    for family, tool in (("Ubuntu", "sudo"), ("RedHat", "sudo"), ("Alpine", "doas -n")):
        tree = trees[family]
        # Both installs: the elevated half of the spool-and-install pair, with
        # the chown/chmod that lands the role's owner/group/mode.
        assert f"$ {tool} sh -c 'mkdir -p /etc && cp" in tree
        assert "/etc/hostname && chown root:root" in tree
        assert "/etc/hosts && chown root:root" in tree

    # The Alpine host is never asked for a tool it does not have...
    assert "$ sudo " not in trees["Alpine"]
    # ...and no family elevates the transfer: the spool upload rides the scp
    # channel as the login user regardless of the request's flags.
    for tree in trees.values():
        assert tree.count("$ scp <files install> ->") == 2


async def test_metadata_companion_elevates_with_the_same_tool():
    """The D8 companion (``files.file``) rides the family's tool too.

    A mode-drifted but content-converged host prints only the two ``chmod``s,
    so this pins the escalation on the other half of the request list.
    """
    inventory = make_family_inventory("Alpine", "alpine")
    hosts_map = make_hosts(inventory, converged=True, mode=600)
    report = await run_role(inventory, hosts_map)
    tree = report.tree(show_commands=True)

    assert "$ doas -n chmod 644 /etc/hostname" in tree
    assert "$ doas -n chmod 644 /etc/hosts" in tree
    assert "$ sudo" not in tree


async def test_become_method_override_reaches_every_request():
    """An inventory ``become_method`` beats the family default on all four."""
    inventory = make_family_inventory("Alpine", "alpine", become_method="sudo")
    hosts_map = make_hosts(inventory)
    report = await run_role(inventory, hosts_map)
    tree = report.tree(show_commands=True)

    assert "$ sudo sh -c 'mkdir -p /etc && cp" in tree
    assert "$ doas" not in tree
    # Only the tool was overridden; the rendered bodies are the defaults.
    assert hosts_map["alpine"].remote_files[HOSTS_PATH] == expected_pair(
        "alpine", ALPINE_ADDRESS
    )[1].encode("utf-8")


async def test_become_method_none_asks_for_no_privilege():
    """``none`` is Ansible's ``become: false``: every command runs bare."""
    inventory = make_inventory(become_method="none")
    hosts_map = make_hosts(inventory)
    report = await run_role(inventory, hosts_map)
    tree = report.tree(show_commands=True)

    assert "$ sh -c 'mkdir -p /etc && cp" in tree
    assert "$ sudo" not in tree
    assert "$ doas" not in tree


def test_every_target_family_has_a_default_become_method():
    """D9's tables stay in step: one known tool per target family."""
    assert set(DEFAULT_BECOME_METHODS) == set(TARGET_FAMILIES)
    assert set(DEFAULT_BECOME_METHODS.values()) <= set(BECOME_METHODS)


def test_privilege_kwargs_names_exactly_one_meta_parameter():
    """``op`` combines the flags doas-then-sudo-then-su, so only one is ever set."""
    assert privilege_kwargs("doas") == {"doas": True}
    assert privilege_kwargs("sudo") == {"sudo": True}
    assert privilege_kwargs("su") == {"su": True}
    assert privilege_kwargs("none") == {}


# --- the second pass is a no-op ------------------------------------------------


async def test_second_pass_changes_nothing():
    inventory = make_inventory()
    hosts_map = make_hosts(inventory)
    first = await run_role(inventory, hosts_map)
    assert changed_entries(first), "the first pass must actually deploy something"

    second = await run_role(inventory, hosts_map)
    assert changed_entries(second) == []
    assert (
        entry_named(second, REQUEST_NAMES[0]).reason
        == f"content already up to date ({HOSTNAME_PATH})"
    )
    assert (
        entry_named(second, REQUEST_NAMES[2]).reason
        == f"content already up to date ({HOSTS_PATH})"
    )


async def test_converged_host_is_a_full_noop():
    """Both files already rendered: every request no-ops from the first pass."""
    inventory = make_inventory()
    hosts_map = make_hosts(inventory, converged=True)
    report = await run_role(inventory, hosts_map)

    assert changed_entries(report) == []
    assert [e.name for e in report.merged().log if e.host == TARGET] == list(
        REQUEST_NAMES
    )


async def test_dry_preview_parks_at_the_barrier():
    """``dry`` is a whole-run preview that stops at the first barrier (§6.3).

    The role's first item is the address fact, so the preview parks there: no
    barrier runs and no request is applied.
    """
    inventory = make_inventory()
    hosts_map = make_hosts(inventory)
    host = hosts_map[TARGET]

    report = await run_role(inventory, hosts_map, dry=True)

    assert report.merged().log == []
    assert host.remote_files == {}
    assert host.existing_files == set()
    assert "barrier: DefaultIpv4Address \u2192 unknown until run" in report.tree(show_commands=True)


# --- metadata drift (deviation D8) ----------------------------------------------


async def test_mode_drift_converges_via_the_companion():
    """Content equal but mode drifted: the installs no-op (content-only
    idempotence), the companions chmod -- Ansible's ``template`` re-applied
    owner/mode every run, split across the pair."""
    inventory = make_inventory()
    hosts_map = make_hosts(inventory, converged=True, mode=600)
    report = await run_role(inventory, hosts_map)

    assert not entry_named(report, REQUEST_NAMES[0]).changed
    assert entry_named(report, REQUEST_NAMES[1]).changed
    assert not entry_named(report, REQUEST_NAMES[2]).changed
    assert entry_named(report, REQUEST_NAMES[3]).changed
    assert hosts_map[TARGET].file_stats[HOSTS_PATH]["mode"] == 644

    second = await run_role(inventory, hosts_map)
    assert changed_entries(second) == []


# --- variables on the default path -----------------------------------------------


async def test_additional_hosts_are_appended():
    inventory = make_inventory(
        additional_hosts=[
            {"address": "10.0.0.5", "hostnames": ["db.example.com", "db"]},
        ],
    )
    hosts_map = make_hosts(inventory)
    await run_role(inventory, hosts_map)

    body = hosts_map[TARGET].remote_files[HOSTS_PATH].decode("utf-8")
    assert body == EXPECTED_HOSTS.replace(
        "\n\n\n# The following",
        "\n10.0.0.5 db.example.com db\n\n\n# The following",
    )

    second = await run_role(inventory, hosts_map)
    assert changed_entries(second) == []


async def test_default_ipv4_address_override_skips_the_barrier():
    """The per-host variable replaces the ``ansible_default_ipv4`` lookup."""
    inventory = make_inventory(default_ipv4_address="10.9.8.7")
    hosts_map = make_hosts(inventory, no_route=True)
    report = await run_role(inventory, hosts_map)

    assert not [r for r in host_records(report, TARGET) if r.barrier]
    body = hosts_map[TARGET].remote_files[HOSTS_PATH].decode("utf-8")
    assert f"10.9.8.7 {TARGET} web1" in body


async def test_hostname_content_override_is_verbatim():
    inventory = make_inventory(hostname_content="custom-host\n")
    hosts_map = make_hosts(inventory)
    await run_role(inventory, hosts_map)

    assert hosts_map[TARGET].remote_files[HOSTNAME_PATH] == b"custom-host\n"
    # The hosts file still renders from the fact: only hostname_content is set.
    assert hosts_map[TARGET].remote_files[HOSTS_PATH] == EXPECTED_HOSTS.encode("utf-8")


async def test_hosts_content_override_skips_the_barrier():
    """D4/D5: a verbatim body needs no address, so the host parks on nothing."""
    inventory = make_inventory(hosts_content="10.0.0.1 custom\n")
    hosts_map = make_hosts(inventory)
    report = await run_role(inventory, hosts_map)

    assert not [r for r in host_records(report, TARGET) if r.barrier]
    assert hosts_map[TARGET].remote_files[HOSTS_PATH] == b"10.0.0.1 custom\n"
    # The override wave starts at wave 0 -- the tree has no barrier wave.
    assert "barrier" not in report.tree(show_commands=True)


# --- the fail-fast gate -----------------------------------------------------------


async def test_no_default_route_fails_fast():
    """Fact answers nothing and no override covers it: raise before writing."""
    inventory = make_inventory()  # one host: the body raises at its barrier
    hosts_map = make_hosts(inventory, no_route=True)

    with pytest.raises(ValueError, match="no default IPv4 address"):
        await run_role(inventory, hosts_map)

    host = hosts_map[TARGET]
    assert host.remote_files == {}
    assert host.existing_files == set()


# --- the pure half, unit-tested directly --------------------------------------------


def test_short_hostname():
    assert short_hostname("web1.example.com") == "web1"
    assert short_hostname("plain") == "plain"
    assert short_hostname("a.b.c") == "a"


def test_canonical_hostnames():
    """D10's pair: dotted labels keep upstream's default, short ones derive."""
    # A dotted label is already canonical: upstream's
    # (inventory_hostname, inventory_hostname_short) pair, reads ignored.
    assert canonical_hostnames("web1.example.com") == ("web1.example.com", "web1")
    assert canonical_hostnames("web1.example.com", "ignored.example.org") == (
        "web1.example.com",
        "web1",
    )
    assert canonical_hostnames(
        "web1.example.com", "ignored.example.org", "also.example.net"
    ) == ("web1.example.com", "web1")
    # A short label takes the pair from the first dotted read: the kernel
    # name (``uname -n``) first, then the resolver's answer (``hostname -f``)
    # when the kernel name carries no dot.
    assert canonical_hostnames("centos", "centos.example.com") == (
        "centos.example.com",
        "centos",
    )
    assert canonical_hostnames("centos", "centos", "centos.example.com") == (
        "centos.example.com",
        "centos",
    )
    assert canonical_hostnames("centos", "", "centos.example.com") == (
        "centos.example.com",
        "centos",
    )
    # Both reads dotted: the kernel name wins.
    assert canonical_hostnames(
        "centos", "centos.example.com", "other.example.net"
    ) == ("centos.example.com", "centos")
    # No derivation possible: the label repeats, exactly as upstream renders.
    assert canonical_hostnames("centos", "centos", "centos") == ("centos", "centos")
    assert canonical_hostnames("centos", "centos") == ("centos", "centos")
    assert canonical_hostnames("centos") == ("centos", "centos")
    assert canonical_hostnames("centos", "") == ("centos", "centos")


def test_render_hosts_shape():
    entries = (
        HostsEntry(address="127.0.0.1", hostnames=("localhost",)),
        HostsEntry(address=ADDRESS, hostnames=(TARGET, "web1")),
    )
    rendered = render_hosts(entries)

    assert rendered.startswith("# Reemote managed\n127.0.0.1 localhost\n")
    assert f"{ADDRESS} {TARGET} web1\n\n\n# The following" in rendered
    assert rendered.endswith("ff02::2 ip6-allrouters\n")
    assert rendered.count("\n\n\n") == 1


def test_resolve_hosts_defaults():
    plan = resolve_hosts(HostsVars(), TARGET, ADDRESS, "Ubuntu")

    assert plan == HostsPlan(
        hostname_content=EXPECTED_HOSTNAME,
        hosts_content=EXPECTED_HOSTS,
        file_group="root",
        become="sudo",
    )
    assert hash(plan)  # frozen and hashable, as a deploy body's local must be


def test_resolve_hosts_derives_names_from_the_running_name():
    """The pure half of D10: the pair comes from the reads, not the label.

    ``/etc/hostname`` still holds the *label's* short name -- the derivation
    reaches only the default-route line.
    """
    plan = resolve_hosts(
        HostsVars(), "web1", ADDRESS, "Ubuntu", running_name="web1.example.com"
    )

    assert f"{ADDRESS} web1.example.com web1\n" in plan.hosts_content
    assert plan.hostname_content == "web1\n"

    # The resolver's answer carries the pair when the kernel name is short,
    # and the dotted kernel name wins when both reads are dotted.
    plan = resolve_hosts(
        HostsVars(), "web1", ADDRESS, "Ubuntu", fqdn_name="web1.example.com"
    )
    assert f"{ADDRESS} web1.example.com web1\n" in plan.hosts_content
    plan = resolve_hosts(
        HostsVars(),
        "web1",
        ADDRESS,
        "Ubuntu",
        running_name="web1.example.com",
        fqdn_name="other.example.net",
    )
    assert f"{ADDRESS} web1.example.com web1\n" in plan.hosts_content


def test_resolve_hosts_overrides():
    vars_ = HostsVars(
        hosts_content="verbatim\n",
        hostname_content="name\n",
        file_group="wheel",
    )
    # The address is only needed when the default body is rendered.
    plan = resolve_hosts(vars_, TARGET, None, "Ubuntu")

    assert plan.hosts_content == "verbatim\n"
    assert plan.hostname_content == "name\n"
    assert plan.file_group == "wheel"


def test_resolve_hosts_default_hostnames_override():
    vars_ = HostsVars(default_ipv4_hostnames=("web.example.com",))
    plan = resolve_hosts(vars_, TARGET, ADDRESS, "Ubuntu")

    assert f"{ADDRESS} web.example.com\n" in plan.hosts_content
    # The short name drops out: the override replaces the whole tuple.
    assert f"{ADDRESS} web.example.com web1" not in plan.hosts_content


def test_resolve_hosts_without_address_raises():
    with pytest.raises(ValueError, match="needs a default IPv4 address"):
        resolve_hosts(HostsVars(), TARGET, None, "Ubuntu")


def test_resolve_hosts_become_follows_the_family():
    """Only the family changes the plan's tool; the bodies stay identical."""
    assert resolve_hosts(HostsVars(), TARGET, ADDRESS, "Alpine").become == "doas"
    assert resolve_hosts(HostsVars(), TARGET, ADDRESS, "RedHat").become == "sudo"
    # An explicit ``become_method`` beats the family default.
    vars_ = HostsVars(become_method="none")
    assert resolve_hosts(vars_, TARGET, ADDRESS, "Alpine").become == "none"


# --- the variables model -------------------------------------------------------------


def test_inventory_binds_the_prefixed_variables():
    # A RedHat target joins so the second host proves the unbound defaults.
    inventory = make_inventory(hostname_content="bound\n") + make_family_inventory(
        "RedHat", "centos"
    )
    v = resolve_vars(HostsVars, "hosts", inventory)

    assert v[TARGET].hostname_content == "bound\n"
    # The other target's host keeps the defaults: no hosts_ keys, nothing bound.
    assert v["centos"] == HostsVars()


def test_entry_rejects_bad_values():
    with pytest.raises(ValidationError, match="non-empty address"):
        HostsEntry(address="", hostnames=("a",))
    with pytest.raises(ValidationError, match="non-empty hostname"):
        HostsEntry(address="10.0.0.1", hostnames=())
    with pytest.raises(ValidationError, match="non-empty hostname"):
        HostsEntry(address="10.0.0.1", hostnames=("ok", ""))


def test_vars_reject_bad_values():
    with pytest.raises(ValidationError, match="non-empty or null"):
        HostsVars(default_ipv4_address="")
    with pytest.raises(ValidationError, match="non-empty names or null"):
        HostsVars(default_ipv4_hostnames=("web1", ""))
    with pytest.raises(ValidationError, match="non-empty group name"):
        HostsVars(file_group="")
    with pytest.raises(ValidationError, match="become_method"):
        HostsVars(become_method="pkexec")


def test_vars_are_frozen_and_reject_unknown_fields():
    v = HostsVars()
    with pytest.raises(ValidationError):
        v.file_group = "wheel"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        HostsVars(hosts_file_group="wheel")  # the Ansible name, not the field


def test_typoed_role_variable_is_reported_not_ignored():
    inventory = make_inventory(additional_host=[{"address": "10.0.0.2"}])
    hosts_map = make_hosts(inventory)

    with pytest.raises(RoleVarsError, match="additional_host"):
        resolve_vars(HostsVars, "hosts", inventory)
    assert hosts_map[TARGET].remote_files == {}


# --- the wave tree (§7.2) --------------------------------------------------------------

# Pinned from a real simulated run (``pytest tests/roles/test_hosts.py -k
# tree`` prints the diff against them). The spool directory hashes are derived
# from the destination path, so they are stable across runs.
FIRST_PASS_TREE = """(root)
  wave 0
    barrier: DefaultIpv4Address → {'address': '192.168.1.100', 'mask_bits': 24, 'interface': 'eth0', 'gateway': '192.168.1.1'}
  wave 1
    web1.example.com: Set up /etc/hostname.    [changed: content /etc/hostname is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-d9c5f609a163521e/content
        $ sudo sh -c 'mkdir -p /etc && cp /tmp/reemote-install-d9c5f609a163521e/content /etc/hostname && chown root:root /etc/hostname && chmod 644 /etc/hostname && rm -rf /tmp/reemote-install-d9c5f609a163521e'
    web1.example.com: Ensure /etc/hostname ownership and mode. [no change: file /etc/hostname already exists]
    web1.example.com: Set up /etc/hosts.       [changed: content /etc/hosts is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-77dbc373a1fc690f/content
        $ sudo sh -c 'mkdir -p /etc && cp /tmp/reemote-install-77dbc373a1fc690f/content /etc/hosts && chown root:root /etc/hosts && chmod 644 /etc/hosts && rm -rf /tmp/reemote-install-77dbc373a1fc690f'
    web1.example.com: Ensure /etc/hosts ownership and mode. [no change: file /etc/hosts already exists]"""

CONVERGED_TREE = """(root)
  wave 0
    barrier: DefaultIpv4Address → {'address': '192.168.1.100', 'mask_bits': 24, 'interface': 'eth0', 'gateway': '192.168.1.1'}
  wave 1
    web1.example.com: Set up /etc/hostname.    [no change: content already up to date (/etc/hostname)]
    web1.example.com: Ensure /etc/hostname ownership and mode. [no change: file /etc/hostname already exists]
    web1.example.com: Set up /etc/hosts.       [no change: content already up to date (/etc/hosts)]
    web1.example.com: Ensure /etc/hosts ownership and mode. [no change: file /etc/hosts already exists]"""

OVERRIDE_TREE = """(root)
  wave 0
    web1.example.com: Set up /etc/hostname.    [changed: content /etc/hostname is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-d9c5f609a163521e/content
        $ sudo sh -c 'mkdir -p /etc && cp /tmp/reemote-install-d9c5f609a163521e/content /etc/hostname && chown root:root /etc/hostname && chmod 644 /etc/hostname && rm -rf /tmp/reemote-install-d9c5f609a163521e'
    web1.example.com: Ensure /etc/hostname ownership and mode. [no change: file /etc/hostname already exists]
    web1.example.com: Set up /etc/hosts.       [changed: content /etc/hosts is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-77dbc373a1fc690f/content
        $ sudo sh -c 'mkdir -p /etc && cp /tmp/reemote-install-77dbc373a1fc690f/content /etc/hosts && chown root:root /etc/hosts && chmod 644 /etc/hosts && rm -rf /tmp/reemote-install-77dbc373a1fc690f'
    web1.example.com: Ensure /etc/hosts ownership and mode. [no change: file /etc/hosts already exists]"""


async def test_tree_snapshot():
    """The whole run as one tree: the barrier wave, then the four requests.

    The second tree is what a rerun prints -- same two waves, every line a
    no-change -- and it is the preview ``dry`` deliberately refuses to fake.
    With ``hosts_content`` set there is no barrier wave at all: the requests
    start the tree.
    """
    inventory = make_inventory()
    hosts_map = make_hosts(inventory)
    first = await run_role(inventory, hosts_map)

    assert first.tree(show_commands=True) == FIRST_PASS_TREE

    second = await run_role(inventory, hosts_map)
    assert second.tree(show_commands=True) == CONVERGED_TREE

    override_inv = make_inventory(hosts_content="10.0.0.1 custom\n")
    override_hosts = make_hosts(override_inv)
    override = await run_role(override_inv, override_hosts)
    assert override.tree(show_commands=True) == OVERRIDE_TREE
