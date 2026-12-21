# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``haproxy`` role (design doc §17.7).

The role is library code, so it is imported (``from reemote.roles import
haproxy``) and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, haproxy(v), host_factory=...)``. There is no harness of
its own -- the ``checkpoint("configure done")`` barrier inside the body *is* the
play's end-of-play handler flush, and the driver runs it.

Both target families run: the Ubuntu path (``apt-get install haproxy``, plus the
Debian ``ENABLED=1`` edit) and the RedHat path (``dnf install -y haproxy``, no
edit at all). An Alpine host proves the family guard -- upstream has no Alpine
support, in the role, its vars or its CI.

Four assertions carry the migration's claims:

* **byte parity** -- :data:`~reemote.roles.haproxy.TEMPLATE` is the upstream
  ``templates/haproxy.cfg.j2`` unchanged (its digest is pinned), and
  :func:`~reemote.roles.haproxy.render_config` reproduces, block for block, what
  Ansible would have written: the Debian ``errorfile`` lines only on Debian,
  ``contimeout`` only below 1.5, the literal ``\\r\\n`` of the default
  ``option httpchk`` (D6).
* **the reads the play took** -- exactly two barriers per pass on Ubuntu
  (``fact(FileExists)`` for the ``lineinfile`` ``create: no`` gate, then
  ``act(Shell, "haproxy -v")``) and one on RedHat, which never touches
  ``/etc/default/haproxy``. Both are the reason the stream has the shape it has.
* **convergence** -- run the role, then run it again against the same persistent
  hosts, and the second pass reports no change anywhere. The rerun re-derives the
  notification set through the checkpoint rather than reusing a frozen plan.
* **the shape** -- **four waves fresh, three converged** on Ubuntu; RedHat is one
  shorter on both passes. The handler wave disappears on the rerun because nobody
  was notified, not because it was skipped.

Seeding choices, none of them a bridge:

* the simulated package managers install *names*, not payloads, so the packaged
  ``/etc/haproxy/haproxy.cfg`` is seeded directly as content the role rewrites
  (the standing convention, as in ``tests/roles/test_postfix.py``);
* ``/etc/default/haproxy`` rides the shared ``existing_files`` seam, which is what
  the ``FileExists`` barrier reads -- absent by default, planted only by the tests
  that exercise the Debian edit, so D4's gate is asserted rather than assumed;
* the probe is seeded at its exact command string, so a banner the role cannot
  parse (or a non-zero exit) reaches the body's own failure path;
* the config file is seeded at mode ``644``, so the mode companion is a no-op in
  the golden path, and the drift test drops it to ``600`` to prove D7's notifying
  companion on its own.
"""

from typing import Any

import pytest
from pydantic import ValidationError

from reemote import run_waves
from reemote.hosts import CommandError
from reemote.modules import apt, dnf, files, systemd
from reemote.modules.files.files import _install_spool_path
from reemote.roles import HaproxyVars, haproxy
from reemote.roles.haproxy import (
    CONFIG_CHECKPOINT,
    CONFIG_FILE,
    CONFIG_NAME,
    DAEMON,
    DEFAULTS_FILE,
    ENABLED_NAME,
    FAMILIES,
    INSTALL_NAME,
    MODE_NAME,
    PACKAGE,
    PROBE_COMMAND,
    SERVICE_NAME,
    TEMPLATE,
    VALIDATE,
    BackendServer,
    configure_plan,
    enable_haproxy,
    notifying_names,
    parse_haproxy_version,
    render_config,
    version_compare,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from reemote.stages import ActionRequest, CheckpointRequest, FactRequest
from tests.simulated_host import SimulatedHost

#: The handler request name ``restart_handler`` generates for the unit.
HANDLER_NAME = "Restart haproxy (handler)"

#: Pinned digest of ``geerlingguy.haproxy/templates/haproxy.cfg.j2`` at the
#: commit this role was migrated from (``8b23ff0``).
TEMPLATE_SHA = "22776b035e040cc7c32fa87c40b201bbdc56a4b01ff0aa99bdd3a2877861c53e"

#: The ``haproxy -v`` banner a modern Ubuntu package prints. The role's own
#: regex reads the version off the first line and ignores the rest.
PROBE_STDOUT = (
    "HA-Proxy version 2.9.5-1ubuntu3 2024/01/01\n"
    "Copyright 2000-2024 HAProxy Technologies, Inc.\n"
)

#: A banner old enough for the template's ``version('1.4', '<=')`` branch -- and
#: 1.4.24 is *not*, since 1.4.24 sorts above 1.4 exactly as Ansible's
#: ``LooseVersion`` does (D5).
LEGACY_STDOUT = "HA-Proxy version 1.3.16 2010/06/17\n"

#: What the package left in ``/etc/haproxy/haproxy.cfg`` -- anything but what the
#: role writes, so the first install reports a difference.
PACKAGED_CONFIG = (
    b"global\n\tlog /dev/log\tlocal0\n\n defaults\n\tmode http\n"
    b"\ttimeout connect 8000ms\n"
)

#: The Debian sysv fragment, in the state the package ships it: both lines
#: commented out, so ``^ENABLED.+$`` does not match and the line is appended.
STOCK_DEFAULTS = b"#EXIT=1\n#ENABLED=0\n"

#: ... and after the role has had its way (D4).
ENABLED_DEFAULTS = b"#EXIT=1\n#ENABLED=0\nENABLED=1\n"

#: The spool the validated install stages the config at, so a test can seed
#: ``fail_validate`` and drive the ``haproxy -c`` abort.
CONFIG_SPOOL = _install_spool_path(CONFIG_FILE)


def make_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A three-host inventory: one Ubuntu, one RedHat, one Alpine to be skipped.

    The role variables ride on each entry's ``roles`` mapping under
    ``"haproxy"``, written with the model's bare field names, which is what
    ``resolve_vars(HaproxyVars, "haproxy", inventory)`` binds, so a test changes a
    variable exactly the way an operator does. The base entries exercise the
    defaults path; upstream has no Alpine support, so Alpine is the off-target
    family (D1).
    """
    roles = dict(overrides)
    return [
        {
            "host": "ubuntu",
            "family": "Ubuntu",
            "connection": {
                "address": "192.0.2.10",
                "username": "supervisor",
                "key_path": "~/.ssh/id_ed25519",
            },
            "roles": {"haproxy": dict(roles)},
        },
        {
            "host": "rocky",
            "family": "RedHat",
            "connection": {
                "address": "192.0.2.11",
                "username": "supervisor",
                "key_path": "~/.ssh/id_ed25519",
            },
            "roles": {"haproxy": dict(roles)},
        },
        {
            "host": "db1",
            "family": "Alpine",
            "connection": {
                "address": "192.0.2.12",
                "username": "supervisor",
                "key_path": "~/.ssh/id_ed25519",
            },
        },
    ]


