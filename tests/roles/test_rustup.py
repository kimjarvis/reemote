# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``rustup`` role (§17.5, §18.9).

The role is library code now, so it is imported (``from reemote.roles import
...``) and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, rustup(v), host_factory=...)``. Every seam the role
touches already exists -- ``apt_packages``/``packages`` (the apt/dnf name ->
versions stores), ``cargo_packages`` and ``rustup_toolchains`` (qualified triple
keys, per the shared-lookup-table modeling), and ``existing_files`` for the
``FileExists`` barrier -- so no subclass and no monkeypatch is needed: the four
request descriptors' mutators (``install_apt_packages``/``install_packages``/
``install_cargo_packages``/ ``install_rustup_toolchains`` + ``set_rustup_default``)
maintain the stores the next request's fact read consults.

The load-bearing assertion is the migration's shape claim, the ``ruby`` (D9)
shape: **one ``FileExists`` barrier and up to two request waves** -- wave 0 the
provisioning, the barrier, wave 1 the crate request (plus the toolchain request
on Ubuntu) that read the ``RustupToolchains``/``CargoPackages`` facts. The
barrier is what makes the shape dry-safe and fresh-host-safe: on a host that
starts without the binary, those reads would exit 127, so they ride a wave that
is only planned once the binary provably exists. The barrier probes the family's
own binary -- ``/usr/bin/rustup`` on Ubuntu, ``/usr/bin/cargo`` on RedHat, which
has no ``rustup`` RPM in any EL repository (D2, D7). The package mutators create
no payload file, so ``make_hosts`` bridges the family's binary into
``existing_files`` to model the post-install state a real host has at the barrier
(the ``test_ruby.py`` precedent); the withheld-binary pass exercises the
defer-to-next-invocation branch. The second claim is idempotence: rerun against
the same persistent hosts and pass 2 reports no change anywhere.

The family guard is exercised on all three inventory families: the RedHat target
runs the same requests through ``dnf`` with its own requirement *and* package
tables (``acl`` absent, the AppStream compiler set instead of the ``rustup``
deb), emits no toolchain request at all (D7), and the ``db1`` Alpine host --
genuinely unsupported upstream, which is why parity excludes it -- returns before
its first yield and records nothing at all.
"""

import pytest

from reemote import run_waves
from reemote.modules.files import FileExists
from reemote.roles import RustupVars, rustup
from reemote.roles.rustup import (
    CARGO_BIN,
    REDHAT_PACKAGES,
    REDHAT_REQUIREMENTS,
    RUSTUP_BIN,
    TARGET_FAMILIES,
    TOOLCHAIN_BINS,
    UBUNTU_PACKAGES,
    UBUNTU_REQUIREMENTS,
)
from reemote.rolevars import resolve_vars
from tests.simulated_host import SimulatedHost

#: The crates/toolchain rustup name a fresh pass converges, as the simulated
#: host's store keys it (``stable-x86_64-unknown-linux-gnu``).
STABLE_KEY = "stable-x86_64-unknown-linux-gnu"

WAVE0_NAMES = ["Install Rust build requirements", "Install Rust packages"]
TOOLCHAIN_NAME = "Set default toolchain"
CRATES_NAME = "Install cargo crates"
#: Ubuntu runs all four requests; RedHat runs three -- no toolchain selection
#: without a rustup binary (D7).
REQUEST_NAMES = WAVE0_NAMES + [TOOLCHAIN_NAME, CRATES_NAME]
REDHAT_NAMES = WAVE0_NAMES + [CRATES_NAME]


def make_inventory(**overrides) -> list[dict]:
    """A three-host inventory: Ubuntu and RedHat targets, one Alpine host to skip.

    The role variables ride in the entries' ``roles`` mapping under ``"rustup"``,
    bound by ``resolve_vars``; the overrides apply to *both* target families.
    With no overrides the role defaults apply (the family requirement and Rust
    package tables, ``stable``, ``cargo-arch``).
    """
    rustup_vars: dict = dict(overrides)
    return [
        {
            "host": "ubuntu",
            "family": "Ubuntu",
            "connection": {
                "address": "192.0.2.10",
                "username": "supervisor",
                "key_path": "~/.ssh/id_ed25519",
            },
            "tags": ["ubuntu_host", "apt_package_manager"],
            "roles": {"rustup": rustup_vars},
        },
        {
            "host": "web1",
            "family": "RedHat",
            "connection": {"address": "192.0.2.11", "username": "admin"},
            "roles": {"rustup": rustup_vars},
        },
        {
            "host": "db1",
            "family": "Alpine",
            "connection": {"address": "192.0.2.12", "username": "root"},
        },
    ]


def make_hosts(
    inventory: list[dict], *, bin_present: bool = True
) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts.

    A stock target machine with nothing installed. ``bin_present`` seeds (or
    withholds) the binary the D4 barrier reads -- ``/usr/bin/rustup`` on Ubuntu,
    ``/usr/bin/cargo`` on RedHat. The package mutators create no payload file,
    so the default bridges it to model the post-install state a real host has
    when the barrier runs; ``False`` exercises the defer-to-next-invocation
    branch.
    """
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        host.apt_packages = {}
        host.packages = {}
        host.cargo_packages = {}
        host.rustup_toolchains = {}
        host.existing_files = set()
        family = entry.get("family")
        if family in TOOLCHAIN_BINS and bin_present:
            host.existing_files.add(TOOLCHAIN_BINS[family])
        hosts[host.name] = host
    return hosts


