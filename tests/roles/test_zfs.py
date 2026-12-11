# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``zfs`` role.

The role is library code, so it is imported (``from reemote.roles import zfs``)
and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, zfs(v), host_factory=...)``. Two assertions carry the
migration's claims, exactly as in the ``test_apache`` / ``test_repo_epel``
precedent:

* **convergence** -- run the role, then run it again against the same persistent
  hosts, and the second pass reports no change anywhere. Both families are
  pinned (Ubuntu and RedHat), because the install branch and the repo/key work
  differ between them.
* **family guard** -- a host outside the two target families emits no request,
  no barrier and no log line, and its stores stay untouched.

Every ``act(Shell)`` barrier is answered from ``host.shell_results`` keyed by
its exact rendering: a sudo'd action becomes ``"sudo <command>"``, a plain one
stays verbatim. The always-run importable probe and the two shell handlers are
seeded by every target host; the pool ``create``/``import``/``set`` keys are
built from the role module's own command helpers so a barrier test never drifts
from what the body emits.
"""

from typing import Any

import pytest
from pydantic import ValidationError

from reemote import run_waves
from reemote.roles import ZfsOutputs, ZfsVars, zfs
from reemote.roles.zfs import (
    MANAGED_HEADER,
    ZFS_REPO_KEYID,
    _create_command,
    _import_command,
    _pool_dataset_properties,
    _set_command,
    changed_zfs_properties,
    distribution_codename,
    distribution_version,
    header_lines,
    headers_from_packages,
    parse_importable,
    parse_udev_properties,
    property_pairs,
    render_io_scheduler,
    render_modprobe,
    render_zfs_repo,
    resolve_default_release,
    resolved_pools,
    undefined_units,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from reemote.stages import scoped
from tests.simulated_host import SimulatedHost

# --- the shell-barrier strings the body always emits --------------------------

#: The importable-pool probe (no sudo), byte-identical to the role body's literal.
IMPORTABLE = "zpool import 2>&1 | sed -nr 's/^\\s*pool: (.*)/\\1/p'"
#: The two shell handlers, each elevated -> recorded as a ``"sudo ..."`` string.
INITRAMFS = "sudo update-initramfs -u -k all"
UDEV_RELOAD = "sudo udevadm control --reload && udevadm trigger"


def _ok(stdout: str = "") -> dict[str, Any]:
    return {"exit_status": 0, "stdout": stdout, "stderr": ""}


def make_entry(name: str, family: str, **zfs_role: Any) -> dict[str, Any]:
    """One inventory entry carrying a ``roles.zfs`` mapping (bare field names)."""
    return {
        "host": name,
        "family": family,
        "connection": {"address": "192.0.2.10", "username": "admin"},
        "roles": {"zfs": zfs_role},
    }


def seed(host: SimulatedHost, family: str) -> None:
    """Pre-state a fresh target machine plus the always-run barrier answers.

    The three shell keys every non-pool pass parks on are seeded unconditionally:
    a RedHat host never runs ``update-initramfs`` (the handler is Debian-gated),
    but seeding an unused key is harmless -- only a *missing* key raises. The
    package/dataset stores start empty so the first pass has work to do.
    """
    host.linux_distribution = dict(
        {
            "Ubuntu": {
                "name": "Ubuntu",
                "family": "Ubuntu",
                "major": 24,
                "minor": 4,
                "release_meta": {"VERSION_CODENAME": "noble"},
            },
            "RedHat": {
                "name": "CentOS Stream",
                "family": "RedHat",
                "major": 9,
                "minor": None,
                "release_meta": {},
            },
        }[family]
    )
    host.shell_results[IMPORTABLE] = _ok()
    host.shell_results[INITRAMFS] = _ok()
    host.shell_results[UDEV_RELOAD] = _ok()


def make_hosts(
    inventory: list[dict[str, Any]],
    *,
    key_imported: bool = True,
) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, seeding targets.

    Only a target-family entry is seeded; an off-target host keeps its stock
    empty stores so an accidental request on it is caught by the untouched-store
    assertions. ``key_imported`` plants the OpenZFS rpm key under its short id so
    the RedHat ``dnf.key`` import is a gated no-op on both passes -- the
    simulation derives a content-hash keyid, not ``f14ab620``, so without this a
    RedHat rerun would re-import forever.
    """
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if entry.get("family") in ("Ubuntu", "RedHat"):
            seed(host, entry["family"])
            if key_imported:
                host.rpm_gpg_keys.append(
                    {
                        "keyid": ZFS_REPO_KEYID.lower(),
                        "release": "614b6205",
                        "summary": "ZFS on Linux <zfs@zfsonlinux.org> public key",
                    }
                )
        hosts[host.name] = host
    return hosts