def seed(
    host: SimulatedHost,
    *,
    defaults: bool = False,
    mode: int = 644,
    installed: bool = False,
) -> None:
    """Pre-state: a stock machine whose haproxy may or may not be installed.

    The config file is seeded as the package's post-install state (the simulation
    installs names, not payloads), at the mode the role asserts unless a test asks
    for drift. ``/etc/default/haproxy`` is absent by default -- which is what a
    modern haproxy package ships (D4) -- and planted only when asked for.
    """
    host.remote_files = {CONFIG_FILE: PACKAGED_CONFIG}
    host.existing_files = {CONFIG_FILE}
    host.file_stats = {
        CONFIG_FILE: {
            "user": "root",
            "group": "root",
            "mode": mode,
            "size": len(PACKAGED_CONFIG),
        }
    }
    if defaults:
        host.remote_files[DEFAULTS_FILE] = STOCK_DEFAULTS
        host.existing_files.add(DEFAULTS_FILE)
        host.file_stats[DEFAULTS_FILE] = {
            "user": "root",
            "group": "root",
            "mode": 644,
            "size": len(STOCK_DEFAULTS),
        }
    host.apt_packages = {PACKAGE: []} if installed else {}
    host.packages = {PACKAGE: []} if installed else {}
    host.rpm_provides = []
    host.services = {}
    host.enabled_services = set()
    host.shell_results = {
        PROBE_COMMAND: {"exit_status": 0, "stdout": PROBE_STDOUT, "stderr": ""}
    }
    host.ran_shells = []


def make_hosts(
    inventory: list[dict[str, Any]],
    *,
    defaults: bool = False,
    mode: int = 644,
    installed: bool = False,
    probe_stdout: str = PROBE_STDOUT,
    probe_exit: int = 0,
    probe_stderr: str = "",
) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, seeded per family.

    Both target families get the packaged config; only the Ubuntu entry is offered
    the Debian ``/etc/default`` file, and only when a test asks for it, so the
    ``FileExists`` gate is read from the seam rather than assumed. The two probe
    arguments steer the ``act`` barrier -- its banner selects the timeout spelling,
    its exit status is the body's first gate (D5).
    """
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if entry["family"] in FAMILIES:
            seed(
                host,
                defaults=defaults and entry["family"] == "Ubuntu",
                mode=mode,
                installed=installed,
            )
            host.shell_results[PROBE_COMMAND] = {
                "exit_status": probe_exit,
                "stdout": probe_stdout,
                "stderr": probe_stderr,
            }
        hosts[host.name] = host
    return hosts


async def run_role(
    inventory: list[dict[str, Any]],
    hosts: dict[str, SimulatedHost],
    *,
    dry: bool = False,
) -> Any:
    """Resolve the role's variables and run one wave pass against persistent hosts.

    The same ``Host`` objects come back for every entry, so state survives from
    one pass to the next -- which is the whole point of the second run.
    """
    v = resolve_vars(HaproxyVars, "haproxy", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(
        inventory, haproxy(v), host_factory=factory, dry=dry
    )
    return report


def changed_entries(report: Any) -> list[Any]:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


def entry_named(report: Any, name: str, host: str = "ubuntu") -> Any:
    """The one log entry with *name* on *host*."""
    return next(
        entry
        for entry in report.merged().log
        if entry.name == name and entry.host == host
    )


def has_entry(report: Any, name: str, host: str = "ubuntu") -> bool:
    """Whether any log entry with *name* exists on *host*."""
    return any(
        entry.name == name and entry.host == host for entry in report.merged().log
    )


def host_records(report: Any, host: str) -> list[Any]:
    """Every record (request step or barrier) attributed to *host*."""
    return [record for record in report.records if record.host == host]


def request_names(report: Any, host: str) -> list[str]:
    """The planned request names for *host*, in wave order."""
    return [
        record.planned.request.name
        for record in host_records(report, host)
        if record.planned is not None
    ]


def request(report: Any, name: str, host: str = "ubuntu") -> Any:
    """The one planned request called *name* on *host*."""
    return next(
        record.planned.request
        for record in host_records(report, host)
        if record.planned is not None and record.planned.request.name == name
    )


def barrier_kinds(report: Any, host: str = "ubuntu") -> list[str]:
    """The ordered barrier shape of one host's pass."""
    kinds = []
    for record in host_records(report, host):
        barrier = record.barrier
        if barrier is None:
            continue
        if isinstance(barrier, CheckpointRequest):
            kinds.append(f"checkpoint:{barrier.name}")
        elif isinstance(barrier, ActionRequest):
            kinds.append(f"act:{barrier.name}")
        elif isinstance(barrier, FactRequest):
            kinds.append(f"fact:{barrier.fact_cls.__name__}")
        else:
            kinds.append(f"other:{type(barrier).__name__}")
    return kinds


def waves(report: Any, host: str = "ubuntu") -> list[int]:
    """The distinct wave numbers *host* emitted records in."""
    return sorted({record.wave for record in host_records(report, host)})


