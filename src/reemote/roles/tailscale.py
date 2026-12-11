# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The Tailscale role (migrated from ``artis3n.tailscale.machine``).
#
# Installs, authenticates and connects a Tailscale node on Ubuntu and RedHat
# hosts -- or removes it -- as one resumable deploy. The role brings the whole
# ``machine`` task list: the vendor package repository (the apt tree keyed by the
# Ubuntu release *codename*, the RPM tree by the enterprise-linux *major*
# version), the ``tailscale`` package, the ``tailscaled`` systemd unit, the node
# authentication and connection, and the uninstall path. :func:`tailscale` is the
# task list; :class:`TailscaleVars` is ``defaults/main.yml``, bound from the
# inventory entry's ``tailscale`` role mapping by
# :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` and ``"RedHat"`` OS families. The role's
# Debian-family (Debian, Pop!_OS, OSMC, Mint), Fedora, openSUSE and Arch branches
# and its Alpine/OpenRC leg are out of scope, so their ``include_vars`` tables
# collapse to the two frozen repository constants below, selected by the body's
# ``host.family`` switch, and an off-target host returns before its first
# ``yield`` -- no requests, no barriers, no log lines.
#
# The ``present``/``latest`` stream carries two barriers (design doc section 5.7):
#
# 0. ``fact(LinuxDistribution)`` -- only while binaries are managed: the release
#    segment the vendor repository URL interpolates, and the only proof that the
#    declared family matches the machine.
# 1. the requests -- repository, package, daemon unit, authentication, connection
#    -- all in one wave, the driver applying each before it pulls the next (the
#    ``repo_epel`` precedent: no barrier is needed between the package install and
#    the ``tailscaled`` start, because the unit exists by the time the service
#    request runs), closed by the ``fact(TailscaleStatus)`` barrier that reads the
#    node back for the outputs and the connected assertion.
#
# The ``absent`` stream is a single request wave -- stop the daemon, remove the
# package and the repository, delete the state trees -- and reads nothing.
#
# :func:`tailscale` returns :class:`TailscaleOutputs` on every path, including the
# family guard's early return, because a composing role captures it with
# ``out = yield from scoped("tailscale", tailscale(v))(host)`` (design doc
# sections 9 and 10.5).
#
# Deviations from the Ansible role, all deliberate:
#
# * **D1** the host-family guard is the body's opening ``if``, not a ``when=`` on
#   every request; a host outside the two families emits nothing at all.
# * **D2** :attr:`TailscaleVars.state` defaults to ``"present"``, not the role's
#   ``"latest"``: ``dnf.packages`` reports a change on every run for ``latest``
#   (there is no upgradable-package fact yet), so only ``present`` converges. An
#   explicit ``latest`` still upgrades on the apt path.
# * **D3** ``tailscale_args`` is unsupported: the ``tailscale`` module
#   authenticates through a fixed spool-and-install command, so there is no channel
#   for arbitrary ``tailscale up`` arguments. It is a forbidden extra, not silently
#   dropped. The two flags operators reached through it most often -- ``--hostname``
#   and ``--login-server`` -- are instead surfaced as first-class
#   :attr:`TailscaleVars.hostname`/:attr:`~TailscaleVars.login_server` params, which
#   have no variable of their own upstream (no ``tailscale_args`` value set).
# * **D4** ``tailscale_up_timeout`` and the ``async``/``poll``/``register`` on the
#   ``up`` task are dropped: reemote is fail-fast, the operation returns once the
#   command has run, and a transient failure aborts the run for the operator to
#   re-run.
# * **D5** ``tailscale_oauth_ephemeral``/``_preauthorized`` do not build query
#   parameters on the CLI: those are properties of the auth key, so the operator
#   supplies an OAuth key that already carries them and the spool transports it.
# * **D6** the ``state.j2`` SHA256 idempotency file, the XDG state directory and
#   its README are dropped: reemote reconciles authentication on the live
#   :class:`~reemote.modules.tailscale.TailscaleStatus` fact, not on a stamp file,
#   so a node already ``Running`` is a no-op without any recorded key hash.
# * **D7** the ``facts.yml`` whois/ipv4/ipv6/version registered outputs become the
#   :class:`TailscaleOutputs` read back from that one status fact. IPv4/IPv6 and
#   the tailnet are covered; ``tailscale whois`` (hostname, services, tags) and the
#   CLI version string are not modelled by the fact, so they are scoped out (a
#   feature-only gap on the non-default ``whois`` path, not a blocker).
# * **D8** the ``Confirm Tailscale is Connected`` handler is a ``fact`` barrier plus
#   an online assertion, not a ``checkpoint``/handler: the role has no config file
#   whose change should restart anything, so there is no fan-in to notify -- the
#   ``up`` task's handler was only ever a post-condition read.
# * **D9** ``insecurely_log_authkey``, ``auth_key_in_state`` and ``verbose`` are
#   carried but inert (reemote never logs the spooled key and has no per-request
#   verbosity); ``release_stability`` is frozen to ``"stable"`` because the role's
#   unstable branch is out of scope.
# * **D10** the uninstall ``tailscale logout`` step is replaced by the package
#   purge plus state-tree removal: reemote has no logout operation, and the node
#   identity (which a logout would clear) goes with ``/var/lib/tailscale``.
# """

