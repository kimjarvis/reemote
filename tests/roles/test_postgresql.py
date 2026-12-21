# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``postgresql`` role (design doc §17.7, T9).

The role is library code now, so it is imported (``from reemote.roles import
postgresql, postgresql_data``) and replayed against ``SimulatedHost`` through the
real wave driver. It is the only role driven as **two** ``run_waves`` passes,
because it is two factories on two inventory views (design doc section 13):

* **pass A** -- ``postgresql(v)`` on the ordinary (root) view: the distribution
  and FIPS barriers, install, initialize, the ``stat`` gate and ``initdb`` as
  ``act`` barriers, configure, the service and the handler.
* **pass B** -- ``postgresql_data(v)`` on a second inventory whose
  ``privilege.sudo_user`` names the OS ``postgres`` user: the ``PostgresqlRoles``
  catalog barrier (a reachability gate), then users, databases and privileges.

The inventory carries the parity claim: ``web1`` (CentOS Stream 9) and ``ubuntu``
(Ubuntu 24.04) are both targets -- the two halves of the vars dispatch, ``dnf``
against ``apt`` plus Ubuntu's ``locale_gen`` loop -- and ``alpine`` is the
off-target the family guard silences, which is parity rather than scope because
upstream ships no Alpine path either. Every tree below therefore interleaves the
two targets request by request: the wave engine applies each planned step across
all hosts before pulling the next one, and closes a wave only once every host is
parked, so Ubuntu's fifth request shares a wave with the checkpoint that ends
RedHat's fourth.

Two assertions carry the migration's claims, exactly as in the
``tests/roles/test_apache.py`` precedent:

* **convergence** -- run both passes, then run them again against the same
  persistent hosts, and the second run reports no change anywhere. Because the
  rerun re-derives the distribution, the FIPS state, the ``stat`` gate and the
  catalog read through ``run_waves``, this proves the barriers are honest rather
  than that a frozen plan was reused.
* **handler gating** -- the ``Restart postgresql (handler)`` line exists only on
  the pass-A run whose checkpoints found a changed notifying request, and it runs
  in pass A (its union is ``initialize | configure``), *before* the data plane.
  The converged pass has no handler record at all.

One simulation limit is bridged explicitly (it is a *simulation* limit, not a
library bug): ``initdb`` is a raw ``Shell`` action, and a raw shell has no typed
command seam, so the cluster payload a real ``initdb`` writes (``PG_VERSION``, a
stock ``postgresql.conf``/``pg_hba.conf``, the bootstrap ``postgres`` superuser)
and the ``stat`` gate's flip to exit 0 must be planted the moment the action runs
-- there is no between-deploy gap under ``run_waves``. :class:`PgSimulatedHost`
adds exactly that side effect; the action's *answer* still comes from
``shell_results`` through ``super()._run_shell``, so nothing is faked.
"""

import posixpath
from dataclasses import dataclass
from typing import Any

import pytest
from pydantic import ValidationError

from reemote import run_waves
from reemote.roles import PostgresqlVars, postgresql, postgresql_data
from reemote.roles.postgresql import (
    LOCALE_TASK,
    REDHAT_VARS,
    RESTART_LOCALES_TASK,
    TARGET_FAMILIES,
    UBUNTU_VARS,
    make_conf_transform,
    normalize_privs,
    parse_role_flags,
    render_pg_hba,
    resolve_data,
    resolve_plan,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from tests.simulated_host import SimulatedHost

MAJOR = 9
DATA_DIR = "/var/lib/pgsql/data"
CONF_PATH = posixpath.join(DATA_DIR, "postgresql.conf")
HBA_PATH = posixpath.join(DATA_DIR, "pg_hba.conf")
PG_VERSION_PATH = posixpath.join(DATA_DIR, "PG_VERSION")
PROFILE_PATH = "/etc/profile.d/postgres.sh"
LOG_DIR = posixpath.join(DATA_DIR, "log")
SOCKET_DIR = "/var/run/postgresql"
UNIT = "postgresql.service"

# The exact shells the action transport seam (#16) renders on the *normal* view
# (no privilege.sudo_user, so ``sudo=True`` is a bare ``sudo``): the stat gate is
# elevated root, and initdb embeds its own ``sudo -u postgres`` drop inside that.
STAT_SHELL = f"sudo test -e {PG_VERSION_PATH}"
INITDB_SHELL = f"sudo sudo -u postgres /usr/bin/initdb -D {DATA_DIR}"

CENTOS_DISTRO = {
    "name": "CentOS Stream",
    "family": "RedHat",
    "major": MAJOR,
    "minor": None,
    "release_meta": {},
}

# --- the Ubuntu target (vars/Ubuntu-24.yml) -----------------------------------

UBUNTU_MAJOR = 24
#: ``vars/Ubuntu-24.yml``'s ``__postgresql_version``, which the Debian half
#: interpolates into all three directories -- load-bearing here, unlike on RedHat
#: where nothing reads it.
UBUNTU_VERSION = "16"
UBUNTU_DATA_DIR = f"/var/lib/postgresql/{UBUNTU_VERSION}/main"
UBUNTU_CONFIG_DIR = f"/etc/postgresql/{UBUNTU_VERSION}/main"
UBUNTU_BIN_PATH = f"/usr/lib/postgresql/{UBUNTU_VERSION}/bin"
UBUNTU_CONF_PATH = posixpath.join(UBUNTU_CONFIG_DIR, "postgresql.conf")
UBUNTU_HBA_PATH = posixpath.join(UBUNTU_CONFIG_DIR, "pg_hba.conf")
UBUNTU_PG_VERSION_PATH = posixpath.join(UBUNTU_DATA_DIR, "PG_VERSION")
UBUNTU_LOG_DIR = posixpath.join(UBUNTU_DATA_DIR, "log")
UBUNTU_STAT_SHELL = f"sudo test -e {UBUNTU_PG_VERSION_PATH}"
UBUNTU_INITDB_SHELL = f"sudo sudo -u postgres {UBUNTU_BIN_PATH}/initdb -D {UBUNTU_DATA_DIR}"

UBUNTU_DISTRO = {
    "name": "Ubuntu",
    # Ansible's own family spelling: an ``Ubuntu``-family host reports Debian.
    "family": "Debian",
    "major": UBUNTU_MAJOR,
    "minor": 4,
    "release_meta": {},
}

#: ``server.locale`` reads ``/etc/locale.gen`` *before* its change gate and raises
#: when the definition line is missing, so the Ubuntu host is seeded with a real
#: commented ``en_US.UTF-8`` row -- the shape ``locales`` ships in.
LOCALE_GEN_PATH = "/etc/locale.gen"
LOCALE_GEN_TEXT = "# en_US.UTF-8 UTF-8\n# fr_FR.UTF-8 UTF-8\n"

# A stock initdb postgresql.conf snippet: the two options the role's default
# lineinfile loop manages sit commented-out, the shape the transform's
# "^#?option.+$" regexp replaces (last match wins).
STOCK_CONF = (
    "# -----------------------------\n"
    "# PostgreSQL configuration file\n"
    "# -----------------------------\n"
    "#listen_addresses = 'localhost'\n"
    "#unix_socket_directories = '/tmp'\n"
    "#log_directory = 'log'\n"
    "#logging_collector = off\n"
)
STOCK_HBA = (
    "# PostgreSQL Client Authentication Configuration File\n"
    "local   all             all                                     peer\n"
    "host    all             all             127.0.0.1/32            ident\n"
)

# The bootstrap superuser initdb creates (the pg_roles catalog shape).
BOOTSTRAP_ROLE = {
    "super": True,
    "inherit": True,
    "createrole": True,
    "createdb": True,
    "canlogin": True,
    "replication": True,
    "connlimit": -1,
    "password": None,
    "validuntil": None,
    "bypassrls": True,
    "config": None,
    "oid": 10,
}

SETUP_NAMES = (
    "Ensure PostgreSQL packages are installed.",
    "Ensure PostgreSQL Python libraries are installed.",
)
INITIALIZE_NAMES = (
    "Set PostgreSQL environment variables.",
    "Ensure PostgreSQL data directory exists.",
)
HANDLER_NAME = "Restart postgresql (handler)"
CATALOG_BARRIER = "read pg_roles catalog"


@dataclass(frozen=True)
class Cluster:
    """One target's cluster layout, so the initdb bridge works on both families.

    The two halves of the dispatch differ in the package manager and here and
    nowhere else, so the seeded pre-state, the planted payload and the two action
    shells all follow this table, keyed by host name.
    """

    data_dir: str
    pg_version_path: str
    pg_version: bytes
    conf_path: str
    hba_path: str
    log_dir: str
    stat_shell: str
    initdb_shell: str


CLUSTERS: dict[str, Cluster] = {
    "web1": Cluster(
        data_dir=DATA_DIR,
        pg_version_path=PG_VERSION_PATH,
        pg_version=b"13\n",
        conf_path=CONF_PATH,
        hba_path=HBA_PATH,
        log_dir=LOG_DIR,
        stat_shell=STAT_SHELL,
        initdb_shell=INITDB_SHELL,
    ),
    "ubuntu": Cluster(
        data_dir=UBUNTU_DATA_DIR,
        pg_version_path=UBUNTU_PG_VERSION_PATH,
        pg_version=b"16\n",
        conf_path=UBUNTU_CONF_PATH,
        hba_path=UBUNTU_HBA_PATH,
        log_dir=UBUNTU_LOG_DIR,
        stat_shell=UBUNTU_STAT_SHELL,
        initdb_shell=UBUNTU_INITDB_SHELL,
    ),
}

#: The distribution fact each target answers, again keyed by host name.
DISTROS: dict[str, dict[str, Any]] = {"web1": CENTOS_DISTRO, "ubuntu": UBUNTU_DISTRO}


def make_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A three-host inventory: both target families, plus one off-target host.

    The role variables ride on each target's ``roles`` mapping under
    ``"postgresql"``, written with the model's bare field names, which is what
    ``resolve_vars(PostgresqlVars, "postgresql", inventory)`` binds, so a test
    changes a variable exactly the way an operator does -- on both families at
    once, which is what turns the trees below into the parity proof. With no
    overrides the role defaults apply (no databases/users/privileges). ``alpine``
    carries no role mapping: upstream ships no Alpine path, so the guard's early
    return is the parity answer for it.
    """
    return [
        {
            "host": "web1",
            "family": "RedHat",
            "connection": {
                "address": "192.0.2.10",
                "username": "supervisor",
                "key_path": "~/.ssh/id_ed25519",
            },
            "roles": {"postgresql": dict(overrides)},
        },
        {
            "host": "ubuntu",
            "family": "Ubuntu",
            "connection": {
                "address": "192.0.2.11",
                "username": "admin",
                "key_path": "~/.ssh/id_ed25519",
            },
            "roles": {"postgresql": dict(overrides)},
        },
        {
            "host": "alpine",
            "family": "Alpine",
            "connection": {"address": "192.0.2.12", "username": "admin"},
        },
    ]