def config_text(host: SimulatedHost) -> bytes:
    """What the role left in ``/etc/haproxy/haproxy.cfg``."""
    return host.remote_files[CONFIG_FILE]


def defaults_text(host: SimulatedHost) -> bytes:
    """What the role left in ``/etc/default/haproxy`` (D4)."""
    return host.remote_files[DEFAULTS_FILE]


# --- the template (D6) --------------------------------------------------------


def test_bundled_template_is_the_upstream_file_verbatim():
    """The embedded text is byte-identical to ``templates/haproxy.cfg.j2``."""
    import hashlib

    assert hashlib.sha256(TEMPLATE.encode()).hexdigest() == TEMPLATE_SHA
    assert TEMPLATE.endswith("{% endfor %}\n")
    assert "  mode  http\n" in TEMPLATE  # the upstream double space, preserved


def test_render_of_the_defaults_is_the_upstream_render():
    """What Ansible would have written for ``defaults/main.yml`` on Debian."""
    rendered = render_config(HaproxyVars(), "Debian", "2.9.5")

    assert rendered == (
        "global\n"
        "  log /dev/log  local0\n"
        "  log /dev/log  local1 notice\n"
        "  stats socket /var/lib/haproxy/stats level admin\n"
        "  chroot /var/lib/haproxy\n"
        "  user haproxy\n"
        "  group haproxy\n"
        "  daemon\n"
        "\n"
        "defaults\n"
        "  log global\n"
        "  mode  http\n"
        "  option  httplog\n"
        "  option  dontlognull\n"
        "        timeout connect 5000\n"
        "        timeout client 50000\n"
        "        timeout server 50000\n"
        "  errorfile 400 /etc/haproxy/errors/400.http\n"
        "  errorfile 403 /etc/haproxy/errors/403.http\n"
        "  errorfile 408 /etc/haproxy/errors/408.http\n"
        "  errorfile 500 /etc/haproxy/errors/500.http\n"
        "  errorfile 502 /etc/haproxy/errors/502.http\n"
        "  errorfile 503 /etc/haproxy/errors/503.http\n"
        "  errorfile 504 /etc/haproxy/errors/504.http\n"
        "\n"
        "frontend hafrontend\n"
        "    bind *:80\n"
        "    mode http\n"
        "    default_backend habackend\n"
        "\n"
        "backend habackend\n"
        "    mode http\n"
        "    balance roundrobin\n"
        "    option forwardfor\n"
        "    option httpchk HEAD / HTTP/1.1\\r\\nHost:localhost\n"
        "    cookie SERVERID insert indirect\n"
    )


def test_render_drops_the_debian_errorfiles_on_redhat():
    """``ansible_facts.os_family == 'Debian'`` is answered from the family table (D3)."""
    debian = render_config(HaproxyVars(), "Debian", "2.9.5")
    redhat = render_config(HaproxyVars(), "RedHat", "2.9.5")

    assert "errorfile 400" in debian
    assert "errorfile" not in redhat
    # Everything the lookup does not gate is identical on both families.
    assert [
        line for line in debian.splitlines() if "errorfile" not in line
    ] == redhat.splitlines()


def test_render_of_a_legacy_version_uses_the_old_timeout_names():
    """``haproxy_version is version('1.4', '<=')`` -- the Ansible-only test (D5)."""
    legacy = render_config(HaproxyVars(), "Debian", "1.3.16")
    modern = render_config(HaproxyVars(), "Debian", "1.5.0")

    assert (
        "        contimeout 5000\n        clitimeout 50000\n        srvtimeout 50000\n"
        in legacy
    )
    assert "contimeout" not in modern
    assert "        timeout connect 5000\n" in modern


def test_render_of_a_14x_version_takes_the_modern_branch():
    """The upstream gate's own quirk, reproduced rather than smoothed over.

    ``1.4.24`` sorts *above* the ``'1.4'`` literal -- under ``LooseVersion`` as
    well as under this role's tuple comparison -- so a 1.4.x host wrote
    ``timeout connect`` for upstream too.
    """
    rendered = render_config(HaproxyVars(), "Debian", "1.4.24")

    assert "contimeout" not in rendered
    assert "        timeout connect 5000\n" in rendered


def test_render_honours_the_empty_sentinels():
    """The molecule combination: no socket, no chroot, no httpchk line."""
    rendered = render_config(
        HaproxyVars(socket="", chroot="", backend_httpchk=""), "Debian", "2.6"
    )

    assert "stats socket" not in rendered
    assert "chroot" not in rendered
    assert "option httpchk" not in rendered
    assert "  user haproxy\n  group haproxy\n  daemon\n" in rendered


def test_render_loops_the_servers_and_global_vars():
    """``with_items`` in the template: order preserved, both blocks."""
    rendered = render_config(
        HaproxyVars(
            global_vars=("tune.maxaccept 64", "nbthread auto"),
            backend_servers=(
                BackendServer(name="web1", address="10.0.0.1:80"),
                BackendServer(name="web2", address="10.0.0.2:80"),
            ),
        ),
        "Debian",
        "2.9.5",
    )

    assert "  daemon\n  tune.maxaccept 64\n  nbthread auto\n\ndefaults" in rendered
    assert rendered.endswith(
        "    cookie SERVERID insert indirect\n"
        "    server web1 10.0.0.1:80 cookie web1 check\n"
        "    server web2 10.0.0.2:80 cookie web2 check\n"
    )


def test_httpchk_default_keeps_literal_backslashes():
    """Upstream's default is *single*-quoted YAML, so ``\\r\\n`` stays text."""
    assert HaproxyVars().backend_httpchk == r"HEAD / HTTP/1.1\r\nHost:localhost"
    assert "\\r\\n" in render_config(HaproxyVars(), "Debian", "2.9.5")