from collections.abc import Generator
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from ..core import op
from ..hosts import Host
from ..modules import apt, dnf, files, systemd
from ..modules import tailscale as ts
from ..modules.server import LinuxDistribution
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, fact

# --- role constants (defaults/main.yml + vars/<family>.yml, both targets) -----

#: ``tailscale_package`` / ``tailscale_service``, identical in every repo. A
#: module-level tuple keeps the request kwargs hashable and stable across waves.
TAILSCALE_PACKAGE = ("tailscale",)
TAILSCALE_SERVICE = "tailscaled"

#: The vendor's apt repository, keyed by Ubuntu release codename. The per-
#: codename ``.gpg`` files are served ASCII-armored, which is what the URL
#: ``signed_by`` installs beside the ``.sources`` file.
APT_REPO_FILENAME = "tailscale-stable"
APT_REPO_URI = "https://pkgs.tailscale.com/stable/ubuntu"

#: The same vendor in dnf's grammar, keyed by enterprise-linux major version;
#: ``$basearch`` is expanded by dnf on the host.
DNF_REPO_ID = "tailscale-stable"
DNF_REPO_URI = "https://pkgs.tailscale.com/stable/rhel"

#: The daemon's own trees, which no package owns: the state directory (node
#: identity included) and the socket directory under ``/run``. The uninstall
#: path removes both; a host that never ran the daemon sends nothing.
STATE_DIR = "/var/lib/tailscale"
RUNTIME_DIR = "/var/run/tailscale"

#: The families the role runs on; anything else returns before its first
#: ``yield`` and emits no requests, no barriers and no log lines (D1).
TARGET_FAMILIES = ("Ubuntu", "RedHat")


class TailscaleVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``tailscale`` role mapping, so ``auth_key`` there sets
    :attr:`auth_key`. The model is frozen, so it stays hashable while the
    factory closes over it (:class:`~reemote.rolevars.VarsSet`).

    ``insecurely_log_authkey``, ``auth_key_in_state`` and ``verbose`` are
    accepted and inert (D9); ``tailscale_args`` is *not* a field -- it is a
    forbidden extra, because ``ensure_authenticated`` has no arbitrary-argument
    channel (D3). ``hostname`` and ``login_server`` are reemote additions: the
    ``--hostname``/``--login-server`` flags the role could only pass through the
    unsupported ``tailscale_args`` (D3).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: Literal["present", "latest", "absent"] = "present"
    auth_key: str = ""
    hostname: str | None = None
    login_server: str | None = None
    advertise_tags: tuple[str, ...] = ()
    up_skip: bool = False
    manage_binaries_skip: bool = False
    release_stability: Literal["stable"] = "stable"
    insecurely_log_authkey: bool = False
    auth_key_in_state: bool = True
    verbose: bool = False


@dataclass(frozen=True)
class TailscaleOutputs:
    """One host's post-run node status, published for a composing role.

    Read from the single :class:`~reemote.modules.tailscale.TailscaleStatus`
    fact the body parks on at the end of a ``present`` run. The ``absent`` path
    and the family guard's early return carry the defaults (an empty record),
    since they read no node state.
    """

    backend_state: str = ""
    online: bool = False
    current_tailnet: str = ""
    tailscale_ips: tuple[str, ...] = ()


# --- pure helpers -------------------------------------------------------------


def ubuntu_codename(host: str, info: dict[str, Any]) -> str:
    """The release codename the apt tree is keyed by, or a hard error.

    Ubuntu's ``/etc/os-release`` carries ``VERSION_CODENAME``, which the fact
    surfaces in ``release_meta``. An empty segment would render a repository apt
    rejects, so the host is named in the error.
    """
    codename = (info.get("release_meta") or {}).get("VERSION_CODENAME")
    if not codename:
        raise ValueError(
            f"{host}: cannot read VERSION_CODENAME from the distribution facts "
            f"(release_meta={info.get('release_meta')!r}); the Tailscale apt "
            "repository is keyed by the Ubuntu release codename"
        )
    return str(codename)