def data_overrides() -> dict[str, Any]:
    """The doc's example inventory: one database, one user, one table grant."""
    return {
        "databases": [{"name": "exampledb"}],
        "users": [{"name": "jdoe", "role_attr_flags": "CREATEDB"}],
        "privs": [
            {
                "db": "exampledb",
                "roles": "jdoe",
                "privs": "SELECT,INSERT",
                "type": "table",
                "objs": "accounts",
            }
        ],
    }


def _regular_file(
    host: SimulatedHost,
    path: str,
    data: bytes,
    mode: int,
    *,
    user: str = "root",
    group: str = "root",
) -> None:
    """Seed an existing regular file: content, existence and stat metadata."""
    host.remote_files[path] = data
    host.existing_files.add(path)
    host.file_stats[path] = {
        "user": user,
        "group": group,
        "mode": mode,
        "size": len(data),
    }


def _plant_cluster(host: SimulatedHost, cluster: Cluster) -> None:
    """Plant the files and role a real ``initdb`` writes (postgres-owned, 0600).

    This is the simulation-limit bridge: a raw ``Shell`` action mutates no file
    store, so ``PgSimulatedHost`` calls this the moment ``initdb`` succeeds -- at
    the layout the host's own family uses. It is idempotent -- the caller guards on
    ``PG_VERSION`` already being present.
    """
    _regular_file(
        host,
        cluster.pg_version_path,
        cluster.pg_version,
        600,
        user="postgres",
        group="postgres",
    )
    _regular_file(
        host, cluster.conf_path, STOCK_CONF.encode(), 600, user="postgres", group="postgres"
    )
    _regular_file(
        host, cluster.hba_path, STOCK_HBA.encode(), 600, user="postgres", group="postgres"
    )
    host.directory_stats.setdefault(
        cluster.data_dir, {"mode": 700, "user": "postgres", "group": "postgres"}
    )
    host.existing_files.add(cluster.data_dir)
    host.postgres_roles.setdefault("postgres", dict(BOOTSTRAP_ROLE))


class PgSimulatedHost(SimulatedHost):
    """``SimulatedHost`` with an in-stream ``initdb`` side-effect bridge.

    The action's *answer* still comes from ``shell_results`` through ``super()``;
    this only adds what a real ``initdb`` leaves behind (the cluster payload and
    the ``stat`` gate flipping to exit 0), which no typed command seam models. The
    layout is read from :data:`CLUSTERS`, so the bridge is family-neutral like
    ``initialize.yml`` itself. See the module docstring.
    """

    async def _run_shell(self, shell: str) -> Any:
        result = await super()._run_shell(shell)
        cluster = CLUSTERS.get(self.name)
        if (
            cluster is not None
            and "/initdb " in shell
            and result.exit_status == 0
            and cluster.pg_version_path not in self.remote_files
        ):
            _plant_cluster(self, cluster)
            self.shell_results[cluster.stat_shell]["exit_status"] = 0
        return result


def seed(host: PgSimulatedHost, *, initialized: bool = False) -> None:
    """Pre-state: a stock machine of the host's own family, fresh or initialized.

    Both targets are laid out from :data:`CLUSTERS` and :data:`DISTROS`, so the two
    halves of the dispatch start from the same shape of machine (empty package
    stores, nothing running, no cluster) and differ only where the role does: the
    distribution fact and, on Ubuntu, the ``apt`` store the requests write to and
    the ``/etc/locale.gen`` the ``locale_gen`` loop edits.

    ``initialized`` seeds a cluster that already ran initdb (PG_VERSION present,
    stock conf/hba, the bootstrap postgres role, the stat probe answers exit 0);
    the default fresh host has none of it and the stat probe answers exit 1.
    """
    cluster = CLUSTERS[host.name]
    host.remote_files = {}
    host.existing_files = set()
    host.file_stats = {}
    host.directory_stats = {}
    host.packages = {}
    host.apt_packages = {}
    host.apt_update_stamp = None
    host.services = {}
    host.enabled_services = set()
    host.os_users = {}
    host.linux_distribution = dict(DISTROS[host.name])
    host.fips_enabled = False
    host.postgres_roles = {}
    host.postgres_databases = {}
    host.postgres_privileges = {}
    host.ran_shells = []
    host.shell_results = {
        cluster.stat_shell: {
            "exit_status": 0 if initialized else 1,
            "stdout": "",
            "stderr": "",
        },
        cluster.initdb_shell: {"exit_status": 0, "stdout": "", "stderr": ""},
    }
    if host.name == "ubuntu":
        # setup-Debian.yml's locale target: nothing generated yet, one commented
        # definition row, exactly what ``locale -a`` and /etc/locale.gen answer.
        host.locales = []
        _regular_file(host, LOCALE_GEN_PATH, LOCALE_GEN_TEXT.encode(), 644)
    if initialized:
        _plant_cluster(host, cluster)