def test_custom_template_is_read_controller_side(tmp_path):
    """``haproxy_template`` names a file on the controller, not the host (D6)."""
    template = tmp_path / "custom.cfg.j2"
    template.write_text(
        "global\n"
        "  daemon\n"
        "{% for global_var in haproxy_global_vars %}\n"
        "  {{ global_var }}\n"
        "{% endfor %}\n"
        "frontend {{ haproxy_frontend_name }}\n",
        encoding="utf-8",
    )
    rendered = render_config(
        HaproxyVars(template=str(template), global_vars=("maxconn 2000",)),
        "Debian",
        "2.9.5",
    )

    assert rendered == "global\n  daemon\n  maxconn 2000\nfrontend hafrontend\n"


def test_custom_template_can_reuse_the_bundled_one(tmp_path):
    """The ``DictLoader`` keeps the bundled name reachable for ``include``."""
    child = tmp_path / "custom.cfg.j2"
    child.write_text(
        '{% include "haproxy.cfg.j2" %}\n'
        "# added by the custom template\n",
        encoding="utf-8",
    )
    rendered = render_config(HaproxyVars(template=str(child)), "Debian", "2.9.5")

    assert "errorfile 400" in rendered  # the bundled body
    assert rendered.endswith("# added by the custom template\n")


def test_render_requires_every_variable():
    """``StrictUndefined``: a custom template that typos a name fails loudly."""
    from reemote.roles._render import jinja2, jinja2_environment

    env = jinja2_environment()
    with pytest.raises(jinja2.UndefinedError):
        env.from_string("{{ haproxy_nope }}").render()


# --- the version test and the probe parse (D5) ---------------------------------


def test_version_compare_matches_ansibles_verdict():
    """The one comparison the bundled template makes, both sides of it."""
    assert version_compare("1.4", "1.4", eqln="<=") is True
    assert version_compare("1.3.16", "1.4", eqln="<=") is True
    assert version_compare("1.4.24", "1.4", eqln="<=") is False
    assert version_compare("1.5", "1.4", eqln="<=") is False
    assert version_compare("2.9.5-1ubuntu3", "1.4", eqln="<=") is False
    assert version_compare("2.9.5", "2.9.5.0", eqln="==") is True
    assert version_compare("2.9.5", "2.10", eqln="lt") is True


def test_version_compare_rejects_an_unknown_operator():
    with pytest.raises(ValueError):
        version_compare("2.9.5", "1.4", eqln="=<")


@pytest.mark.parametrize(
    ("banner", "expected"),
    [
        ("HA-Proxy version 1.5.18 2016/12/10\n", "1.5.18"),
        ("HAProxy version 2.9.5-1ubuntu3 2024/01/01\n", "2.9.5"),
        ("HA-Proxy version 1.4.24 2013/05/31\nCopyright", "1.4.24"),
    ],
)
def test_parse_reads_the_first_line_only(banner: str, expected: str):
    """Upstream's ``regex_replace`` ran on ``stdout_lines[0]`` (D5)."""
    assert parse_haproxy_version(banner) == expected


@pytest.mark.parametrize("banner", ["", "haproxy: not found\n", "no version here\n"])
def test_parse_rejects_a_banner_it_cannot_read(banner: str):
    """The play failed on the ``version`` test; the role fails before rendering."""
    with pytest.raises(ValueError):
        parse_haproxy_version(banner)


# --- the lineinfile transform (D4) --------------------------------------------


def test_enable_appends_when_no_line_matches():
    """``^ENABLED.+$`` is anchored, so the commented stock file gets an append."""
    assert enable_haproxy("#EXIT=1\n#ENABLED=0\n") == "#EXIT=1\n#ENABLED=0\nENABLED=1\n"


def test_enable_replaces_the_last_active_line():
    assert enable_haproxy("ENABLED=0\n") == "ENABLED=1\n"
    assert enable_haproxy("EXIT=1\nENABLED=0\n") == "EXIT=1\nENABLED=1\n"
    assert enable_haproxy("ENABLED=1\nENABLED=0\n") == "ENABLED=1\nENABLED=1\n"


def test_enable_writes_nothing_when_already_set():
    for text in ("ENABLED=1\n", "#EXIT=1\n#ENABLED=0\nENABLED=1\n"):
        assert enable_haproxy(text) == text


@pytest.mark.parametrize(
    "current",
    [
        None,
        "",
        "#ENABLED=0\n",
        "ENABLED=0\n",
        "ENABLED=1\n",
        "ENABLED=1\nENABLED=0\n",
    ],
)
def test_enable_is_a_fixpoint(current: str | None):
    """The contract ``files.transform`` requires: applying it twice changes nothing."""
    once = enable_haproxy(current)
    assert enable_haproxy(once) == once


# --- the variables ------------------------------------------------------------


def test_vars_defaults_are_upstream_defaults():
    """``defaults/main.yml``, verbatim."""
    v = HaproxyVars()

    assert v.socket == "/var/lib/haproxy/stats"
    assert v.chroot == "/var/lib/haproxy"
    assert v.user == v.group == "haproxy"
    assert v.frontend_name == "hafrontend"
    assert v.frontend_bind_address == "*"
    assert v.frontend_port == 80
    assert v.frontend_mode == "http"
    assert v.backend_name == "habackend"
    assert v.backend_balance_method == "roundrobin"
    assert v.connect_timeout == 5000
    assert v.client_timeout == 50000
    assert v.server_timeout == 50000
    assert v.backend_servers == ()
    assert v.global_vars == ()


def test_vars_reject_an_unknown_field():
    """``extra="forbid"``: a typoed role-mapping key fails, never silences."""
    with pytest.raises(ValidationError):
        HaproxyVars(fruntend_port=8080)


def test_vars_are_frozen():
    v = HaproxyVars()
    with pytest.raises(ValidationError):
        v.frontend_port = 8080


def test_backend_servers_are_typed_and_hashable():
    """Sequence fields are ``tuple``: a vars model must hash (design §8.1)."""
    v = HaproxyVars(
        backend_servers=[{"name": "app1", "address": "127.0.0.1:8080"}],
        global_vars=["daemon", "quiet"],
    )

    assert v.backend_servers == (BackendServer(name="app1", address="127.0.0.1:8080"),)
    assert v.global_vars == ("daemon", "quiet")
    assert hash(v) == hash(
        HaproxyVars(
            backend_servers=(BackendServer(name="app1", address="127.0.0.1:8080"),),
            global_vars=("daemon", "quiet"),
        )
    )