async def run_role(
    inventory: list[dict], hosts: dict[str, SimulatedHost], *, dry: bool = False
):
    """Resolve variables, build the sync factory's deploy, and run one wave pass."""
    v = resolve_vars(RustupVars, "rustup", inventory)

    def factory(entry: dict) -> SimulatedHost:
        # The *same* host object every pass, so state survives the rerun.
        return hosts[entry["host"]]

    # A plain (non-async) factory: called, not awaited.
    deploy = rustup(v)
    report, _hosts = await run_waves(
        inventory, deploy, host_factory=factory, dry=dry
    )
    return report


def changed_entries(report) -> list:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


def names_for(report, hostname: str) -> list[str]:
    """One host's request-log entry names, in log order."""
    return [
        entry.name
        for entry in report.merged().log
        if entry.host == hostname and entry.name in REQUEST_NAMES
    ]


def record_shape(report, hostname: str):
    """One host's (ordered barrier ``fact_cls`` list, request wave numbers) pass.

    ``run_waves`` counts only waves that applied a request; a barrier record
    carries ``barrier`` (a fact barrier carries ``fact_cls``) and a request
    record carries ``log``. The role claims exactly one ``FileExists`` barrier
    splitting two request waves.
    """
    records = [r for r in report.records if r.host == hostname]
    barriers = [getattr(r.barrier, "fact_cls", None) for r in records if r.barrier]
    waves = sorted({r.wave for r in records if r.log is not None})
    return barriers, waves


# --- the shape: FileExists barrier splitting two request waves ------------------