def make_hosts(
    inventory: list[dict[str, Any]],
    *,
    initialized: bool = False,
) -> dict[str, PgSimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, both targets seeded.

    Only the two target families are seeded, so the Alpine off-target keeps its
    stock empty stores and an accidental request on it is caught by the
    untouched-store assertions.
    """
    hosts: dict[str, PgSimulatedHost] = {}
    for entry in inventory:
        host = PgSimulatedHost.from_inventory(entry)
        if entry.get("family") in TARGET_FAMILIES:
            seed(host, initialized=initialized)
        hosts[host.name] = host
    return hosts


def _factory(hosts: dict[str, PgSimulatedHost]) -> Any:
    def factory(entry: dict[str, Any]) -> PgSimulatedHost:
        # The *same* host object every pass, so state survives the barriers.
        return hosts[entry["host"]]

    return factory


async def run_pass_a(
    inventory: list[dict[str, Any]],
    hosts: dict[str, PgSimulatedHost],
    *,
    dry: bool = False,
) -> Any:
    """Run :func:`postgresql` (the system half) on the ordinary inventory view."""
    v = resolve_vars(PostgresqlVars, "postgresql", inventory)
    report, _hosts = await run_waves(
        inventory, postgresql(v), host_factory=_factory(hosts), dry=dry
    )
    return report


async def run_pass_b(
    inventory: list[dict[str, Any]],
    hosts: dict[str, PgSimulatedHost],
    *,
    dry: bool = False,
) -> Any:
    """Run :func:`postgresql_data` (the data half) on the postgres-privilege view."""
    v = resolve_vars(PostgresqlVars, "postgresql", inventory)
    pg_inventory = [
        {
            **entry,
            "privilege": {
                **entry.get("privilege", {}),
                "sudo_user": v[entry["host"]].user,
            },
        }
        for entry in inventory
    ]
    report, _hosts = await run_waves(
        pg_inventory, postgresql_data(v), host_factory=_factory(hosts), dry=dry
    )
    return report


async def run_role(
    inventory: list[dict[str, Any]],
    hosts: dict[str, PgSimulatedHost],
    *,
    dry: bool = False,
) -> tuple[Any, Any]:
    """Both passes in order: pass A (system) must run before pass B (data)."""
    report_a = await run_pass_a(inventory, hosts, dry=dry)
    report_b = await run_pass_b(inventory, hosts, dry=dry)
    return report_a, report_b


def changed_entries(report: Any) -> list[Any]:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


def entry_named(report: Any, name: str, host: str = "web1") -> Any:
    """The one log entry with *name* on *host*."""
    return next(
        entry
        for entry in report.merged().log
        if entry.name == name and entry.host == host
    )


def entries_named(report: Any, name: str, host: str = "web1") -> list[Any]:
    """Every log entry with *name* on *host*."""
    return [
        entry
        for entry in report.merged().log
        if entry.name == name and entry.host == host
    ]


def host_records(report: Any, host: str) -> list[Any]:
    """Every record (request step or barrier) attributed to *host*."""
    return [record for record in report.records if record.host == host]


def barriers(report: Any, host: str = "web1") -> list[Any]:
    """The barrier objects *host* parked on, in wave order."""
    return [record.barrier for record in host_records(report, host) if record.barrier]


def waves_of(report: Any, host: str) -> list[int]:
    """The wave numbers *host* has a record in -- the per-family wave count.

    A wave closes only once every host is parked or done, so two target families
    that agree here really did run the same stream, not two similar ones.
    """
    return sorted({record.wave for record in host_records(report, host)})


def request_names(report: Any, host: str) -> list[str]:
    """The planned request names *host* yielded, in step order."""
    return [
        record.planned.request.name
        for record in host_records(report, host)
        if record.planned is not None
    ]


def request_kwargs(report: Any, name: str, host: str = "web1") -> dict:
    """The forwarded keyword arguments of *host*'s one planned request called *name*.

    Both targets emit the same request names -- that is the point of the widening
    -- so the lookup is per host.
    """
    record = next(
        record
        for record in report.records
        if record.host == host
        and record.planned is not None
        and record.planned.request.name == name
    )
    return record.planned.request.kwargs


# --- the first pass really deploys PostgreSQL ---------------------------------


async def test_first_pass_deploys_everything():
    inventory = make_inventory(**data_overrides())
    hosts = make_hosts(inventory)
    report_a, report_b = await run_role(inventory, hosts)
    host = hosts["web1"]

    # Packages (the dnf seam), profile, directories.
    for package in ("postgresql", "postgresql-server", "postgresql-contrib"):
        assert package in host.packages
    assert "python3-psycopg2" in host.packages
    assert host.remote_files[PROFILE_PATH] == (
        b"export PGDATA=/var/lib/pgsql/data\nexport PATH=$PATH:/usr/bin\n"
    )
    assert host.file_stats[PROFILE_PATH]["mode"] == 644
    assert host.directory_stats[DATA_DIR] == {
        "mode": 700,
        "user": "postgres",
        "group": "postgres",
    }
    assert host.directory_stats[LOG_DIR]["mode"] == 700
    assert host.directory_stats[SOCKET_DIR] == {
        "mode": 755,
        "user": "postgres",
        "group": "postgres",
    }

    # initdb ran exactly once, as postgres; the bridge planted the cluster.
    assert host.ran_shells.count(INITDB_SHELL) == 1
    assert STAT_SHELL in host.ran_shells
    assert host.remote_files[PG_VERSION_PATH] == b"13\n"
    assert "postgres" in host.postgres_roles

    # The conf transforms replaced the commented stock lines (last match).
    conf = host.remote_files[CONF_PATH].decode()
    assert "unix_socket_directories = '/var/run/postgresql'\n" in conf
    assert "log_directory = 'log'\n" in conf
    assert "#unix_socket_directories" not in conf
    assert "#log_directory" not in conf
    assert "#listen_addresses = 'localhost'\n" in conf  # untouched
    assert host.file_stats[CONF_PATH]["mode"] == 644

    # pg_hba rendered byte-exactly (the template's extra/trailing spaces).
    v = resolve_vars(PostgresqlVars, "postgresql", inventory)
    plan = resolve_plan(v["web1"], MAJOR, False, "RedHat")
    hba = host.remote_files[HBA_PATH].decode()
    assert hba == plan.hba_content
    assert "local all postgres    peer \n" in hba
    assert host.file_stats[HBA_PATH] == {
        "user": "postgres",
        "group": "postgres",
        "mode": 600,
        "size": len(host.remote_files[HBA_PATH]),
    }

    # Service started and enabled, and the handler restarted (notifying changed).
    assert host.services[UNIT] == "active"
    assert UNIT in host.enabled_services
    assert entry_named(report_a, "Ensure PostgreSQL packages are installed.").changed
    assert entry_named(report_a, "Set PostgreSQL environment variables.").changed
    assert entry_named(report_a, "Configure host based authentication.").changed
    assert entry_named(report_a, HANDLER_NAME).changed

    # The data plane (pass B) created the user, database and grants.
    jdoe = host.postgres_roles["jdoe"]
    assert jdoe["createdb"] is True
    assert jdoe["super"] is False
    assert jdoe["canlogin"] is True
    db = host.postgres_databases["exampledb"]
    assert db["owner"] == "postgres"
    assert db["encoding"] == "UTF8"
    assert db["collate"] == "en_US.UTF-8"
    grants = host.postgres_privileges["exampledb"]
    assert {(e["name"], e["privilege"]) for e in grants} == {
        ("accounts", "SELECT"),
        ("accounts", "INSERT"),
    }
    assert all(e["grantee"] == "jdoe" and e["schema"] == "public" for e in grants)
    assert entry_named(report_b, "Ensure PostgreSQL users are present.").changed
    assert entry_named(report_b, "Ensure PostgreSQL databases are present.").changed


async def test_ubuntu_target_deploys_the_same_stream():
    """The apt half of the dispatch: the same names and waves, the Debian paths.

    Everything the test above claims for ``web1`` holds for ``ubuntu`` too, through
    :func:`~reemote.modules.apt.packages` instead of
    :func:`~reemote.modules.dnf.packages`, at the versioned directories
    ``vars/Ubuntu-24.yml`` interpolates, and with ``variables.yml``'s ``02775``
    socket mode where RedHat 9 pins ``0755``.
    """
    inventory = make_inventory(**data_overrides())
    hosts = make_hosts(inventory)
    report_a, report_b = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    # apt wrote its own store; the dnf seam stayed empty (no cross-family leak).
    for package in ("postgresql", "postgresql-contrib", "libpq-dev"):
        assert package in host.apt_packages
    assert "python3-psycopg2" in host.apt_packages
    assert host.packages == {}

    # setup-Debian.yml's own order (the Python library first), then its locale loop.
    assert request_names(report_a, "ubuntu")[:3] == [
        SETUP_NAMES[1],
        SETUP_NAMES[0],
        LOCALE_TASK,
    ]

    # The versioned paths the Ubuntu table spells out.
    assert host.remote_files[PROFILE_PATH] == (
        f"export PGDATA={UBUNTU_DATA_DIR}\n"
        f"export PATH=$PATH:{UBUNTU_BIN_PATH}\n"
    ).encode()
    assert host.directory_stats[UBUNTU_DATA_DIR] == {
        "mode": 700,
        "user": "postgres",
        "group": "postgres",
    }
    assert host.directory_stats[UBUNTU_LOG_DIR]["mode"] == 700
    assert host.directory_stats[SOCKET_DIR] == {
        "mode": 2775,
        "user": "postgres",
        "group": "postgres",
    }

    # The locale loop ran, and its register gated the restart -- on Ubuntu only.
    assert host.locales == ["en_US.UTF-8"]
    assert host.remote_files[LOCALE_GEN_PATH] == (
        b"en_US.UTF-8 UTF-8\n# fr_FR.UTF-8 UTF-8\n"
    )
    assert entry_named(report_a, LOCALE_TASK, "ubuntu").changed
    assert entry_named(report_a, RESTART_LOCALES_TASK, "ubuntu")
    assert entries_named(report_a, RESTART_LOCALES_TASK, "web1") == []

    # initdb ran once at the Debian path; conf/hba live under /etc/postgresql.
    assert host.ran_shells.count(UBUNTU_INITDB_SHELL) == 1
    assert host.remote_files[UBUNTU_PG_VERSION_PATH] == b"16\n"
    assert "unix_socket_directories = '/var/run/postgresql'\n" in (
        host.remote_files[UBUNTU_CONF_PATH].decode()
    )
    v = resolve_vars(PostgresqlVars, "postgresql", inventory)
    plan = resolve_plan(v["ubuntu"], UBUNTU_MAJOR, False, "Ubuntu")
    assert host.remote_files[UBUNTU_HBA_PATH].decode() == plan.hba_content
    assert plan.daemon == "postgresql"  # every vars/Ubuntu-*.yml keeps the plain unit

    # Service, handler and the family-neutral data plane all reached this host.
    assert host.services[UNIT] == "active"
    assert UNIT in host.enabled_services
    assert entry_named(report_a, HANDLER_NAME, "ubuntu").changed
    assert "jdoe" in host.postgres_roles
    assert "exampledb" in host.postgres_databases
    assert entry_named(
        report_b, "Ensure PostgreSQL databases are present.", "ubuntu"
    ).changed

    # Seven waves for each family, so the second target added no wave to either.
    assert waves_of(report_a, "ubuntu") == waves_of(report_a, "web1") == list(range(7))

    second_a, second_b = await run_role(inventory, hosts)
    assert waves_of(second_a, "ubuntu") == waves_of(second_a, "web1") == list(range(6))
    # The converged locale request is a no-op, so the restart is not even planned.
    assert not entry_named(second_a, LOCALE_TASK, "ubuntu").changed
    assert entries_named(second_a, RESTART_LOCALES_TASK, "ubuntu") == []
    assert host.locales == ["en_US.UTF-8"]
    assert host.ran_shells.count(UBUNTU_INITDB_SHELL) == 1
    assert changed_entries(second_b) == []


# --- the two-pass architecture ------------------------------------------------


async def test_the_role_is_two_passes_on_two_views():
    """Pass A parks on six barriers (fresh), pass B on the single catalog gate.

    The barrier sequence is the proof of the split: the distribution and FIPS
    reads, the two checkpoints, and the stat/initdb actions all live in pass A on
    the root view; pass B's only barrier is the ``PostgresqlRoles`` catalog read,
    which is a reachability gate that must run *after* pass A has the service
    listening.
    """
    inventory = make_inventory(**data_overrides())
    hosts = make_hosts(inventory)
    report_a, report_b = await run_role(inventory, hosts)

    assert [type(b).__name__ for b in barriers(report_a)] == [
        "FactRequest",  # LinuxDistribution
        "FactRequest",  # FipsEnabled
        "CheckpointRequest",  # initialize done
        "ActionRequest",  # stat PG_VERSION
        "ActionRequest",  # initdb (fresh only)
        "CheckpointRequest",  # configure done
    ]
    assert [type(b).__name__ for b in barriers(report_b)] == ["FactRequest"]
    # The catalog gate is pass B's first barrier, and it ran on the postgres view.
    catalog = barriers(report_b)[0]
    assert catalog.name == CATALOG_BARRIER
    # The Ubuntu target parks on the same barriers in the same order: its extra
    # locale request rides the setup wave instead of adding one of its own.
    assert [type(b).__name__ for b in barriers(report_a, "ubuntu")] == [
        type(b).__name__ for b in barriers(report_a)
    ]
    assert [type(b).__name__ for b in barriers(report_b, "ubuntu")] == ["FactRequest"]


async def test_the_handler_runs_in_pass_a_before_the_data_plane():
    """The notification union is ``initialize | configure``, both in pass A.

    So the handler fires in pass A -- before pass B touches users and databases --
    where the two-pass example ran it last. No data request notifies, so the
    reordering is safe, and the handler line appears in the pass-A log only.
    """
    inventory = make_inventory(**data_overrides())
    hosts = make_hosts(inventory)
    report_a, report_b = await run_role(inventory, hosts)

    assert entries_named(report_a, HANDLER_NAME)
    assert entries_named(report_a, HANDLER_NAME, "ubuntu")
    assert not entries_named(report_b, HANDLER_NAME)
    assert "initialize done → 2 hosts notified" in report_a.tree(show_commands=True)
    assert "configure done → 2 hosts notified" in report_a.tree(show_commands=True)


async def test_off_target_host_emits_nothing_in_either_pass():
    """The family guard is the body's opening ``if``, not a ``when`` on each op.

    Alpine is the off-target: upstream ships no Alpine path at all (its ``meta``
    lists ArchLinux, Fedora, Ubuntu and Debian), so silence here is parity, and the
    untouched stores prove no request leaked onto it either.
    """
    inventory = make_inventory(**data_overrides())
    hosts = make_hosts(inventory)
    report_a, report_b = await run_role(inventory, hosts)

    skipped = hosts["alpine"]
    assert host_records(report_a, "alpine") == []
    assert host_records(report_b, "alpine") == []
    assert [e for e in report_a.merged().log if e.host == "alpine"] == []
    assert [e for e in report_b.merged().log if e.host == "alpine"] == []
    assert skipped.remote_files == {}
    assert skipped.packages == {}
    assert skipped.apt_packages == {}
    assert skipped.locales == []
    assert skipped.postgres_roles == {}
    assert skipped.ran_shells == []
    assert "alpine" not in report_a.tree(show_commands=True)


# --- convergence --------------------------------------------------------------


async def test_second_pass_changes_nothing():
    inventory = make_inventory(**data_overrides())
    hosts = make_hosts(inventory)
    first_a, first_b = await run_role(inventory, hosts)
    assert changed_entries(first_a), "pass A must actually deploy something"
    assert changed_entries(first_b), "pass B must actually deploy something"
    host = hosts["web1"]

    second_a, second_b = await run_role(inventory, hosts)
    assert changed_entries(second_a) == []
    assert changed_entries(second_b) == []
    # initdb ran once total; the stat probe ran once per pass-A run.
    assert host.ran_shells.count(INITDB_SHELL) == 1
    assert host.ran_shells.count(STAT_SHELL) == 2
    assert hosts["ubuntu"].ran_shells.count(UBUNTU_INITDB_SHELL) == 1
    assert hosts["ubuntu"].ran_shells.count(UBUNTU_STAT_SHELL) == 2
    # The converged pass A has no initdb barrier and no handler record.
    assert [type(b).__name__ for b in barriers(second_a)] == [
        "FactRequest",
        "FactRequest",
        "CheckpointRequest",
        "ActionRequest",  # stat only
        "CheckpointRequest",
    ]
    assert [type(b).__name__ for b in barriers(second_a, "ubuntu")] == [
        type(b).__name__ for b in barriers(second_a)
    ]
    assert not entries_named(second_a, HANDLER_NAME)
    assert "configure done → 0 hosts notified" in second_a.tree(show_commands=True)


async def test_preinitialized_cluster_skips_initdb():
    inventory = make_inventory(**data_overrides())
    hosts = make_hosts(inventory, initialized=True)
    report_a, _ = await run_role(inventory, hosts)
    host = hosts["web1"]
    ubuntu = hosts["ubuntu"]

    assert INITDB_SHELL not in host.ran_shells
    assert STAT_SHELL in host.ran_shells
    assert UBUNTU_INITDB_SHELL not in ubuntu.ran_shells
    assert UBUNTU_STAT_SHELL in ubuntu.ran_shells
    # The configure stage still reconciles the stock conf/hba, on each layout.
    assert entry_named(report_a, "Configure host based authentication.").changed
    assert "unix_socket_directories = '/var/run/postgresql'\n" in (
        host.remote_files[CONF_PATH].decode()
    )
    assert entry_named(
        report_a, "Configure host based authentication.", "ubuntu"
    ).changed
    assert "unix_socket_directories = '/var/run/postgresql'\n" in (
        ubuntu.remote_files[UBUNTU_CONF_PATH].decode()
    )

    second_a, second_b = await run_role(inventory, hosts)
    assert changed_entries(second_a) == []
    assert changed_entries(second_b) == []
    assert INITDB_SHELL not in host.ran_shells
    assert UBUNTU_INITDB_SHELL not in ubuntu.ran_shells


async def test_dry_preview_mutates_nothing():
    """``dry`` is a one-wave preview: pass A parks on its very first barrier.

    The role's first item is the ``LinuxDistribution`` fact, so the dry pass plans
    no request, gathers nothing and applies nothing; pass B parks on the catalog
    gate. The stat gate does not even run -- a dry pass never runs a barrier.
    """
    inventory = make_inventory(**data_overrides())
    hosts = make_hosts(inventory)
    host = hosts["web1"]
    ubuntu = hosts["ubuntu"]

    report_a, report_b = await run_role(inventory, hosts, dry=True)

    assert report_a.merged().log == []
    assert report_b.merged().log == []
    assert host.ran_shells == []
    assert host.remote_files == {}
    assert host.packages == {}
    assert host.postgres_roles == {}
    # The apt half plans the same stream, so it too applies nothing at all.
    assert ubuntu.ran_shells == []
    assert ubuntu.apt_packages == {}
    assert ubuntu.locales == []
    assert ubuntu.remote_files == {LOCALE_GEN_PATH: LOCALE_GEN_TEXT.encode()}
    assert "unknown until run" in report_a.tree(show_commands=True)


# --- the FIPS auth-method ternary (#30) ---------------------------------------


async def test_fips_enabled_selects_scram():
    """The FIPS gather is family-neutral, so both halves render the same way."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    hosts["web1"].fips_enabled = True
    hosts["ubuntu"].fips_enabled = True
    await run_role(inventory, hosts)

    assert "scram-sha-256" in hosts["web1"].remote_files[HBA_PATH].decode()
    assert "scram-sha-256" in hosts["ubuntu"].remote_files[UBUNTU_HBA_PATH].decode()


# --- fail-fast gates ----------------------------------------------------------


async def test_unsupported_major_fails_fast():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    hosts["web1"].linux_distribution = {**CENTOS_DISTRO, "major": 6}
    with pytest.raises(ValueError, match="no RedHat vars pinned"):
        await run_pass_a(inventory, hosts)
    assert hosts["web1"].ran_shells == []


async def test_unsupported_ubuntu_major_fails_fast():
    """The Ubuntu table is its own gate: 14 is a RedHat major here, not one."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    hosts["ubuntu"].linux_distribution = {**UBUNTU_DISTRO, "major": 14}
    with pytest.raises(ValueError, match="no Ubuntu vars pinned"):
        await run_pass_a(inventory, hosts)
    assert hosts["ubuntu"].ran_shells == []
    assert hosts["ubuntu"].apt_packages == {}


async def test_fedora_is_rejected():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    hosts["web1"].linux_distribution = {**CENTOS_DISTRO, "name": "Fedora"}
    with pytest.raises(ValueError, match="excludes Fedora and Amazon"):
        await run_pass_a(inventory, hosts)


async def test_debian_is_rejected():
    """An ``Ubuntu``-family host reporting Debian raises rather than guesses.

    ``vars/Debian-*.yml`` selects a ``postgresql@<version>-main`` unit and is out of
    scope, so the Debian half of the family must not be served the Ubuntu table.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    hosts["ubuntu"].linux_distribution = {
        **UBUNTU_DISTRO,
        "name": "Debian",
        "major": 12,
    }
    with pytest.raises(ValueError, match="half of the Debian dispatch"):
        await run_pass_a(inventory, hosts)
    assert hosts["ubuntu"].apt_packages == {}


# --- #45: partial role_attr_flags reconciliation ------------------------------


async def test_unlisted_flags_survive_reconcile():
    """An existing SUPERUSER jdoe; the item lists only CREATEDB.

    ``postgresql.role``'s tri-state options reconcile ONLY the listed flag (#45),
    so the superuser bit survives with no frozen-catalog fill.
    """
    superuser_jdoe = {
        **BOOTSTRAP_ROLE,
        "super": True,
        "createdb": False,
        "createrole": False,
        "replication": False,
        "bypassrls": False,
        "oid": 16384,
    }
    inventory = make_inventory(
        users=[{"name": "jdoe", "role_attr_flags": "CREATEDB"}]
    )
    hosts = make_hosts(inventory, initialized=True)
    hosts["web1"].postgres_roles["jdoe"] = dict(superuser_jdoe)
    _, report_b = await run_role(inventory, hosts)
    jdoe = hosts["web1"].postgres_roles["jdoe"]

    assert jdoe["super"] is True  # the unlisted flag survived
    assert jdoe["createdb"] is True  # the listed flag applied
    assert jdoe["bypassrls"] is False  # unlisted bypassrls left alone (#31)
    # The create pass is presence-only on the existing role: a no-op.
    assert not entry_named(report_b, "Ensure PostgreSQL users are present.").changed
    assert entry_named(report_b, "Ensure PostgreSQL users are configured correctly.").changed

    _, second_b = await run_role(inventory, hosts)
    assert changed_entries(second_b) == []
    assert hosts["web1"].postgres_roles["jdoe"]["super"] is True


async def test_absent_user_is_dropped_and_converges():
    inventory = make_inventory(users=[{"name": "jdoe", "state": "absent"}])
    hosts = make_hosts(inventory, initialized=True)
    hosts["web1"].postgres_roles["jdoe"] = {**BOOTSTRAP_ROLE, "oid": 16384}
    _, report_b = await run_role(inventory, hosts)

    assert "jdoe" not in hosts["web1"].postgres_roles
    assert entry_named(report_b, "Ensure PostgreSQL users are configured correctly.").changed
    # Not created first (the deviation from the role's create-then-drop loop).
    assert entries_named(report_b, "Ensure PostgreSQL users are present.") == []

    _, second_b = await run_role(inventory, hosts)
    assert changed_entries(second_b) == []


# --- privileges: ALL_IN_SCHEMA and the empty-schema boundary ------------------


async def test_all_in_schema_grant_converges():
    prior = {
        "object_type": "table",
        "schema": "public",
        "name": "accounts",
        "grantee": "jdoe",
        "privilege": "SELECT",
        "grantable": False,
    }
    inventory = make_inventory(
        users=[{"name": "jdoe"}],
        privs=[
            {
                "db": "exampledb",
                "roles": "jdoe",
                "privs": "UPDATE",
                "type": "table",
                "objs": "ALL_IN_SCHEMA",
            }
        ],
    )
    hosts = make_hosts(inventory, initialized=True)
    hosts["web1"].postgres_privileges["exampledb"] = [dict(prior)]
    _, report_b = await run_role(inventory, hosts)

    grants = hosts["web1"].postgres_privileges["exampledb"]
    assert ("accounts", "UPDATE") in {(e["name"], e["privilege"]) for e in grants}
    assert entry_named(
        report_b, "Ensure PostgreSQL users privileges are configured correctly."
    ).changed

    _, second_b = await run_role(inventory, hosts)
    assert changed_entries(second_b) == []


async def test_all_in_schema_empty_schema_is_noop():
    inventory = make_inventory(
        users=[{"name": "jdoe"}],
        privs=[
            {
                "db": "exampledb",
                "roles": "jdoe",
                "privs": "ALL",
                "type": "table",
                "objs": "ALL_IN_SCHEMA",
            }
        ],
    )
    hosts = make_hosts(inventory, initialized=True)
    _, report_b = await run_role(inventory, hosts)

    entry = entry_named(
        report_b, "Ensure PostgreSQL users privileges are configured correctly."
    )
    assert not entry.changed
    assert "no tables in schema public to manage" in entry.reason
    assert hosts["web1"].postgres_privileges.get("exampledb", []) == []


# --- the variables ------------------------------------------------------------


async def test_packages_variable_reaches_the_install_request():
    inventory = make_inventory(packages=["postgresql", "postgresql-libs"])
    hosts = make_hosts(inventory)
    report_a = await run_pass_a(inventory, hosts)

    assert request_kwargs(report_a, SETUP_NAMES[0])["packages"] == (
        "postgresql",
        "postgresql-libs",
    )
    # One variable, two package managers: the same override reaches the apt half.
    assert request_kwargs(report_a, SETUP_NAMES[0], "ubuntu")["packages"] == (
        "postgresql",
        "postgresql-libs",
    )


async def test_python_library_variable_reaches_the_right_package_manager():
    """``postgresql_python_library`` is the one setup task each half orders first."""
    inventory = make_inventory(python_library="python3-psycopg3")
    hosts = make_hosts(inventory)
    report_a = await run_pass_a(inventory, hosts)

    assert request_kwargs(report_a, SETUP_NAMES[1])["packages"] == ("python3-psycopg3",)
    assert request_kwargs(report_a, SETUP_NAMES[1], "ubuntu")["packages"] == (
        "python3-psycopg3",
    )
    # The molecule index refresh is folded into Ubuntu's first apt request only.
    assert request_kwargs(report_a, SETUP_NAMES[1], "ubuntu")["cache_valid_time"] == 600
    assert "cache_valid_time" not in request_kwargs(report_a, SETUP_NAMES[1])


async def test_service_state_and_enabled_reach_the_service_task():
    inventory = make_inventory(
        service_state="stopped", service_enabled=False
    )
    hosts = make_hosts(inventory)
    report_a = await run_pass_a(inventory, hosts)

    kwargs = request_kwargs(
        report_a, "Ensure PostgreSQL is started and enabled on boot."
    )
    assert kwargs["running"] is False
    assert kwargs["enabled"] is False
    assert kwargs["service"] == "postgresql"
    # The Ubuntu half keeps the plain unit too -- vars/Debian-* would not.
    assert request_kwargs(
        report_a, "Ensure PostgreSQL is started and enabled on boot.", "ubuntu"
    )["service"] == "postgresql"


# --- the pure half, unit-tested directly --------------------------------------


def test_conf_transform_is_a_fixpoint():
    transform = make_conf_transform("log_directory", "log")
    once = transform(STOCK_CONF)
    assert transform(once) == once
    assert "log_directory = 'log'\n" in once
    absent = make_conf_transform("log_directory", "log", present=False)
    assert "log_directory" not in absent(once)
    assert absent(absent(once)) == absent(once)
    assert absent("#listen_addresses = 'localhost'\n") == "#listen_addresses = 'localhost'\n"
    assert transform(None) == "log_directory = 'log'\n"


def test_conf_transform_replaces_last_match():
    text = "log_directory = 'old'\n#log_directory = 'commented'\n"
    out = make_conf_transform("log_directory", "log")(text)
    assert out == "log_directory = 'old'\nlog_directory = 'log'\n"


def test_parse_role_flags():
    assert parse_role_flags("CREATEDB, NOLOGIN") == (
        ("createdb", True),
        ("login", False),
    )
    assert parse_role_flags(None) is None
    assert parse_role_flags("") == ()
    assert parse_role_flags(["BYPASSRLS"]) == (("bypassrls", True),)
    with pytest.raises(ValueError, match="contradictory"):
        parse_role_flags("LOGIN,NOLOGIN")
    with pytest.raises(ValueError, match="unknown role_attr_flags"):
        parse_role_flags("WAT")
    with pytest.raises(TypeError):
        parse_role_flags(42)


def test_resolve_plan_defaults_and_fips():
    v = resolve_vars(PostgresqlVars, "postgresql", make_inventory())["web1"]
    plan = resolve_plan(v, MAJOR, False, "RedHat")
    # auth_method is folded into the rendered hba content, not a plan field.
    assert plan.version == REDHAT_VARS[MAJOR]["version"]
    assert plan.enable_repos is None
    assert plan.log_dir == LOG_DIR
    assert plan.packages == ("postgresql", "postgresql-server", "postgresql-contrib")
    # setup-RedHat.yml has no locale task, so the loop is empty on this half.
    assert plan.locales == ()
    assert "md5" in (plan.hba_content or "")
    fips = resolve_plan(v, MAJOR, True, "RedHat")
    assert "scram-sha-256" in (fips.hba_content or "")
    el10 = resolve_plan(v, 10, False, "RedHat")
    assert el10.version == REDHAT_VARS[10]["version"]


def test_resolve_plan_ubuntu_table():
    """The Debian half: versioned directories, the plain unit, the locale loop."""
    v = resolve_vars(
        PostgresqlVars, "postgresql", make_inventory(enablerepo="crb, extras")
    )["ubuntu"]
    plan = resolve_plan(v, UBUNTU_MAJOR, False, "Ubuntu")
    assert plan.family == "Ubuntu"
    assert plan.version == UBUNTU_VARS[UBUNTU_MAJOR]["version"]
    assert plan.data_dir == UBUNTU_DATA_DIR
    assert plan.conf_path == UBUNTU_CONF_PATH
    assert plan.hba_path == UBUNTU_HBA_PATH
    assert plan.daemon == "postgresql"
    assert plan.packages == ("postgresql", "postgresql-contrib", "libpq-dev")
    # No Ubuntu file pins the socket mode, so variables.yml's 02775 stands.
    assert plan.socket_mode == "02775"
    assert plan.initdb_command == f"{UBUNTU_BIN_PATH}/initdb -D {UBUNTU_DATA_DIR}"
    assert plan.profile_content == (
        f"export PGDATA={UBUNTU_DATA_DIR}\nexport PATH=$PATH:{UBUNTU_BIN_PATH}\n"
    )
    assert plan.locales == ("en_US.UTF-8",)
    # defaults/main.yml labels enablerepo "RHEL/CentOS only": set, it stays inert.
    assert plan.enable_repos is None
    # The tables are independent gates: 14 is an Ubuntu major, not a RedHat one.
    with pytest.raises(ValueError, match="no RedHat vars pinned for major version 14"):
        resolve_plan(v, 14, False, "RedHat")
    with pytest.raises(ValueError, match="not a target family"):
        resolve_plan(v, MAJOR, False, "Alpine")


def test_resolve_plan_enablerepo_and_absolute_log_dir():
    v = resolve_vars(
        PostgresqlVars,
        "postgresql",
        make_inventory(
            enablerepo="crb, extras",
            global_config_options=[
                {"option": "log_directory", "value": "/var/log/pgsql"}
            ],
        ),
    )["web1"]
    plan = resolve_plan(v, MAJOR, False, "RedHat")
    assert plan.enable_repos == ("crb", "extras")
    assert plan.log_dir == "/var/log/pgsql"


def test_normalize_privs_exotic_type_cites_29():
    v = resolve_vars(
        PostgresqlVars,
        "postgresql",
        make_inventory(
            privs=[
                {"db": "exampledb", "roles": "jdoe", "privs": "ALL", "type": "language"}
            ]
        ),
    )["web1"]
    with pytest.raises(ValueError, match="#29"):
        normalize_privs(v)


def test_normalize_privs_mappings():
    v = resolve_vars(
        PostgresqlVars,
        "postgresql",
        make_inventory(
            privs=[
                {
                    "db": "exampledb",
                    "roles": "jdoe",
                    "privs": "ALL",
                    "type": "function",
                    "objs": "f(int:text)",
                },
                {"db": "exampledb", "roles": "jdoe", "privs": "CONNECT", "type": "database"},
            ]
        ),
    )["web1"]
    func, db = normalize_privs(v)
    assert func["objects"] == ("public.f(int,text)",)
    assert db["objects"] == ("exampledb",)


def test_render_pg_hba_byte_exact():
    entries = [
        {"type": "local", "database": "all", "user": "postgres", "auth_method": "peer"}
    ]
    out = render_pg_hba(entries)
    assert out.startswith("# Ansible managed\n")
    assert "local all postgres    peer \n" in out


def test_resolve_data_normalizes_users_and_databases():
    v = resolve_vars(
        PostgresqlVars, "postgresql", make_inventory(**data_overrides())
    )["web1"]
    data = resolve_data(v)
    assert data.pg_user == "postgres"
    assert data.socket_dirs == ("/var/run/postgresql",)
    (user,) = data.users
    assert user["name"] == "jdoe"
    assert user["flags"] == (("createdb", True),)
    (database,) = data.databases
    assert database["encoding"] == "UTF8"
    assert database["template"] == "template0"


def test_duplicate_user_fails_fast():
    v = resolve_vars(
        PostgresqlVars,
        "postgresql",
        make_inventory(users=[{"name": "jdoe"}, {"name": "jdoe"}]),
    )["web1"]
    with pytest.raises(ValueError, match="duplicate postgresql_users name"):
        resolve_data(v)


# --- the variables model ------------------------------------------------------


def test_vars_are_frozen_and_reject_unknown_fields():
    v = PostgresqlVars()
    with pytest.raises(ValidationError):
        v.user = "pg"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        # The prefixed inventory spelling is not a field name.
        PostgresqlVars(postgresql_user="pg")


def test_socket_dirs_accepts_a_bare_string_and_requires_absolute():
    assert PostgresqlVars(unix_socket_directories="/var/run/pg").unix_socket_directories == (
        "/var/run/pg",
    )
    with pytest.raises(ValueError, match="absolute path"):
        PostgresqlVars(unix_socket_directories=["relative/dir"])
    with pytest.raises(ValueError, match="non-empty"):
        PostgresqlVars(unix_socket_directories=[])


def test_vars_reject_bad_enum_values():
    with pytest.raises(ValidationError, match="restarted_state"):
        PostgresqlVars(restarted_state="rebooted")
    with pytest.raises(ValidationError, match="service_state"):
        PostgresqlVars(service_state="restarted")
    with pytest.raises(ValidationError, match="auth_method"):
        PostgresqlVars(auth_method="password")


def test_inventory_binds_the_prefixed_variables():
    v = resolve_vars(
        PostgresqlVars, "postgresql", make_inventory(user="pg")
    )
    assert v["web1"].user == "pg"
    # Both targets carry the same mapping, so one operator edit moves both families.
    assert v["ubuntu"].user == "pg"
    # The off-target has no postgresql_ keys at all: nothing bound, just defaults.
    assert v["alpine"] == PostgresqlVars()


def test_typoed_role_variable_is_reported_not_ignored():
    inventory = make_inventory(usr="pg")
    with pytest.raises(RoleVarsError, match="usr"):
        resolve_vars(PostgresqlVars, "postgresql", inventory)


# --- the wave tree (design doc section 7.2) -----------------------------------

# Pinned from a real simulated run (``pytest tests/roles/test_postgresql.py -k
# snapshot`` prints the diff against them). The install spool
# directories are content-addressed, so the hashes are stable. Pass A parks on
# six barriers (two facts, two checkpoints, the stat gate and initdb); pass B on
# the one catalog fact. The converged pass A drops the initdb wave, Ubuntu's
# locale restart and the handler line, which is the preview ``dry`` deliberately
# refuses to fake.
#
# The two targets interleave inside every wave, which is the wave engine's
# lockstep, not a coincidence: RedHat's first request is the package install while
# Ubuntu's is the Python library, and Ubuntu carries one extra request in the
# setup wave (the locale) and one in the stat wave (the gated restart).

PASS_A_FIRST_TREE = """(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'CentOS Stream', 'family': 'RedHat', 'major': 9, 'minor': None, 'release_meta': {}}
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 4, 'release_meta': {}}
  wave 1
    barrier: FipsEnabled → False
    barrier: FipsEnabled → False
  wave 2
    web1: Ensure PostgreSQL packages are installed. [changed: 3 package(s) to install]
        $ sudo dnf install -y --exclude=python-unversioned-command postgresql postgresql-server postgresql-contrib
    ubuntu: Ensure PostgreSQL Python libraries are installed. [changed: apt update; 1 package(s) to install]
        $ sudo apt-get update
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install python3-psycopg2
    web1: Ensure PostgreSQL Python libraries are installed. [changed: 1 package(s) to install]
        $ sudo dnf install -y python3-psycopg2
    ubuntu: Ensure PostgreSQL packages are installed. [changed: 3 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install postgresql postgresql-contrib libpq-dev
    web1: Set PostgreSQL environment variables. [changed: content /etc/profile.d/postgres.sh is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-1e2908dc13b91103/content
        $ sudo sh -c 'mkdir -p /etc/profile.d && cp /tmp/reemote-install-1e2908dc13b91103/content /etc/profile.d/postgres.sh && chmod 644 /etc/profile.d/postgres.sh && rm -rf /tmp/reemote-install-1e2908dc13b91103'
    ubuntu: Ensure all configured locales are present. [changed: will enable en_US.UTF-8 in /etc/locale.gen; will regenerate the installed locales with locale-gen]
        $ scp <locale.gen> -> /tmp/reemote-server-locale-a2f4bb50cb6f54fe/locale
        $ sudo sh -c 'mkdir -p /etc && cp /tmp/reemote-server-locale-a2f4bb50cb6f54fe/locale /etc/locale.gen && chmod 0644 /etc/locale.gen && rm -rf /tmp/reemote-server-locale-a2f4bb50cb6f54fe'
        $ sudo locale-gen
    web1: Ensure PostgreSQL data directory exists. [changed: /var/lib/pgsql/data missing, will create]
        $ sudo mkdir -p /var/lib/pgsql/data
        $ sudo chmod 700 /var/lib/pgsql/data
        $ sudo chown postgres:postgres /var/lib/pgsql/data
    ubuntu: Set PostgreSQL environment variables. [changed: content /etc/profile.d/postgres.sh is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-1e2908dc13b91103/content
        $ sudo sh -c 'mkdir -p /etc/profile.d && cp /tmp/reemote-install-1e2908dc13b91103/content /etc/profile.d/postgres.sh && chmod 644 /etc/profile.d/postgres.sh && rm -rf /tmp/reemote-install-1e2908dc13b91103'
    ubuntu: Ensure PostgreSQL data directory exists. [changed: /var/lib/postgresql/16/main missing, will create]
        $ sudo mkdir -p /var/lib/postgresql/16/main
        $ sudo chmod 700 /var/lib/postgresql/16/main
        $ sudo chown postgres:postgres /var/lib/postgresql/16/main
    barrier: initialize done → 2 hosts notified
    barrier: initialize done → 2 hosts notified
  wave 3
    ubuntu: Force-restart PostgreSQL after new locales are generated. [changed: postgresql.service not running (None), will start]
        $ sudo systemctl start postgresql.service
    barrier: stat PG_VERSION → {'exit_status': 1, 'stdout': '', 'stderr': ''}
    barrier: stat PG_VERSION → {'exit_status': 1, 'stdout': '', 'stderr': ''}
  wave 4
    barrier: initdb → {'exit_status': 0, 'stdout': '', 'stderr': ''}
    barrier: initdb → {'exit_status': 0, 'stdout': '', 'stderr': ''}
  wave 5
    web1: Ensure PostgreSQL log directory exists. [changed: /var/lib/pgsql/data/log missing, will create]
        $ sudo mkdir -p /var/lib/pgsql/data/log
        $ sudo chmod 700 /var/lib/pgsql/data/log
        $ sudo chown postgres:postgres /var/lib/pgsql/data/log
    ubuntu: Ensure PostgreSQL log directory exists. [changed: /var/lib/postgresql/16/main/log missing, will create]
        $ sudo mkdir -p /var/lib/postgresql/16/main/log
        $ sudo chmod 700 /var/lib/postgresql/16/main/log
        $ sudo chown postgres:postgres /var/lib/postgresql/16/main/log
    web1: Configure global settings. [changed: content /var/lib/pgsql/data/postgresql.conf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-e8bbcade32f985fa/content
        $ sudo sh -c 'mkdir -p /var/lib/pgsql/data && cp /tmp/reemote-install-e8bbcade32f985fa/content /var/lib/pgsql/data/postgresql.conf && chmod 644 /var/lib/pgsql/data/postgresql.conf && rm -rf /tmp/reemote-install-e8bbcade32f985fa'
    ubuntu: Configure global settings. [changed: content /etc/postgresql/16/main/postgresql.conf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-cd477df6b1c5aed9/content
        $ sudo sh -c 'mkdir -p /etc/postgresql/16/main && cp /tmp/reemote-install-cd477df6b1c5aed9/content /etc/postgresql/16/main/postgresql.conf && chmod 644 /etc/postgresql/16/main/postgresql.conf && rm -rf /tmp/reemote-install-cd477df6b1c5aed9'
    web1: Configure global settings. [changed: content /var/lib/pgsql/data/postgresql.conf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-e8bbcade32f985fa/content
        $ sudo sh -c 'mkdir -p /var/lib/pgsql/data && cp /tmp/reemote-install-e8bbcade32f985fa/content /var/lib/pgsql/data/postgresql.conf && chmod 644 /var/lib/pgsql/data/postgresql.conf && rm -rf /tmp/reemote-install-e8bbcade32f985fa'
    ubuntu: Configure global settings. [changed: content /etc/postgresql/16/main/postgresql.conf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-cd477df6b1c5aed9/content
        $ sudo sh -c 'mkdir -p /etc/postgresql/16/main && cp /tmp/reemote-install-cd477df6b1c5aed9/content /etc/postgresql/16/main/postgresql.conf && chmod 644 /etc/postgresql/16/main/postgresql.conf && rm -rf /tmp/reemote-install-cd477df6b1c5aed9'
    web1: Configure host based authentication. [changed: content /var/lib/pgsql/data/pg_hba.conf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-efb8487d6cac7f7b/content
        $ sudo sh -c 'mkdir -p /var/lib/pgsql/data && cp /tmp/reemote-install-efb8487d6cac7f7b/content /var/lib/pgsql/data/pg_hba.conf && chown postgres:postgres /var/lib/pgsql/data/pg_hba.conf && chmod 600 /var/lib/pgsql/data/pg_hba.conf && rm -rf /tmp/reemote-install-efb8487d6cac7f7b'
    ubuntu: Configure host based authentication. [changed: content /etc/postgresql/16/main/pg_hba.conf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-83f93d5317e1550d/content
        $ sudo sh -c 'mkdir -p /etc/postgresql/16/main && cp /tmp/reemote-install-83f93d5317e1550d/content /etc/postgresql/16/main/pg_hba.conf && chown postgres:postgres /etc/postgresql/16/main/pg_hba.conf && chmod 600 /etc/postgresql/16/main/pg_hba.conf && rm -rf /tmp/reemote-install-83f93d5317e1550d'
    web1: Ensure PostgreSQL unix socket dirs exist. [changed: /var/run/postgresql missing, will create]
        $ sudo mkdir -p /var/run/postgresql
        $ sudo chmod 755 /var/run/postgresql
        $ sudo chown postgres:postgres /var/run/postgresql
    ubuntu: Ensure PostgreSQL unix socket dirs exist. [changed: /var/run/postgresql missing, will create]
        $ sudo mkdir -p /var/run/postgresql
        $ sudo chmod 2775 /var/run/postgresql
        $ sudo chown postgres:postgres /var/run/postgresql
    barrier: configure done → 2 hosts notified
    barrier: configure done → 2 hosts notified
  wave 6
    web1: Ensure PostgreSQL is started and enabled on boot. [changed: postgresql.service not running (None), will start; postgresql.service not enabled, will enable]
        $ sudo systemctl start postgresql.service
        $ sudo systemctl enable postgresql.service
    ubuntu: Ensure PostgreSQL is started and enabled on boot. [changed: postgresql.service already running; postgresql.service not enabled, will enable]
        $ sudo systemctl enable postgresql.service
    web1: Restart postgresql (handler) [changed: postgresql.service already running; postgresql.service will restart (stop, sleep 5s, start)]
        $ sudo systemctl stop postgresql.service
        $ sudo sleep 5
        $ sudo systemctl start postgresql.service
    ubuntu: Restart postgresql (handler) [changed: postgresql.service already running; postgresql.service will restart (stop, sleep 5s, start)]
        $ sudo systemctl stop postgresql.service
        $ sudo sleep 5
        $ sudo systemctl start postgresql.service"""

PASS_A_CONVERGED_TREE = """(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'CentOS Stream', 'family': 'RedHat', 'major': 9, 'minor': None, 'release_meta': {}}
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 4, 'release_meta': {}}
  wave 1
    barrier: FipsEnabled → False
    barrier: FipsEnabled → False
  wave 2
    web1: Ensure PostgreSQL packages are installed. [no change: all packages present]
    ubuntu: Ensure PostgreSQL Python libraries are installed. [no change: apt update skipped, cache is fresh; all packages present]
    web1: Ensure PostgreSQL Python libraries are installed. [no change: all packages present]
    ubuntu: Ensure PostgreSQL packages are installed. [no change: all packages present]
    web1: Set PostgreSQL environment variables. [no change: content already up to date (/etc/profile.d/postgres.sh)]
    ubuntu: Ensure all configured locales are present. [no change: locale en_US.UTF-8 already enabled]
    web1: Ensure PostgreSQL data directory exists. [no change: directory /var/lib/pgsql/data already exists]
    ubuntu: Set PostgreSQL environment variables. [no change: content already up to date (/etc/profile.d/postgres.sh)]
    ubuntu: Ensure PostgreSQL data directory exists. [no change: directory /var/lib/postgresql/16/main already exists]
    barrier: initialize done → 0 hosts notified
    barrier: initialize done → 0 hosts notified
  wave 3
    barrier: stat PG_VERSION → {'exit_status': 0, 'stdout': '', 'stderr': ''}
    barrier: stat PG_VERSION → {'exit_status': 0, 'stdout': '', 'stderr': ''}
  wave 4
    web1: Ensure PostgreSQL log directory exists. [no change: directory /var/lib/pgsql/data/log already exists]
    ubuntu: Ensure PostgreSQL log directory exists. [no change: directory /var/lib/postgresql/16/main/log already exists]
    web1: Configure global settings. [no change: content already up to date (/var/lib/pgsql/data/postgresql.conf)]
    ubuntu: Configure global settings. [no change: content already up to date (/etc/postgresql/16/main/postgresql.conf)]
    web1: Configure global settings. [no change: content already up to date (/var/lib/pgsql/data/postgresql.conf)]
    ubuntu: Configure global settings. [no change: content already up to date (/etc/postgresql/16/main/postgresql.conf)]
    web1: Configure host based authentication. [no change: content already up to date (/var/lib/pgsql/data/pg_hba.conf)]
    ubuntu: Configure host based authentication. [no change: content already up to date (/etc/postgresql/16/main/pg_hba.conf)]
    web1: Ensure PostgreSQL unix socket dirs exist. [no change: directory /var/run/postgresql already exists]
    ubuntu: Ensure PostgreSQL unix socket dirs exist. [no change: directory /var/run/postgresql already exists]
    barrier: configure done → 0 hosts notified
    barrier: configure done → 0 hosts notified
  wave 5
    web1: Ensure PostgreSQL is started and enabled on boot. [no change: postgresql.service already running; postgresql.service already enabled]
    ubuntu: Ensure PostgreSQL is started and enabled on boot. [no change: postgresql.service already running; postgresql.service already enabled]"""

PASS_B_FIRST_TREE = """(root)
  wave 0
    barrier: read pg_roles catalog → {'postgres': {'super': True, 'inherit': True, 'createrole': True, 'createdb': True, 'canlogin': True, 'replication': True, 'connlimit': -1, 'password': None, 'validuntil': None, 'bypassrls': True, 'config': None, 'oid': 10}}
    barrier: read pg_roles catalog → {'postgres': {'super': True, 'inherit': True, 'createrole': True, 'createdb': True, 'canlogin': True, 'replication': True, 'connlimit': -1, 'password': None, 'validuntil': None, 'bypassrls': True, 'config': None, 'oid': 10}}
  wave 1
    web1: Ensure PostgreSQL users are present. [changed: postgresql role jdoe will be created]
        $ sudo psql -U postgres -h /var/run/postgresql -Ac 'CREATE ROLE "jdoe" LOGIN NOSUPERUSER INHERIT NOCREATEDB NOCREATEROLE NOREPLICATION'
    ubuntu: Ensure PostgreSQL users are present. [changed: postgresql role jdoe will be created]
        $ sudo psql -U postgres -h /var/run/postgresql -Ac 'CREATE ROLE "jdoe" LOGIN NOSUPERUSER INHERIT NOCREATEDB NOCREATEROLE NOREPLICATION'
    web1: Ensure PostgreSQL databases are present. [changed: postgresql database exampledb will be created]
        $ sudo psql -U postgres -h /var/run/postgresql -Ac 'CREATE DATABASE "exampledb" OWNER "postgres" TEMPLATE "template0" ENCODING '"'"'UTF8'"'"' LC_COLLATE '"'"'en_US.UTF-8'"'"' LC_CTYPE '"'"'en_US.UTF-8'"'"''
    ubuntu: Ensure PostgreSQL databases are present. [changed: postgresql database exampledb will be created]
        $ sudo psql -U postgres -h /var/run/postgresql -Ac 'CREATE DATABASE "exampledb" OWNER "postgres" TEMPLATE "template0" ENCODING '"'"'UTF8'"'"' LC_COLLATE '"'"'en_US.UTF-8'"'"' LC_CTYPE '"'"'en_US.UTF-8'"'"''
    web1: Ensure PostgreSQL users are configured correctly. [changed: postgresql role jdoe will be altered (createdb)]
        $ sudo psql -U postgres -h /var/run/postgresql -Ac 'ALTER ROLE "jdoe" CREATEDB'
    ubuntu: Ensure PostgreSQL users are configured correctly. [changed: postgresql role jdoe will be altered (createdb)]
        $ sudo psql -U postgres -h /var/run/postgresql -Ac 'ALTER ROLE "jdoe" CREATEDB'
    web1: Ensure PostgreSQL users privileges are configured correctly. [changed: postgresql will grant INSERT, SELECT to jdoe]
        $ sudo psql -d exampledb -U postgres -h /var/run/postgresql -Ac 'GRANT INSERT, SELECT ON TABLE "public"."accounts" TO "jdoe"'
    ubuntu: Ensure PostgreSQL users privileges are configured correctly. [changed: postgresql will grant INSERT, SELECT to jdoe]
        $ sudo psql -d exampledb -U postgres -h /var/run/postgresql -Ac 'GRANT INSERT, SELECT ON TABLE "public"."accounts" TO "jdoe"'"""

PASS_B_CONVERGED_TREE = """(root)
  wave 0
    barrier: read pg_roles catalog → {'postgres': {'super': True, 'inherit': True, 'createrole': True, 'createdb': True, 'canlogin': True, 'replication': True, 'connlimit': -1, 'password': None, 'validuntil': None, 'bypassrls': True, 'config': None, 'oid': 10}, 'jdoe': {'super': False, 'inherit': True, 'createrole': False, 'createdb': True, 'canlogin': True, 'replication': False, 'connlimit': -1, 'password': None, 'validuntil': None, 'bypassrls': False, 'config': None, 'oid': 11}}
    barrier: read pg_roles catalog → {'postgres': {'super': True, 'inherit': True, 'createrole': True, 'createdb': True, 'canlogin': True, 'replication': True, 'connlimit': -1, 'password': None, 'validuntil': None, 'bypassrls': True, 'config': None, 'oid': 10}, 'jdoe': {'super': False, 'inherit': True, 'createrole': False, 'createdb': True, 'canlogin': True, 'replication': False, 'connlimit': -1, 'password': None, 'validuntil': None, 'bypassrls': False, 'config': None, 'oid': 11}}
  wave 1
    web1: Ensure PostgreSQL users are present. [no change: postgresql role jdoe exists and does not need updates]
    ubuntu: Ensure PostgreSQL users are present. [no change: postgresql role jdoe exists and does not need updates]
    web1: Ensure PostgreSQL databases are present. [no change: postgresql database exampledb already exists with the same parameters; TEMPLATE cannot be changed on an existing database]
    ubuntu: Ensure PostgreSQL databases are present. [no change: postgresql database exampledb already exists with the same parameters; TEMPLATE cannot be changed on an existing database]
    web1: Ensure PostgreSQL users are configured correctly. [no change: postgresql role jdoe exists and does not need updates]
    ubuntu: Ensure PostgreSQL users are configured correctly. [no change: postgresql role jdoe exists and does not need updates]
    web1: Ensure PostgreSQL users privileges are configured correctly. [no change: postgresql role jdoe already has the privileges]
    ubuntu: Ensure PostgreSQL users privileges are configured correctly. [no change: postgresql role jdoe already has the privileges]"""


async def test_tree_snapshot():
    """Both passes as four trees: pass A first and converged, pass B first and
    converged.

    The converged pass A is one wave shorter (no initdb) and queues no handler;
    pass B still reads the catalog (a read, not a cached value) and reconciles to
    no change. Both targets appear in every wave of either pass, and the
    off-target Alpine host appears in none of them.
    """
    inventory = make_inventory(**data_overrides())
    hosts = make_hosts(inventory)

    first_a, first_b = await run_role(inventory, hosts)
    assert first_a.tree(show_commands=True) == PASS_A_FIRST_TREE
    assert first_b.tree(show_commands=True) == PASS_B_FIRST_TREE

    second_a, second_b = await run_role(inventory, hosts)
    assert second_a.tree(show_commands=True) == PASS_A_CONVERGED_TREE
    assert second_b.tree(show_commands=True) == PASS_B_CONVERGED_TREE