def test_backend_server_rejects_an_extra_key():
    with pytest.raises(ValidationError):
        BackendServer(name="app1", address="127.0.0.1:8080", port=8080)


def test_resolve_vars_binds_the_haproxy_mapping_per_host():
    """An operator override reaches exactly the host that carries it."""
    inventory = make_inventory()
    inventory[1]["roles"]["haproxy"] = {"frontend_port": 8080}
    v = resolve_vars(HaproxyVars, "haproxy", inventory)

    assert v.for_host(_host(inventory[0])).frontend_port == 80
    assert v.for_host(_host(inventory[1])).frontend_port == 8080


def _host(entry: dict[str, Any]) -> SimulatedHost:
    """One simulated host, unbuilt stores and all."""
    return SimulatedHost.from_inventory(entry)


def test_resolve_vars_rejects_a_typoed_role_key():
    inventory = make_inventory(fruntend_port=8080)
    with pytest.raises(RoleVarsError):
        resolve_vars(HaproxyVars, "haproxy", inventory)


# --- the family table (D1, D2) -------------------------------------------------


def test_families_are_exactly_the_two_upstream_runs():
    """Ubuntu and RedHat -- and reemote has no ``Debian`` family to add (D1)."""
    assert tuple(FAMILIES) == ("Ubuntu", "RedHat")
    assert FAMILIES["Ubuntu"].os_family == "Debian"
    assert FAMILIES["RedHat"].os_family == "RedHat"


def test_plan_picks_the_family_manager_and_the_same_targets():
    ubuntu = configure_plan(HaproxyVars(), "Ubuntu", "2.9.5", edit_enabled=True)
    rocky = configure_plan(HaproxyVars(), "RedHat", "2.9.5", edit_enabled=False)

    assert ubuntu.installer is apt.packages
    assert rocky.installer is dnf.packages
    assert ubuntu.daemon == rocky.daemon == DAEMON
    assert ubuntu.config_file == rocky.config_file == CONFIG_FILE
    # The Debian errorfile block is the only family difference in the render.
    assert "errorfile 400" in ubuntu.config_content
    assert "errorfile" not in rocky.config_content


def test_plan_never_edits_a_redhat_host():
    """``when: ansible_facts.os_family == 'Debian'`` -- even if asked to (D4)."""
    plan = configure_plan(HaproxyVars(), "RedHat", "2.9.5", edit_enabled=True)

    assert plan.edit_enabled is False


def test_notifying_names_are_the_config_and_its_mode():
    """D7/D9: the template task notified, and so does its mode companion."""
    plan = configure_plan(HaproxyVars(), "Ubuntu", "2.9.5", edit_enabled=True)

    assert notifying_names(plan) == (CONFIG_NAME, MODE_NAME)
    assert INSTALL_NAME not in notifying_names(plan)
    assert ENABLED_NAME not in notifying_names(plan)
    assert SERVICE_NAME not in notifying_names(plan)


# --- the fresh stream ---------------------------------------------------------


async def test_first_pass_installs_probes_configures_and_notifies():
    """The golden path: two barriers, five requests, one restart."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert request_names(report, "ubuntu") == [
        INSTALL_NAME,
        CONFIG_NAME,
        MODE_NAME,
        SERVICE_NAME,
        HANDLER_NAME,
    ]
    assert waves(report, "ubuntu") == [0, 1, 2, 3]
    assert barrier_kinds(report, "ubuntu") == [
        "fact:FileExists",
        "act:haproxy -v",
        "checkpoint:configure done",
    ]

    assert PACKAGE in host.apt_packages
    assert config_text(host).decode() == render_config(HaproxyVars(), "Debian", "2.9.5")
    assert host.file_stats[CONFIG_FILE]["mode"] == 644
    assert host.services["haproxy.service"] == "active"
    assert host.enabled_services == {"haproxy.service"}
    assert [entry.name for entry in changed_entries(report) if entry.host == "ubuntu"] == [
        INSTALL_NAME,
        CONFIG_NAME,
        SERVICE_NAME,
        HANDLER_NAME,
    ]


async def test_the_enabled_edit_lands_when_the_file_is_there():
    """D4's positive half: an existing ``/etc/default/haproxy`` is edited."""
    inventory = make_inventory()
    hosts = make_hosts(inventory, defaults=True)
    report = await run_role(inventory, hosts)

    assert ENABLED_NAME in request_names(report, "ubuntu")
    assert request(report, ENABLED_NAME).func is files.transform
    assert request(report, ENABLED_NAME).kwargs["path"] == DEFAULTS_FILE
    assert defaults_text(hosts["ubuntu"]) == ENABLED_DEFAULTS
    # The edit carries no ``notify`` upstream, so it never restarts on its own (D9).
    assert ENABLED_NAME not in notifying_names(
        configure_plan(HaproxyVars(), "Ubuntu", "2.9.5", edit_enabled=True)
    )

    second = await run_role(inventory, hosts)
    assert defaults_text(hosts["ubuntu"]) == ENABLED_DEFAULTS
    assert changed_entries(second) == []


async def test_a_missing_defaults_file_skips_the_edit():
    """D4: ``create: no`` meant the task was a silent no-op, so here: no request."""
    inventory = make_inventory()
    hosts = make_hosts(inventory, defaults=False)
    report = await run_role(inventory, hosts)

    assert ENABLED_NAME not in request_names(report, "ubuntu")
    assert DEFAULTS_FILE not in hosts["ubuntu"].remote_files
    assert DEFAULTS_FILE not in hosts["ubuntu"].existing_files
    assert barrier_kinds(report, "ubuntu")[0] == "fact:FileExists"