async def run_role(
    inventory: list[dict[str, Any]],
    hosts: dict[str, SimulatedHost],
    *,
    dry: bool = False,
) -> Any:
    """Resolve the role's variables and run one wave pass against persistent hosts."""
    v = resolve_vars(ZfsVars, "zfs", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(inventory, zfs(v), host_factory=factory, dry=dry)
    return report


def changed_entries(report: Any) -> list[Any]:
    return [entry for entry in report.merged().log if entry.changed]


def names(report: Any, host: str) -> list[str]:
    return [entry.name for entry in report.merged().log if entry.host == host]


def entry_named(report: Any, name: str, host: str) -> Any:
    return next(
        entry for entry in report.merged().log if entry.name == name and entry.host == host
    )


# --- pure helpers ------------------------------------------------------------


def test_changed_zfs_properties_diffs_and_feature_rule():
    changed = changed_zfs_properties(
        {"compression": "lz4", "ashift": "12"},
        {"compression": "gzip", "readonly": True, "missing": "x"},
    )
    assert changed == {"compression": "gzip", "readonly": "on", "missing": "x"}
    # A feature@ property only changes going *to* disabled from active/enabled.
    assert changed_zfs_properties({"feature@x": "active"}, {"feature@x": "disabled"}) == {
        "feature@x": "disabled"
    }
    assert changed_zfs_properties({"feature@x": "active"}, {"feature@x": "enabled"}) == {}
    assert changed_zfs_properties({"feature@x": "disabled"}, {"feature@x": "enabled"}) == {}


def test_property_pairs_sorted_and_stringified():
    assert property_pairs({"b": 2, "a": True, "c": "x"}) == (
        ("a", "on"),
        ("b", "2"),
        ("c", "x"),
    )


def test_parse_importable_and_header_lines():
    assert parse_importable("\tpool: tank\n pool: data\n  guid: 123\n") == frozenset(
        {"tank", "data"}
    )
    assert parse_importable("") == frozenset()
    assert header_lines("mirror\n  /dev/sda\n  /dev/sdb") == "mirror /dev/sda /dev/sdb"


def test_headers_from_packages_maps_images_to_headers():
    packages = [
        {"name": "linux-image-6.8.0-generic", "versions": ["1"]},
        {"name": "linux-image-generic", "versions": ["1"]},
        {"name": "curl", "versions": ["1"]},
    ]
    assert headers_from_packages(packages) == (
        "linux-headers-6.8.0-generic",
        "linux-headers-generic",
    )
    assert headers_from_packages([]) == ()


def test_resolve_default_release_channel():
    assert resolve_default_release(None, "noble") == "noble-backports"
    assert resolve_default_release(None, "") is None
    assert resolve_default_release("", "noble") is None
    assert resolve_default_release("jammy-security", "noble") == "jammy-security"


def test_distribution_version_and_codename():
    assert distribution_version({"major": 9}) == "9"
    assert distribution_version({"major": None}) == ""
    assert distribution_codename({"release_meta": {"VERSION_CODENAME": "noble"}}) == "noble"
    assert distribution_codename({}) == ""


def test_render_zfs_repo_toggles_by_style():
    kmod = render_zfs_repo("9", "kmod", "")
    dkms = render_zfs_repo("9", "dkms", "http://proxy:3128")
    assert "[zfs]" in kmod and "[zfs-kmod]" in kmod
    # kmod style: the kmod section enabled, the dkms section off.
    assert "enabled         = 1" in kmod.split("[zfs-kmod]")[1]
    assert "enabled         = 0" in kmod.split("[zfs-kmod]")[0]
    assert "proxy           = http://proxy:3128" in dkms
    assert "epel/9/$basearch" in dkms


def test_render_modprobe_and_io_scheduler():
    assert render_modprobe({"zfs_txg_timeout": "5", "bsp": True}) == (
        MANAGED_HEADER + "options zfs bsp=on\noptions zfs zfs_txg_timeout=5\n"
    )
    rules = render_io_scheduler(
        [{"ID_SERIAL": "abc"}, {"ID_PATH": "pci-0"}, {"nothing": "x"}]
    )
    assert 'ENV{ID_SERIAL}=="abc"' in rules
    assert 'ENV{ID_PATH}=="pci-0"' in rules
    assert "nothing" not in rules


def test_parse_udev_properties_splits_on_first_equals():
    props = parse_udev_properties("ID_SERIAL=abc\ncolon=value=extra\nNOEQ\n")
    assert props == {"ID_SERIAL": "abc", "colon": "value=extra"}


def test_undefined_units_skips_template_and_wanted():
    unit_files = {
        "zpool-scrub@.service": {},
        "zpool-scrub@tank.service": {},
        "zpool-scrub@old.service": {},
        "zpool-trim@tank.service": {},
    }
    assert undefined_units(unit_files, "zpool-scrub@", {"tank"}) == ["old"]
    assert undefined_units(unit_files, "zpool-trim@", {"tank"}) == []


# --- command builders feed the pool barriers ---------------------------------


def test_create_import_set_commands_shape():
    pool = {
        "name": "tank",
        "vdev": "mirror /dev/sdb /dev/sdc",
        "dont_enable_features": True,
        "properties": {"ashift": "12"},
        "extra_create_options": "",
        "extra_import_options": "-o altroot=/mnt",
    }
    ds = (("compression", "lz4"),)
    create = _create_command("tank", pool, ds)
    # shlex.quote leaves the plain pool name and ``k=v`` tokens unquoted.
    assert create == (
        "zpool create -d -o ashift=12 -O compression=lz4 tank "
        "mirror /dev/sdb /dev/sdc"
    )
    imp = _import_command("tank", pool)
    assert imp == "zpool import -o ashift=12 -o altroot=/mnt tank"
    assert _set_command("tank", "compression", "gzip") == "zpool set compression=gzip tank"


def test_resolved_pools_merges_defaults_under_each_pool():
    v = ZfsVars(
        pools=({"name": "tank", "trim": True},),
        pools_defaults={"ashift": "12", "vdev": "raidz"},
    )
    [pool] = resolved_pools(v)
    # The pool's own explicit field wins; an unset field falls back to defaults.
    assert pool["name"] == "tank"
    assert pool["trim"] is True
    assert pool["ashift"] == "12"
    assert pool["vdev"] == "raidz"


# --- variable validation -----------------------------------------------------


def test_scoped_out_flags_raise():
    with pytest.raises(ValidationError):
        ZfsVars(use_zfs_mount_generator=True)
    with pytest.raises(ValidationError):
        ZfsVars(zrepl_enabled=True)


def test_config_none_ioscheduler_normalises_list_to_tuple():
    assert ZfsVars(config_none_ioscheduler=["/dev/sda", "/dev/sdb"]).config_none_ioscheduler == (
        "/dev/sda",
        "/dev/sdb",
    )


def test_unknown_inventory_key_raises_role_vars_error():
    inventory = [make_entry("u1", "Ubuntu", listen_prot=80)]
    with pytest.raises(RoleVarsError):
        resolve_vars(ZfsVars, "zfs", inventory)


def test_extra_field_forbidden():
    with pytest.raises(ValidationError):
        ZfsVars(nonexistent_variable=1)


# --- the family guard --------------------------------------------------------


async def test_off_target_family_emits_nothing():
    inventory = [make_entry("alpine", "Alpine")]
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["alpine"]

    assert [record for record in report.records if record.host == "alpine"] == []
    assert [e for e in report.merged().log if e.host == "alpine"] == []
    assert host.remote_files == {}
    assert host.kernel_modules == {}
    assert host.enabled_services == set()
    assert host.ran_shells == []


# --- Ubuntu: first pass deploys, second pass converges -----------------------


async def test_ubuntu_first_pass_and_convergence():
    inventory = [
        make_entry(
            "u1",
            "Ubuntu",
            kernel_module_parameters={"zfs_txg_timeout": "5"},
        )
    ]
    hosts = make_hosts(inventory)
    host = hosts["u1"]

    first = await run_role(inventory, hosts)

    # The install, config and service requests all ran and reported changes.
    for name in (
        "refresh apt cache",
        "install zfsutils-linux",
        "load zfs module",
        "load zfs module at boot",
        "configure ZFS kernel parameters",
        "configure ZFS userland defaults",
        "manage zfs-mount",
        "create journald after-zfs-mount dependency",
        "reload systemd daemon",
    ):
        assert entry_named(first, name, "u1").changed, name
    # A disabled-by-default unit request no-ops on a fresh host.
    assert not entry_named(first, "manage zfs-zed", "u1").changed

    # Config file bytes and boot state landed.
    assert host.remote_files["/etc/modprobe.d/zfs.conf"].decode() == (
        MANAGED_HEADER + "options zfs zfs_txg_timeout=5\n"
    )
    assert host.remote_files["/etc/modules-load.d/zfs.conf"] == b"zfs\n"
    assert "zfs" in host.kernel_modules
    assert "zfs-mount.service" in host.enabled_services

    # The two Debian-gated shell handlers fired on the changed config files.
    assert host.ran_shells.count(INITRAMFS) == 1
    assert host.ran_shells.count(UDEV_RELOAD) == 1

    # The role publishes its outputs even though nothing consumed them here.
    second = await run_role(inventory, hosts)
    assert changed_entries(second) == [], [e.name for e in changed_entries(second)]
    # The handler gates are the checkpoint, so a converged pass runs neither act.
    assert host.ran_shells.count(INITRAMFS) == 1
    assert host.ran_shells.count(UDEV_RELOAD) == 1


async def test_ubuntu_headers_barrier_when_kernels_installed():
    inventory = [make_entry("u1", "Ubuntu")]
    hosts = make_hosts(inventory)
    host = hosts["u1"]
    host.apt_packages = {"linux-image-6.8.0-generic": ["1"]}
    barrier = "sudo apt-get install -y linux-headers-6.8.0-generic || true"
    host.shell_results[barrier] = _ok()

    await run_role(inventory, hosts)

    assert barrier in host.ran_shells


# --- RedHat: repo, key, package, then convergence ----------------------------


async def test_redhat_first_pass_and_convergence():
    inventory = [make_entry("rh1", "RedHat")]
    hosts = make_hosts(inventory)
    host = hosts["rh1"]

    first = await run_role(inventory, hosts)

    # The repo file and GPG key file are laid, the package installed.
    for name in (
        "add ZFS dnf repository",
        "install ZFS RPM GPG key file",
        "install zfs",
        "configure ZFS kernel parameters",
    ):
        assert entry_named(first, name, "rh1").changed, name
    # The keyid gate makes the import a no-op because the key was pre-seeded.
    assert not entry_named(first, "import ZFS RPM GPG key", "rh1").changed

    assert b"[zfs-kmod]" in host.remote_files["/etc/yum.repos.d/zfs.repo"]
    assert b"BEGIN PGP PUBLIC KEY" in host.remote_files[
        "/etc/pki/rpm-gpg/RPM-GPG-KEY-zfsonlinux"
    ]
    assert host.remote_files["/etc/modules-load.d/zfs.conf"] == b"zfs\n"

    # update-initramfs is Debian-only, so it never runs on RedHat.
    assert INITRAMFS not in host.ran_shells

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == [], [e.name for e in changed_entries(second)]


# --- the three-way pool path -------------------------------------------------


async def test_pool_created_when_absent_everywhere():
    inventory = [
        make_entry(
            "u1",
            "Ubuntu",
            pools=({"name": "tank", "vdev": "mirror /dev/sdb /dev/sdc"},),
        )
    ]
    hosts = make_hosts(inventory)
    host = hosts["u1"]
    v = resolve_vars(ZfsVars, "zfs", inventory)
    hv = v["u1"]
    [pool] = resolved_pools(hv)
    create_key = f"sudo {_create_command('tank', pool, _pool_dataset_properties(pool, hv))}"
    host.shell_results[create_key] = _ok()

    await run_role(inventory, hosts)

    assert create_key in host.ran_shells


async def test_pool_imported_when_importable_only():
    inventory = [make_entry("u1", "Ubuntu", pools=({"name": "tank"},))]
    hosts = make_hosts(inventory)
    host = hosts["u1"]
    host.shell_results[IMPORTABLE] = _ok("\tpool: tank\n")
    v = resolve_vars(ZfsVars, "zfs", inventory)
    [pool] = resolved_pools(v["u1"])
    import_key = f"sudo {_import_command('tank', pool)}"
    host.shell_results[import_key] = _ok()

    await run_role(inventory, hosts)

    assert import_key in host.ran_shells


async def test_pool_properties_set_when_available():
    inventory = [
        make_entry("u1", "Ubuntu", pools=({"name": "tank", "properties": {"ashift": "12"}},))
    ]
    hosts = make_hosts(inventory)
    host = hosts["u1"]
    # The pool already exists on the machine with a different ashift: set-branch.
    host.zfs_pools = {"tank": {"ashift": "9"}}
    set_key = f"sudo {_set_command('tank', 'ashift', '12')}"
    host.shell_results[set_key] = _ok()

    report = await run_role(inventory, hosts)

    assert set_key in host.ran_shells
    # The root dataset is reconciled through the self-diffing dataset operation.
    assert entry_named(report, "configure tank root dataset", "u1") is not None


# --- dry preview -------------------------------------------------------------


async def test_dry_preview_applies_nothing():
    inventory = [make_entry("u1", "Ubuntu")]
    hosts = make_hosts(inventory)
    host = hosts["u1"]

    report = await run_role(inventory, hosts, dry=True)

    assert report.merged().log == []
    assert host.remote_files.get("/etc/modules-load.d/zfs.conf") is None
    assert host.kernel_modules == {}


# --- outputs -----------------------------------------------------------------


async def test_role_returns_outputs():
    """A composing role captures ``ZfsOutputs`` via ``yield from scoped(...)``.

    ``run_waves`` returns the materialized hosts, not the deploy's return value:
    a role publishes its outputs to a parent generator that captures them with
    ``out = yield from scoped("zfs", zfs(v))(host)``. Both paths matter -- the
    target host reports its pool names and the loaded module, an off-target host
    still returns an empty ``ZfsOutputs`` because the guard returns, not raises.
    """
    inventory = [
        make_entry("u1", "Ubuntu", pools=({"name": "tank"},)),
        make_entry("alpine", "Alpine"),
    ]
    hosts = make_hosts(inventory)
    v = resolve_vars(ZfsVars, "zfs", inventory)
    # The declared pool is in neither ZfsPools nor the importable probe, so the
    # body takes the create branch -- seed the barrier it emits.
    [pool] = resolved_pools(v["u1"])
    create_key = f"sudo {_create_command('tank', pool, _pool_dataset_properties(pool, v['u1']))}"
    hosts["u1"].shell_results[create_key] = _ok()
    captured: dict[str, ZfsOutputs] = {}

    def parent(host):
        outputs = yield from scoped("zfs", zfs(v))(host)
        captured[host.name] = outputs

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    _report, _hosts = await run_waves(inventory, parent, host_factory=factory)

    assert captured["u1"].pools == ("tank",)
    assert captured["u1"].module_loaded is True
    assert captured["alpine"] == ZfsOutputs()