async def test_stream_is_one_fact_barrier_then_two_waves():
    """§18.9's falsifier for this role: one FileExists barrier, then the waves.

    No ``act``/``control``/checkpoint; a second barrier or a third request wave
    would mean a read was pulled out of the operations that already take it.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    barriers, waves = record_shape(report, "ubuntu")
    assert barriers == [FileExists]
    assert waves == [0, 1]
    assert names_for(report, "ubuntu") == REQUEST_NAMES

    # The rerun re-derives the barrier and both waves, so the shape is stable.
    second = await run_role(inventory, hosts)
    second_barriers, second_waves = record_shape(second, "ubuntu")
    assert second_barriers == [FileExists]
    assert second_waves == [0, 1]


# --- the first pass really converges a fresh host ------------------------------


async def test_first_pass_installs_everything():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]

    report = await run_role(inventory, hosts)

    # Both package requests landed in the apt store, requirements first.
    for name in UBUNTU_REQUIREMENTS + UBUNTU_PACKAGES:
        assert name in host.apt_packages
    # The toolchain is installed *and* the default, through the qualified key.
    assert host.rustup_toolchains == {STABLE_KEY: True}
    # The crates are in the cargo store.
    assert set(host.cargo_packages) == {"cargo-arch"}

    assert changed_entries(report)
    assert names_for(report, "ubuntu") == REQUEST_NAMES


async def test_off_target_alpine_host_is_never_touched():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    skipped = hosts["db1"]
    assert skipped.apt_packages == {}
    assert skipped.packages == {}
    assert skipped.cargo_packages == {}
    assert skipped.rustup_toolchains == {}
    # The family guard returns before the first yield, so the off-target host
    # emits no log entry, records no barrier and is never contacted.
    assert not any(entry.host == "db1" for entry in report.merged().log)
    assert not [r for r in report.records if r.host == "db1"]
    assert TARGET_FAMILIES == ("Ubuntu", "RedHat")


async def test_redhat_target_runs_through_dnf_with_its_own_tables():
    """The family dispatch: same request names, dnf stores, RedHat tables.

    ``vars/RedHat.yml`` never listed ``acl``, and no EL repository ships a
    ``rustup`` RPM (D2), so RedHat installs the AppStream compiler set and emits
    no toolchain request at all (D7) while the crate request still runs.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["web1"]

    barriers, waves = record_shape(report, "web1")
    assert barriers == [FileExists]
    assert waves == [0, 1]

    # The dnf store, not apt's: the dispatch picked dnf.packages per family.
    assert host.apt_packages == {}
    for name in REDHAT_REQUIREMENTS + REDHAT_PACKAGES:
        assert name in host.packages
    assert "acl" not in host.packages
    # D2: there is no ``rustup`` package to ask for on this family.
    assert "rustup" not in host.packages
    # D7: no rustup binary, so the toolchain request is never emitted and the
    # store stays empty even though wave 1 ran.
    assert names_for(report, "web1") == REDHAT_NAMES
    assert TOOLCHAIN_NAME not in names_for(report, "web1")
    assert host.rustup_toolchains == {}
    assert set(host.cargo_packages) == {"cargo-arch"}

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


# --- the second pass is a no-op -------------------------------------------------


async def test_second_pass_changes_nothing():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_entries(first), "the first pass must actually deploy something"

    # No bridging needed: each op's fact read (AptPackages/DnfPackages/
    # RustupToolchains/CargoPackages) now answers "already there", so pass 2
    # emits no commands -- convergence proves the barrier shape is honest.
    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    # Every request still ran (its read still happens on every pass).
    assert names_for(second, "ubuntu") == REQUEST_NAMES


async def test_dry_preview_parks_at_the_barrier():
    """``dry=True`` previews wave 0 then stops at the FileExists barrier.

    With the binary withheld the run reads it, answers ``unknown until run`` and
    never materializes wave 1 -- so no store mutates and no rustup/cargo probe
    runs against a host that has no rustup. This is the shape that the live
    fresh-host run needs (the whole reason for the barrier).
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory, bin_present=False)
    host = hosts["ubuntu"]

    report = await run_role(inventory, hosts, dry=True)

    # Wave 0 planned; nothing applied.
    assert host.apt_packages == {}
    assert host.packages == {}
    assert host.cargo_packages == {}
    assert host.rustup_toolchains == {}
    assert hosts["web1"].packages == {}
    assert changed_entries(report) == []
    # The dry preview parks at the FileExists barrier on both target hosts.
    assert report.tree(show_commands=True).count("barrier: FileExists → unknown until run") == 2


# --- the withheld binary defers wave 1 to the next invocation -------------------


async def test_binary_absent_defers_the_toolchain_wave():
    """D4: with no ``rustup`` yet, wave 0 provisions and wave 1 does not run.

    The next invocation (after the real package install landed the binary) then
    runs wave 1 -- the live double-run converges; nothing is silently dropped.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory, bin_present=False)
    host = hosts["ubuntu"]

    first = await run_role(inventory, hosts)

    # Wave 0 applied (packages installed), but the barrier read no binary, so
    # neither the toolchain nor the crate request ran.
    assert names_for(first, "ubuntu") == WAVE0_NAMES
    assert "rustup" in host.apt_packages
    assert host.rustup_toolchains == {}
    assert host.cargo_packages == {}

    # Bridge the binary the real install would have left, then rerun.
    host.existing_files.add(RUSTUP_BIN)
    second = await run_role(inventory, hosts)
    assert names_for(second, "ubuntu") == REQUEST_NAMES
    assert host.rustup_toolchains == {STABLE_KEY: True}
    assert set(host.cargo_packages) == {"cargo-arch"}

    third = await run_role(inventory, hosts)
    assert changed_entries(third) == []