def redhat_major(host: str, info: dict[str, Any]) -> str:
    """The enterprise-linux major version the RPM tree is keyed by, or an error.

    The fact's ``major`` may arrive as an int or an int-string; the vendor
    publishes one tree per bare major, so the leading dotted segment is used.
    """
    major = str(info.get("major") or "").split(".")[0]
    if not major.isdigit():
        raise ValueError(
            f"{host}: cannot read a numeric major version from the distribution "
            f"facts (major={info.get('major')!r}); the Tailscale RPM repository "
            "is keyed by the enterprise-linux major version"
        )
    return major


def repository_segment(host: str, family: str, info: dict[str, Any]) -> str:
    """The per-family URL segment the vendor repository interpolates."""
    if family == "Ubuntu":
        return ubuntu_codename(host, info)
    return redhat_major(host, info)


# --- sub-deploys (one resumable generator body each) --------------------------


def manage_binaries(family: str, segment: str) -> Deploy:
    """The role's per-family repository add and package install.

    Two requests, no barrier between them: ``apt.sources_file``/``dnf.repo``
    write the vendor repository, then the ``*.packages`` request installs the
    client from it. Every write touches root-owned state, hence ``sudo=True``.
    """

    def deploy(host: Host) -> Generator[StageItem, Any, Any]:
        if family == "Ubuntu":
            yield op(
                apt.sources_file,
                name="Add the Tailscale repository",
                filename=APT_REPO_FILENAME,
                types="deb",
                uris=APT_REPO_URI,
                suites=segment,
                components=("main",),
                signed_by=f"{APT_REPO_URI}/{segment}.gpg",
                update_cache=True,
                sudo=True,
            )
            yield op(
                apt.packages,
                name="Install tailscale",
                packages=TAILSCALE_PACKAGE,
                sudo=True,
            )
        else:
            yield op(
                dnf.repo,
                name="Add the Tailscale repository",
                src=DNF_REPO_ID,
                baseurl=f"{DNF_REPO_URI}/{segment}/$basearch",
                description="Tailscale stable",
                gpgkey=f"{DNF_REPO_URI}/{segment}/repo.gpg",
                repo_gpgcheck=True,
                sudo=True,
            )
            yield op(
                dnf.packages,
                name="Install tailscale",
                packages=TAILSCALE_PACKAGE,
                sudo=True,
            )

    return deploy


def start_daemon() -> Deploy:
    """The role's ``systemd`` task: enable and start ``tailscaled``.

    A single request in the same wave as the package install; the unit exists
    by the time ``systemd.service`` reads it (the driver applied the install
    request first), so a fresh host comes up and a converged one plans no
    change. Root owns the unit, hence ``sudo=True``.
    """

    def deploy(host: Host) -> Generator[StageItem, Any, Any]:
        yield op(
            systemd.service,
            name="Start the Tailscale daemon",
            service=TAILSCALE_SERVICE,
            running=True,
            enabled=True,
            sudo=True,
        )

    return deploy


def authenticate(hv: TailscaleVars) -> Deploy:
    """The role's ``tailscale up`` task, expressed as the two shipped operations.

    ``ensure_authenticated`` spools the auth key to a private file (never argv,
    never a log) and runs ``tailscale up --authkey=file:<spool>`` only when the
    node is not already ``Running``; the follow-up ``ensure_connection_state``
    brings an already-authenticated-but-disconnected node up. The spool-and-
    install channel has no arbitrary-argument or timeout path (D3/D4), and the
    OAuth ``ephemeral``/``preauthorized`` flags ride inside the key the operator
    supplies (D5).
    """

    def deploy(host: Host) -> Generator[StageItem, Any, Any]:
        yield op(
            ts.ensure_authenticated,
            name="Authenticate the Tailscale node",
            auth_key=hv.auth_key or None,
            hostname=hv.hostname,
            login_server=hv.login_server,
            advertise_tags=hv.advertise_tags,
            sudo=True,
        )
        yield op(
            ts.ensure_connection_state,
            name="Connect the Tailscale node",
            present=True,
            sudo=True,
        )

    return deploy