async def test_probe_barrier_feeds_the_render():
    """The ``register`` + ``set_fact`` chain, now one ``act`` barrier (D5)."""
    inventory = make_inventory()
    hosts = make_hosts(inventory, probe_stdout=LEGACY_STDOUT)
    report = await run_role(inventory, hosts)

    content = config_text(hosts["ubuntu"]).decode()
    assert "        contimeout 5000\n" in content
    assert "timeout connect" not in content
    assert request(report, CONFIG_NAME).kwargs["content"] == content


async def test_redhat_host_takes_the_dnf_branch_and_one_fewer_wave():
    """``dnf`` for the package, no ``/etc/default`` read at all (D2, D4)."""
    inventory = make_inventory()
    hosts = make_hosts(inventory, defaults=True)
    report = await run_role(inventory, hosts)
    host = hosts["rocky"]

    assert request(report, INSTALL_NAME, "rocky").func is dnf.packages
    assert request(report, INSTALL_NAME, "rocky").kwargs == {"packages": (PACKAGE,)}
    assert PACKAGE in host.packages
    assert ENABLED_NAME not in request_names(report, "rocky")
    assert "errorfile" not in config_text(host).decode()
    assert barrier_kinds(report, "rocky") == [
        "act:haproxy -v",
        "checkpoint:configure done",
    ]
    assert waves(report, "rocky") == [0, 1, 2]
    assert has_entry(report, HANDLER_NAME, "rocky")


async def test_every_request_elevates_and_targets_the_one_file():
    """``sudo`` on all five, and the ``0644`` + validator the task asserted."""
    inventory = make_inventory()
    hosts = make_hosts(inventory, defaults=True)
    report = await run_role(inventory, hosts)

    for name in (INSTALL_NAME, ENABLED_NAME, CONFIG_NAME, MODE_NAME, SERVICE_NAME):
        assert request(report, name).sudo, name

    install = request(report, INSTALL_NAME)
    assert install.func is apt.packages
    assert install.kwargs["packages"] == (PACKAGE,)

    config = request(report, CONFIG_NAME)
    assert config.func is files.install
    assert config.kwargs["dest"] == CONFIG_FILE
    assert config.kwargs["mode"] == "0644"
    assert config.kwargs["validate"] == "haproxy -f {spool} -c -q"

    mode = request(report, MODE_NAME)
    assert mode.func is files.file
    assert mode.kwargs["path"] == CONFIG_FILE
    assert mode.kwargs["mode"] == "0644"


async def test_service_request_maps_the_task_assertion():
    """``state: started`` + ``enabled: yes`` become ``running``/``enabled`` (D8)."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    kwargs = request(report, SERVICE_NAME).kwargs

    assert request(report, SERVICE_NAME).func is systemd.service
    assert kwargs["service"] == DAEMON
    assert kwargs["running"] is True
    assert kwargs["enabled"] is True
    # The task asserted exactly this pair: no restart, no reload folded in.
    assert kwargs == {"service": DAEMON, "running": True, "enabled": True}


async def test_mode_drift_alone_notifies_and_converges():
    """The paired ``files.file`` request: content stays, mode converges (D7).

    A mode-only drift is not a content change, so the install reports no change --
    but the Ansible task asserted ``mode: 0644``, and its ``check_file_attrs``
    counted this as ``changed`` and queued the restart. That is why the companion
    is a notifying name.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory, mode=600)
    hosts["ubuntu"].remote_files[CONFIG_FILE] = render_config(
        HaproxyVars(), "Debian", "2.9.5"
    ).encode()
    hosts["rocky"].remote_files[CONFIG_FILE] = render_config(
        HaproxyVars(), "RedHat", "2.9.5"
    ).encode()

    report = await run_role(inventory, hosts)
    assert not entry_named(report, CONFIG_NAME).changed
    assert entry_named(report, MODE_NAME).changed
    assert hosts["ubuntu"].file_stats[CONFIG_FILE]["mode"] == 644
    assert has_entry(report, HANDLER_NAME)
    assert [entry.name for entry in changed_entries(report) if entry.host == "ubuntu"] == [
        INSTALL_NAME,
        MODE_NAME,
        SERVICE_NAME,
        HANDLER_NAME,
    ]

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


async def test_inventory_backend_servers_reach_the_installed_file():
    """The ``haproxy_backend_servers`` loop, bound from bare inventory dicts."""
    inventory = make_inventory(
        backend_servers=[{"name": "app1", "address": "127.0.0.1:8080"}]
    )
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)

    assert (
        "    server app1 127.0.0.1:8080 cookie app1 check\n"
        in config_text(hosts["ubuntu"]).decode()
    )


async def test_frontend_port_override_reaches_the_bind_line():
    inventory = make_inventory(frontend_bind_address="0.0.0.0", frontend_port=8081)
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)

    assert "    bind 0.0.0.0:8081\n" in config_text(hosts["ubuntu"]).decode()


# --- the body's own failures (D5, D6) -----------------------------------------


async def test_a_failing_probe_aborts_before_any_config_request():
    """``command: haproxy -v`` failing is an error, not an empty version."""
    inventory = make_inventory()
    hosts = make_hosts(inventory, probe_exit=127, probe_stderr="command not found")

    with pytest.raises(ValueError, match="haproxy -v failed with exit status 127"):
        await run_role(inventory, hosts)

    # The install wave already applied; nothing after the barrier was built.
    assert PACKAGE in hosts["ubuntu"].apt_packages
    assert config_text(hosts["ubuntu"]) == PACKAGED_CONFIG


async def test_an_unparseable_banner_aborts():
    inventory = make_inventory()
    hosts = make_hosts(inventory, probe_stdout="Usage: haproxy [options]\n")

    with pytest.raises(ValueError, match="cannot read a HAProxy version"):
        await run_role(inventory, hosts)

    assert config_text(hosts["ubuntu"]) == PACKAGED_CONFIG