async def test_redhat_binary_absent_defers_the_crate_wave():
    """The RedHat barrier probes ``/usr/bin/cargo``, not a rustup path.

    Withholding the binary defers the crate wave, and bridging the *wrong* path
    (``/usr/bin/rustup``, which no EL package provides) does not release it -- so
    the per-family probe target is exercised rather than assumed (D4, D7).
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory, bin_present=False)
    host = hosts["web1"]

    first = await run_role(inventory, hosts)
    assert names_for(first, "web1") == WAVE0_NAMES
    assert host.cargo_packages == {}

    # The Ubuntu binary is the wrong key for this family; wave 1 stays deferred.
    host.existing_files.add(RUSTUP_BIN)
    still = await run_role(inventory, hosts)
    assert names_for(still, "web1") == WAVE0_NAMES
    assert host.cargo_packages == {}

    host.existing_files.add(CARGO_BIN)
    second = await run_role(inventory, hosts)
    assert names_for(second, "web1") == REDHAT_NAMES
    assert set(host.cargo_packages) == {"cargo-arch"}

    third = await run_role(inventory, hosts)
    assert changed_entries(third) == []


async def test_redhat_packages_field_carries_the_version_pin():
    """D7's escape hatch: a RedHat host pins its compiler through ``packages``.

    ``dnf.packages`` takes the apt-style ``name=version`` spelling and translates
    it for the shell, so the field standing in for rustup's alias selection is
    version-aware rather than name-only.
    """
    inventory = make_inventory(packages=("rust=1.98.1", "cargo=1.98.1"))
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["web1"]

    assert names_for(report, "web1") == REDHAT_NAMES
    assert host.packages["rust"] == ["1.98.1"]
    assert host.packages["cargo"] == ["1.98.1"]

    second = await run_role(inventory, hosts)
    assert not [e for e in second.merged().log if e.host == "web1" and e.changed]


# --- a drifted store repairs only the affected wave -----------------------------


async def test_drifted_toolchain_and_missing_crate_repair():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)

    # Someone cleared the default flag and dropped the crate: the package wave
    # stays a no-op, the toolchain and crate requests repair in wave 1.
    hosts["ubuntu"].rustup_toolchains = {STABLE_KEY: False}
    hosts["ubuntu"].cargo_packages = {}

    report = await run_role(inventory, hosts)
    by_name = {
        entry.name: entry for entry in report.merged().log if entry.host == "ubuntu"
    }
    assert not by_name["Install Rust build requirements"].changed
    assert not by_name["Install Rust packages"].changed
    assert by_name[TOOLCHAIN_NAME].changed
    assert by_name[CRATES_NAME].changed
    assert hosts["ubuntu"].rustup_toolchains == {STABLE_KEY: True}
    assert set(hosts["ubuntu"].cargo_packages) == {"cargo-arch"}

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


# --- the variables gate the requests ----------------------------------------------


async def test_empty_tuples_skip_their_requests():
    """An empty ``cargo_crates``/``requirements`` is Ansible's skip: no request."""
    inventory = make_inventory(cargo_crates=(), requirements=())
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert names_for(report, "ubuntu") == ["Install Rust packages", TOOLCHAIN_NAME]
    assert hosts["ubuntu"].cargo_packages == {}
    # Only the Rust packages themselves, no requirement round.
    assert set(hosts["ubuntu"].apt_packages) == set(UBUNTU_PACKAGES)