def uninstall(family: str) -> Deploy:
    """The role's ``tasks/uninstall.yml`` (state ``absent``), one request wave.

    The mirror of the install path spelled against the family's own words: stop
    and disable the unit, purge the package, remove the vendor repository (the
    apt leg takes its managed keyring with ``signed_by``, the dnf leg just the
    ``.repo``), then delete the daemon's state trees. Every step is idempotent
    on its own fact, so a host that never carried Tailscale sends nothing; the
    ``files.directory`` removals tolerate an absent path. There is no logout
    operation, so the node identity goes with the state directory (D10).
    """

    def deploy(host: Host) -> Generator[StageItem, Any, Any]:
        yield op(
            systemd.service,
            name="Stop the Tailscale daemon",
            service=TAILSCALE_SERVICE,
            running=False,
            enabled=False,
            sudo=True,
        )
        if family == "Ubuntu":
            yield op(
                apt.packages,
                name="Remove tailscale",
                packages=TAILSCALE_PACKAGE,
                present=False,
                purge=True,
                sudo=True,
            )
            yield op(
                apt.sources_file,
                name="Remove the Tailscale repository",
                filename=APT_REPO_FILENAME,
                present=False,
                signed_by=APT_REPO_URI,
                update_cache=True,
                sudo=True,
            )
        else:
            yield op(
                dnf.packages,
                name="Remove tailscale",
                packages=TAILSCALE_PACKAGE,
                present=False,
                sudo=True,
            )
            yield op(
                dnf.repo,
                name="Remove the Tailscale repository",
                src=DNF_REPO_ID,
                present=False,
                sudo=True,
            )
        yield op(
            files.directory,
            name="Remove the Tailscale state directory",
            path=STATE_DIR,
            present=False,
            sudo=True,
        )
        yield op(
            files.directory,
            name="Remove the Tailscale socket directory",
            path=RUNTIME_DIR,
            present=False,
            sudo=True,
        )

    return deploy


# --- the role -----------------------------------------------------------------


def tailscale(v: VarsSet[TailscaleVars]) -> Deploy:
    """Install, authenticate and connect Tailscale on Ubuntu/RedHat, or remove it.

    Args:
        v: The role's resolved variables, one :class:`TailscaleVars` per host
            (``resolve_vars(TailscaleVars, "tailscale", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves` that returns
        :class:`TailscaleOutputs` for every host it runs -- including a host
        outside the target families and an ``absent`` teardown, whose outputs
        carry the empty defaults.

    Raises:
        ValueError: ``state`` is ``present``/``latest``, ``up_skip`` is false and
            no ``auth_key`` is set (the role's auth-key gate); the distribution
            facts carry no usable repository segment; or the node is not
            ``Running`` after ``up`` (the ``Confirm Tailscale is Connected``
            assertion, D8). Each is raised after the barriers that produce it and
            before any further request runs.
    """

    def deploy(host: Host) -> Generator[StageItem, Any, TailscaleOutputs]:
        hv = v.for_host(host)
        if host.family not in TARGET_FAMILIES:
            # The outputs still have to be published: a composing role captures
            # this return value with `yield from` (§17.2).
            return TailscaleOutputs()
        family = host.family

        if hv.state == "absent":
            yield from uninstall(family)(host)
            return TailscaleOutputs()

        # The role's auth-key gate: absent and up_skip may run without a key,
        # a genuine connect cannot (interactive browser login has no
        # non-interactive mapping here).
        if not hv.up_skip and not hv.auth_key:
            raise ValueError(
                f"{host.name}: state is {hv.state!r} but no auth_key is set; "
                "provide tailscale.auth_key, or set up_skip to leave the node "
                "logged out"
            )

        if not hv.manage_binaries_skip:
            # The repository URL segment lives on the host, not the inventory.
            distro = yield fact(LinuxDistribution)
            segment = repository_segment(host.name, family, distro)
            yield from manage_binaries(family, segment)(host)

        yield from start_daemon()(host)

        if not hv.up_skip:
            yield from authenticate(hv)(host)

        # Read the node back: this is the outputs source *and* the role's
        # "Confirm Tailscale is Connected" handler (D8), expressed as a fact the
        # body parks on rather than a service restart there is no need for.
        status = yield fact(ts.TailscaleStatus, sudo=True)
        if not hv.up_skip and status.get("backend_state") != "Running":
            raise ValueError(
                f"{host.name}: Tailscale is not connected after up "
                f"(backend_state={status.get('backend_state')!r})"
            )
        return TailscaleOutputs(
            backend_state=status.get("backend_state", ""),
            online=bool(status.get("online")),
            current_tailnet=status.get("current_tailnet", ""),
            tailscale_ips=tuple(status.get("tailscale_ips") or ()),
        )

    return deploy


__all__ = [
    "TailscaleOutputs",
    "TailscaleVars",
    "tailscale",
]