async def test_failed_validation_preserves_the_running_config():
    """A rejected config never lands: the install aborts before the ``cp`` (D6)."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    host.fail_validate.add(CONFIG_SPOOL)

    with pytest.raises(CommandError):
        await run_role(inventory, hosts)

    assert config_text(host) == PACKAGED_CONFIG
    assert host.services == {}


# --- the off-target family (D1) ------------------------------------------------


async def test_alpine_host_emits_nothing_at_all():
    """D1's guard: no requests, no barriers, no log lines, no untouched-store drift."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_names(report, "db1") == []
    assert barrier_kinds(report, "db1") == []
    assert waves(report, "db1") == []
    assert not has_entry(report, INSTALL_NAME, "db1")
    assert not has_entry(report, HANDLER_NAME, "db1")

    host = hosts["db1"]
    assert host.apt_packages == {}
    assert host.packages == {}
    assert host.remote_files == {}
    assert host.services == {}
    assert host.ran_shells == []


# --- convergence and the transport surface ------------------------------------


async def test_second_pass_is_three_waves_and_changes_nothing():
    """The structural claim: 4 waves fresh, 3 converged (Ubuntu); RH 2 on the rerun."""
    inventory = make_inventory()
    hosts = make_hosts(inventory, defaults=True)
    await run_role(inventory, hosts)

    second = await run_role(inventory, hosts)
    assert waves(second, "ubuntu") == [0, 1, 2]
    assert waves(second, "rocky") == [0, 1]
    for name in ("ubuntu", "rocky"):
        assert barrier_kinds(second, name)[-1] == "checkpoint:configure done", name
        assert not has_entry(second, HANDLER_NAME, name), name
    assert changed_entries(second) == []
    assert defaults_text(hosts["ubuntu"]) == ENABLED_DEFAULTS
    assert config_text(hosts["ubuntu"]) == render_config(
        HaproxyVars(), "Debian", "2.9.5"
    ).encode()


async def test_the_probe_is_the_only_shell_the_role_runs():
    """``ran_shells`` pins D5 against the transport: one command, unprivileged."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    await run_role(inventory, hosts)

    assert hosts["ubuntu"].ran_shells == [PROBE_COMMAND, PROBE_COMMAND]
    assert hosts["rocky"].ran_shells == [PROBE_COMMAND, PROBE_COMMAND]
    assert hosts["db1"].ran_shells == []


async def test_dry_preview_parks_at_the_first_barrier():
    """One wave deep: the install is planned, the config wave cannot be built."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts, dry=True)

    tree = report.tree(show_commands=True)
    assert "barrier: FileExists → unknown until run" in tree
    assert waves(report, "ubuntu") == [0]
    assert request_names(report, "ubuntu") == [INSTALL_NAME]
    # Preview only: no package installed, no config rewritten, no unit started.
    assert hosts["ubuntu"].apt_packages == {}
    assert config_text(hosts["ubuntu"]) == PACKAGED_CONFIG
    assert hosts["ubuntu"].services == {}
    assert not has_entry(report, HANDLER_NAME)


async def test_dry_preview_of_a_redhat_host_parks_at_the_probe():
    """No ``FileExists`` read on RedHat, so the act barrier closes the first wave."""
    inventory = [entry for entry in make_inventory() if entry["host"] == "rocky"]
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts, dry=True)

    assert "barrier: haproxy -v → unknown until run" in report.tree(show_commands=True)
    assert request_names(report, "rocky") == [INSTALL_NAME]
    assert barrier_kinds(report, "rocky") == ["act:haproxy -v"]


async def test_every_log_name_the_role_emits_is_upstreams():
    """The tree reads as the play did: five task names, one handler name."""
    inventory = make_inventory()
    hosts = make_hosts(inventory, defaults=True)
    report = await run_role(inventory, hosts)
    names = {entry.name for entry in report.merged().log if entry.host == "ubuntu"}

    assert names == {
        INSTALL_NAME,
        ENABLED_NAME,
        CONFIG_NAME,
        MODE_NAME,
        SERVICE_NAME,
        HANDLER_NAME,
    }
    assert INSTALL_NAME == "Ensure HAProxy is installed."
    assert CONFIG_NAME == "Copy HAProxy configuration in place."
    assert SERVICE_NAME == "Ensure HAProxy is started and enabled on boot."
    assert CONFIG_CHECKPOINT == "configure done"
    assert VALIDATE == "haproxy -f {spool} -c -q"


# --- the pinned trees ---------------------------------------------------------

# Captured verbatim from a real simulated run of this module's own harness, on a
# one-host inventory (``docs/roles/haproxy.md`` quotes them). Four waves fresh on
# Ubuntu: the install with its ``FileExists`` read, the version probe, the config
# wave plus its checkpoint, then the handler the checkpoint selected. Three
# converged: the checkpoint reports nobody, so the handler request is never built
# and the wave is never appended. RedHat is one wave shorter on both passes,
# because it never reads ``/etc/default/haproxy``.
UBUNTU_FIRST_PASS_TREE = """(root)
  wave 0
    ubuntu: Ensure HAProxy is installed. [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install haproxy
    barrier: FileExists → True
  wave 1
    barrier: haproxy -v → {'exit_status': 0, 'stdout': 'HA-Proxy version 2.9.5-1ubuntu3 2024/01/01\\nCopyright 2000-2024 HAProxy Technologies, Inc.\\n', 'stderr': ''}
  wave 2
    ubuntu: Ensure HAProxy is enabled (so init script will start it on Debian). [changed: content /etc/default/haproxy differs, will install]
        $ scp <files install> -> /tmp/reemote-install-712c6896b8209f08/content
        $ sudo sh -c 'mkdir -p /etc/default && cp /tmp/reemote-install-712c6896b8209f08/content /etc/default/haproxy && chmod 644 /etc/default/haproxy && rm -rf /tmp/reemote-install-712c6896b8209f08'
    ubuntu: Copy HAProxy configuration in place. [changed: content /etc/haproxy/haproxy.cfg differs, will install]
        $ scp <files install> -> /tmp/reemote-install-128476fe6cceb9c9/content
        $ sudo haproxy -f /tmp/reemote-install-128476fe6cceb9c9/content -c -q
        $ sudo sh -c 'mkdir -p /etc/haproxy && cp /tmp/reemote-install-128476fe6cceb9c9/content /etc/haproxy/haproxy.cfg && chmod 644 /etc/haproxy/haproxy.cfg && rm -rf /tmp/reemote-install-128476fe6cceb9c9'
    ubuntu: Ensure HAProxy configuration mode. [no change: file /etc/haproxy/haproxy.cfg already exists]
    ubuntu: Ensure HAProxy is started and enabled on boot. [changed: haproxy.service not running (None), will start; haproxy.service not enabled, will enable]
        $ sudo systemctl start haproxy.service
        $ sudo systemctl enable haproxy.service
    barrier: configure done → 1 host notified
  wave 3
    ubuntu: Restart haproxy (handler) [changed: haproxy.service already running; haproxy.service will restart]
        $ sudo systemctl restart haproxy.service"""