async def test_custom_version_and_packages_flow_through():
    inventory = make_inventory(
        default_version="nightly",
        packages=("rustup", "cargo"),
        cargo_crates=("cargo-edit",),
    )
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    host = hosts["ubuntu"]
    assert set(host.apt_packages) == {*UBUNTU_REQUIREMENTS, "rustup", "cargo"}
    assert host.rustup_toolchains == {"nightly-x86_64-unknown-linux-gnu": True}
    assert set(host.cargo_packages) == {"cargo-edit"}
    assert names_for(report, "ubuntu") == REQUEST_NAMES

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


# --- the pure helpers, unit-tested directly ---------------------------------------


def test_requirements_table_per_family():
    hv = RustupVars()
    assert hv.requirements_for("Ubuntu") == UBUNTU_REQUIREMENTS
    assert hv.requirements_for("RedHat") == REDHAT_REQUIREMENTS
    assert "acl" in UBUNTU_REQUIREMENTS
    assert "acl" not in REDHAT_REQUIREMENTS


def test_packages_table_per_family():
    """D2's family split: the rustup deb on Ubuntu, the AppStream set on RedHat."""
    hv = RustupVars()
    assert hv.packages_for("Ubuntu") == UBUNTU_PACKAGES
    assert hv.packages_for("RedHat") == REDHAT_PACKAGES
    assert UBUNTU_PACKAGES == ("rustup",)
    assert REDHAT_PACKAGES == ("rust", "cargo", "rustfmt", "clippy")
    # The one knob a RedHat host uses to select a compiler version instead of
    # rustup's alias mechanism (D7).
    assert hv.packages_for("RedHat") != hv.packages_for("Ubuntu")


def test_packages_override_wins_for_both_families():
    hv = RustupVars(packages=("rust=1.98.1", "cargo=1.98.1"))
    assert hv.packages_for("Ubuntu") == ("rust=1.98.1", "cargo=1.98.1")
    assert hv.packages_for("RedHat") == ("rust=1.98.1", "cargo=1.98.1")


def test_requirements_override_wins_for_both_families():
    hv = RustupVars(requirements=("gcc",))
    assert hv.requirements_for("Ubuntu") == ("gcc",)
    assert hv.requirements_for("RedHat") == ("gcc",)


def test_model_defaults():
    hv = RustupVars()
    # None means "take the family's table" -- D2's per-family provider choice.
    assert hv.packages is None
    assert hv.default_version == "stable"
    # The one deliberate departure from Ansible's ``rustup_cargo_crates``
    # (``["fd-find", "ripgrep"]``): a single fast-compiling crate keeps the
    # self-restoring example within a sane runtime.
    assert hv.cargo_crates == ("cargo-arch",)
    assert hv.requirements is None


def test_barrier_probes_the_package_manager_paths():
    # The D4 barrier probes the distro package paths, not ~/.cargo/bin (D2), and
    # picks the binary each family's deferred wave actually invokes (D7).
    assert RUSTUP_BIN == "/usr/bin/rustup"
    assert CARGO_BIN == "/usr/bin/cargo"
    assert TOOLCHAIN_BINS == {"Ubuntu": RUSTUP_BIN, "RedHat": CARGO_BIN}


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"default_version": ""}, "rustup_default_version"),
        ({"default_version": 42}, "default_version"),
        ({"rustup_user": "deploy"}, "rustup_user"),
        ({"unknown": 1}, "unknown"),
    ],
)
def test_vars_reject_invalid_values(kwargs, match):
    # pydantic's ValidationError is a ValueError; so is the validator raise.
    # ``extra="forbid"`` is what rejects upstream's rustup_user -- D3.
    with pytest.raises(ValueError, match=match):
        RustupVars(**kwargs)