UBUNTU_CONVERGED_TREE = """(root)
  wave 0
    ubuntu: Ensure HAProxy is installed. [no change: all packages present]
    barrier: FileExists → True
  wave 1
    barrier: haproxy -v → {'exit_status': 0, 'stdout': 'HA-Proxy version 2.9.5-1ubuntu3 2024/01/01\\nCopyright 2000-2024 HAProxy Technologies, Inc.\\n', 'stderr': ''}
  wave 2
    ubuntu: Ensure HAProxy is enabled (so init script will start it on Debian). [no change: content already up to date (/etc/default/haproxy)]
    ubuntu: Copy HAProxy configuration in place. [no change: content already up to date (/etc/haproxy/haproxy.cfg)]
    ubuntu: Ensure HAProxy configuration mode. [no change: file /etc/haproxy/haproxy.cfg already exists]
    ubuntu: Ensure HAProxy is started and enabled on boot. [no change: haproxy.service already running; haproxy.service already enabled]
    barrier: configure done → 0 hosts notified"""

ROCKY_FIRST_PASS_TREE = """(root)
  wave 0
    rocky: Ensure HAProxy is installed. [changed: 1 package(s) to install]
        $ sudo dnf install -y haproxy
    barrier: haproxy -v → {'exit_status': 0, 'stdout': 'HA-Proxy version 2.9.5-1ubuntu3 2024/01/01\\nCopyright 2000-2024 HAProxy Technologies, Inc.\\n', 'stderr': ''}
  wave 1
    rocky: Copy HAProxy configuration in place. [changed: content /etc/haproxy/haproxy.cfg differs, will install]
        $ scp <files install> -> /tmp/reemote-install-128476fe6cceb9c9/content
        $ sudo haproxy -f /tmp/reemote-install-128476fe6cceb9c9/content -c -q
        $ sudo sh -c 'mkdir -p /etc/haproxy && cp /tmp/reemote-install-128476fe6cceb9c9/content /etc/haproxy/haproxy.cfg && chmod 644 /etc/haproxy/haproxy.cfg && rm -rf /tmp/reemote-install-128476fe6cceb9c9'
    rocky: Ensure HAProxy configuration mode. [no change: file /etc/haproxy/haproxy.cfg already exists]
    rocky: Ensure HAProxy is started and enabled on boot. [changed: haproxy.service not running (None), will start; haproxy.service not enabled, will enable]
        $ sudo systemctl start haproxy.service
        $ sudo systemctl enable haproxy.service
    barrier: configure done → 1 host notified
  wave 2
    rocky: Restart haproxy (handler) [changed: haproxy.service already running; haproxy.service will restart]
        $ sudo systemctl restart haproxy.service"""

ROCKY_CONVERGED_TREE = """(root)
  wave 0
    rocky: Ensure HAProxy is installed. [no change: all packages present]
    barrier: haproxy -v → {'exit_status': 0, 'stdout': 'HA-Proxy version 2.9.5-1ubuntu3 2024/01/01\\nCopyright 2000-2024 HAProxy Technologies, Inc.\\n', 'stderr': ''}
  wave 1
    rocky: Copy HAProxy configuration in place. [no change: content already up to date (/etc/haproxy/haproxy.cfg)]
    rocky: Ensure HAProxy configuration mode. [no change: file /etc/haproxy/haproxy.cfg already exists]
    rocky: Ensure HAProxy is started and enabled on boot. [no change: haproxy.service already running; haproxy.service already enabled]
    barrier: configure done → 0 hosts notified"""


def _single_host(host: str) -> tuple[list[dict[str, Any]], dict[str, SimulatedHost]]:
    """One family's inventory entry, so the tree prints one host's lines."""
    inventory = [entry for entry in make_inventory() if entry["host"] == host]
    return inventory, make_hosts(inventory, defaults=True)


async def test_ubuntu_tree_snapshot():
    """The Ubuntu stream, pinned: two barriers, five requests, one restart."""
    inventory, hosts = _single_host("ubuntu")
    first = await run_role(inventory, hosts)

    assert first.tree(show_commands=True) == UBUNTU_FIRST_PASS_TREE
    assert waves(first, "ubuntu") == [0, 1, 2, 3]

    second = await run_role(inventory, hosts)
    assert second.tree(show_commands=True) == UBUNTU_CONVERGED_TREE
    assert waves(second, "ubuntu") == [0, 1, 2]
    assert changed_entries(second) == []


async def test_rocky_tree_snapshot():
    """The RedHat stream: the same shape, ``dnf``, no defaults edit, one wave less."""
    inventory, hosts = _single_host("rocky")
    first = await run_role(inventory, hosts)

    assert first.tree(show_commands=True) == ROCKY_FIRST_PASS_TREE
    assert waves(first, "rocky") == [0, 1, 2]

    second = await run_role(inventory, hosts)
    assert second.tree(show_commands=True) == ROCKY_CONVERGED_TREE
    assert waves(second, "rocky") == [0, 1]
    assert changed_entries(second) == []
