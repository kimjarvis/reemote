# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The RabbitMQ role (migrated from ``geerlingguy.rabbitmq``).
#
# Installs RabbitMQ on Ubuntu and RedHat hosts through the family's own package
# path: on Ubuntu the two ``deb1.rabbitmq.com`` repositories (Erlang and
# RabbitMQ, both signed by the vendor keyring), the ``apt_pin.j2`` Erlang
# version pin, an index refresh and the ``erlang`` plus version-pinned
# ``rabbitmq-server`` installs; on RedHat the distro ``erlang`` package, the
# vendor release-signing key imported into the rpm keyring, the release
# ``.rpm`` downloaded and installed from the staged path. The
# ``Ensure rabbitmq is started and enabled`` task closes both arms.
# :func:`rabbitmq` is the whole task list, :class:`RabbitmqVars` is
# ``defaults/main.yml``, bound from the inventory entry's ``rabbitmq`` role
# mapping by :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` or ``"RedHat"`` OS family -- the role's
# ``meta/main.yml`` names Fedora, Debian and Ubuntu, and its ``main.yml``
# dispatches ``setup-RedHat.yml``/``setup-Debian.yml`` on ``os_family``; there
# is no Alpine branch anywhere, so an off-target host returns before its first
# ``yield``, emitting no requests, no barriers and no log lines at all.
#
# The stream (design doc section 4) runs, per host:
#
# 0. ``fact(LinuxDistribution)`` -- the codename and distribution name the two
#    apt repository URLs interpolate, the Ubuntu-major gate for the ``man``
#    directory, and the RedHat family re-check (D1).
# 1. The family's setup arm, then the service task -- no barrier between them,
#    the driver applies each request before pulling the next. On RedHat the arm
#    opens with the ``erlang`` install and the ``control(files.fetch_url)`` key
#    read closes that request's wave (the elasticsearch shape); the key import,
#    the ``.rpm`` download and the ``dnf.rpm`` install follow in the closing
#    wave.
#
# Prerequisites: none beyond the OS package managers -- the role installs
# ``erlang`` itself (the distro package on RedHat, the pinned vendor package on
# Ubuntu), so no companion role is needed.
#
# Deviations from the Ansible role, all deliberate:
#
# * D1: the family guard is the body's opening ``if``, not a ``when=`` on the
#   two ``include_tasks``; the Debian arm migrates the role's Debian-family
#   path as exercised by its Ubuntu target (``meta/main.yml`` also lists
#   Debian, which the derived URLs would serve, but the batch targets Ubuntu),
#   and a host declared into the RedHat family is re-checked against the
#   gathered distribution (the docker/certbot precedent) -- the repository
#   URL, the man-directory gate and the whole setup arm key off it.
# * D2: the templated defaults (``rabbitmq_rpm``/``rabbitmq_rpm_url`` from the
#   version, ``rabbitmq_apt_repository``/``erlang_apt_repository`` from the
#   gathered distribution and release) become empty-string sentinels on
#   :class:`RabbitmqVars`, derived in :func:`rabbitmq_plan`; an explicit value
#   overrides, as in Ansible.
# * D3: ``apt_pin.j2``'s Jinja conditional renders as a plain f-string over the
#   validated dotted-digits version (the solr D5 int-tuple compare, so
#   ``3.12.2 >= 3.12.10`` reads false rather than lexicographically true); the
#   role needs no ``reemote[templates]`` extra. Ansible's template module runs
#   with ``trim_blocks`` on, so the rendered pin file carries no blank lines
#   around the conditional -- reproduced verbatim.
# * D4: ``deb822_repository`` maps to :func:`~reemote.modules.apt.sources_file`
#   one-for-one; the URL ``signed_by`` form fetches the ASCII-armored key
#   control-side and installs the repo-named ``/etc/apt/keyrings/<name>.asc``
#   itself (both vendor URLs were verified to serve armored text of the same
#   key), so no separate key-download request exists.
# * D5: ``rpm_key`` with a URL takes the control-side fetch route (D9 of the
#   elasticsearch migration): ``control(files.fetch_url, url)`` feeds the
#   armored text to :func:`~reemote.modules.dnf.key` as a stream, gated by the
#   pinned short id ``6026dfca`` -- the id both vendor URLs' key carries
#   (fingerprint ``0A9AF2115F4687BD29803A206B73A36E6026DFCA``, verified on the
#   controller). Ansible derived the id from the fetched key itself; the pin
#   reproduces that idempotence but must be updated if upstream rotates the
#   key. The fetch itself runs on every pass, as ``rpm_key`` did -- it too
#   downloaded the key before consulting the keyring.
# * D6: the ``get_url`` + ``yum`` pair becomes :func:`~reemote.modules.files.download_url`
#   (control-side fetch, binary body installed intact, content-idempotent while
#   the staged file survives) plus :func:`~reemote.modules.dnf.rpm` with the
#   ``package``/``version`` hint parsed from the staged filename, so a host
#   converges from the rpm database once ``/tmp`` is cleaned (issue #55).
# * D7: ``service`` maps to :func:`~reemote.modules.systemd.service` on both
#   families -- every supported Ubuntu and RHEL 7+ release ships systemd (the
#   solr D6 assumption); ``state: started``/``stopped`` becomes the
#   ``running`` axis, ``enabled`` passes through.
# * D8: ``handlers/main.yml``'s single ``restart rabbitmq`` handler is not
#   migrated: no task in either setup arm, the pin, or the service task
#   carries a ``notify``, so the handler never runs under Ansible either. With
#   no notification to read the role has no ``checkpoint``, and the final
#   service request rides the setup wave.
# """

import io
import re
from collections.abc import Generator
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator

from ..core import op
from ..hosts import Host
from ..modules import apt, dnf, files, systemd
from ..modules.server import LinuxDistribution
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, control, fact

# --- role constants (defaults/main.yml + the template) ------------------------

#: The families the role supports: ``meta/main.yml`` names Fedora, Debian and
#: Ubuntu, and ``main.yml`` carries ``os_family`` branches for the RedHat and
#: Debian families. There is no Alpine branch, so Alpine is off-target and
#: skipped whole by the body's guard (D1).
TARGET_FAMILIES = ("Ubuntu", "RedHat")

#: ``rabbitmq_rpm_gpg_url``: the RedHat ``rpm_key`` source.
DEFAULT_RPM_GPG_URL = "https://www.rabbitmq.com/rabbitmq-release-signing-key.asc"

#: ``rabbitmq_apt_gpg_url`` / ``erlang_apt_gpg_url``: the same vendor key,
#: published by fingerprint on the SKS keyserver the role's defaults name.
DEFAULT_APT_GPG_URL = (
    "https://keys.openpgp.org/vks/v1/by-fingerprint/0A9AF2115F4687BD29803A206B73A36E6026DFCA"
)

#: The short rpm key id of that key (fingerprint ``...6026DFCA``), pinned so
#: ``dnf.key`` gates the import on ``RpmGpgKeys`` (D5) -- the elasticsearch
#: precedent. Both vendor URLs were verified to serve the same armored key.
RABBITMQ_KEY_ID = "6026dfca"

#: The ``deb1.rabbitmq.com`` roots the templated repository defaults build on
#: (``defaults/main.yml``), per repository flavour.
APT_ROOT = "https://deb1.rabbitmq.com/rabbitmq-server"
ERLANG_APT_ROOT = "https://deb1.rabbitmq.com/rabbitmq-erlang"

#: The GitHub releases root ``rabbitmq_rpm_url`` defaults under.
RPM_URL_ROOT = "https://github.com/rabbitmq/rabbitmq-server/releases/download"

#: The ``apt_pin.j2`` destination and the version boundary of its one
#: conditional, with both Erlang pin versions (D3).
PIN_PATH = "/etc/apt/preferences.d/erlang"
PIN_BOUNDARY = (3, 12, 10)
PIN_MODERN_ERLANG = "1:26.2.5.9-1"
PIN_LEGACY_ERLANG = "1:25.3.2.18-1"

#: ``setup-Debian.yml`` task 1: the man directory whose absence breaks the
#: erlang postinst's ``mandb`` hook on modern Ubuntu (bugs.debian.org/863199).
MAN_PATH = "/usr/share/man/man1"

#: The lowest Ubuntu major the man-directory workaround applies to
#: (``distribution_major_version | int >= 18``).
MAN_MIN_MAJOR = 18

# --- variables ---------------------------------------------------------------


class RabbitmqVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``rabbitmq`` role mapping, so ``version`` there sets
    :attr:`version`. The model is frozen and hashable.

    The four fields whose Ansible defaults interpolate other variables or
    facts (:attr:`rpm`, :attr:`rpm_url`, :attr:`apt_repository`,
    :attr:`erlang_apt_repository`) use ``""`` as their *sentinel*: an empty
    value is derived by :func:`rabbitmq_plan` (D2), any explicit value wins
    exactly as a role-var override did.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``rabbitmq_daemon``: the service unit and package base name.
    daemon: str = "rabbitmq-server"
    #: ``rabbitmq_state``: the service task's ``state`` (D7).
    state: Literal["started", "stopped"] = "started"
    #: ``rabbitmq_enabled``: the service task's ``enabled``.
    enabled: bool = True
    #: ``rabbitmq_version``: dotted digits (one to three parts); it feeds the
    #: rpm filename, the apt version pin and the ``apt_pin.j2`` conditional
    #: boundary (D3).
    version: str = "3.12.2"
    #: ``rabbitmq_rpm``: ``""`` takes ``rabbitmq-server-<version>-1.el8.noarch.rpm``.
    rpm: str = ""
    #: ``rabbitmq_rpm_url``: ``""`` takes the GitHub release URL for
    #: :attr:`rpm` at tag ``v<version>``.
    rpm_url: str = ""
    #: ``rabbitmq_rpm_gpg_url``: the RedHat key source (D5).
    rpm_gpg_url: str = DEFAULT_RPM_GPG_URL
    #: ``rabbitmq_apt_repository``: ``""`` takes the ``deb1.rabbitmq.com``
    #: server URL for the gathered distribution and release (D2).
    apt_repository: str = ""
    #: ``rabbitmq_apt_gpg_url``: the Debian RabbitMQ repo key URL (D4).
    apt_gpg_url: str = DEFAULT_APT_GPG_URL
    #: ``erlang_apt_repository``: ``""`` takes the ``deb1.rabbitmq.com``
    #: erlang URL for the gathered distribution and release (D2).
    erlang_apt_repository: str = ""
    #: ``erlang_apt_gpg_url``: the Debian Erlang repo key URL (D4).
    erlang_apt_gpg_url: str = DEFAULT_APT_GPG_URL

    @field_validator("version")
    @classmethod
    def _version_is_dotted_digits(cls, value: str) -> str:
        """One to three numeric parts (D3): the ``3.12.10`` pin boundary and
        the ``<version>-1`` apt/rpm specs compare as int tuples, so an
        Ansible ``is version``-compatible string is required up front, at
        ``resolve_vars`` time rather than mid-deploy."""
        if not re.fullmatch(r"\d+(\.\d+){1,2}", value):
            raise ValueError(
                f"version {value!r} is not dotted digits (two or three numeric parts)"
            )
        return value

    @field_validator("daemon")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        """An empty service name is a typo, not 'unset'."""
        if not value:
            raise ValueError("must be a non-empty string")
        return value


# --- pure helpers ------------------------------------------------------------


def parse_version(version: str) -> tuple[int, ...]:
    """The validated dotted-digits string as an int tuple (D3).

    ``is version('3.12.10', '>=')`` comparisons become tuple compares; a
    two-part version reads zero-padded, so ``3.12`` equals ``3.12.0`` the way
    Ansible's padding did.
    """
    return tuple(int(part) for part in version.split("."))


def distribution_release(info: dict[str, Any]) -> str:
    """``ansible_facts.distribution_release`` from a LinuxDistribution read.

    Ubuntu's ``/etc/os-release`` carries ``VERSION_CODENAME`` (e.g.
    ``noble``); the fact upper-cases the os-release keys into
    ``release_meta``. A missing codename is a hard error -- the derived
    repository URL would name an empty path segment and apt would reject the
    source (the docker precedent).
    """
    codename = (info.get("release_meta") or {}).get("VERSION_CODENAME")
    if not codename:
        raise ValueError(
            "cannot read VERSION_CODENAME from the distribution facts "
            f"(release_meta={info.get('release_meta')!r}); the RabbitMQ and "
            "Erlang apt repository URLs need the release codename"
        )
    return str(codename)


def man_directory_gate(info: dict[str, Any]) -> bool:
    """``setup-Debian.yml`` task 1's ``when`` pair: Ubuntu and a major of at
    least 18. The fact's ``major`` may arrive as an int or int-string (the
    java precedent); a non-numeric or missing major reads as ``0``, skipping
    the workaround just as Ansible's ``| int`` comparison did below 18.
    """
    if str(info.get("name")) != "Ubuntu":
        return False
    try:
        major = int(info.get("major"))
    except (TypeError, ValueError):
        major = 0
    return major >= MAN_MIN_MAJOR


def apt_pin_content(version: str) -> str:
    """``templates/apt_pin.j2`` rendered control-side (D3).

    The template's one conditional picks the Erlang version pinned to
    priority 1001; Ansible's template module trims the newline after a block
    tag, so the file has no blank lines. The trailing comment line is the
    template's own first line, kept verbatim.
    """
    pinned = (
        PIN_MODERN_ERLANG
        if parse_version(version) >= PIN_BOUNDARY
        else PIN_LEGACY_ERLANG
    )
    return (
        "# https://www.rabbitmq.com/docs/which-erlang\n"
        "Package: erlang*\n"
        f"Pin: version {pinned}\n"
        "Pin-Priority: 1001\n"
    )


def rpm_identity(filename: str) -> tuple[str, str]:
    """``NAME`` and ``VERSION-RELEASE`` of an ``NAME-VERSION-RELEASE.ARCH.rpm``.

    The ``dnf.rpm`` convergence hint (D6), parsed from the staged filename
    the plan was derived from: ``rabbitmq-server-3.12.2-1.el8.noarch.rpm``
    becomes ``("rabbitmq-server", "3.12.2-1.el8")`` -- the exact string the
    ``RpmPackage`` fact reports for the installed package. The name may carry
    hyphens, so the split is from the right.
    """
    stem = rem = filename.removesuffix(".rpm")
    if "." in stem:
        rem = stem.rsplit(".", 1)[0]  # drop the arch
    parts = rem.rsplit("-", 2)
    if len(parts) != 3 or not parts[0]:
        raise ValueError(
            f"rpm filename {filename!r} is not NAME-VERSION-RELEASE.ARCH.rpm; "
            "cannot derive the dnf.rpm convergence hint (set rpm_url to a "
            "standardly named file or override rpm)"
        )
    name, version, release = parts
    return name, f"{version}-{release}"


@dataclass(frozen=True)
class RabbitmqPlan:
    """One host's resolved install targets: every path, URL, name and pinned
    string the stream builds its requests from, frozen after the D2 defaults
    resolve."""

    daemon: str
    service_running: bool
    service_enabled: bool
    make_man_directory: bool
    erlang_uri: str
    erlang_keyring_url: str
    rabbitmq_uri: str
    rabbitmq_keyring_url: str
    codename: str
    pin_content: str
    apt_spec: str
    rpm_url: str
    rpm_path: str
    rpm_package: str
    rpm_version: str
    rpm_gpg_url: str


def rabbitmq_plan(hv: RabbitmqVars, info: dict[str, Any], family: str) -> RabbitmqPlan:
    """Freeze the per-host targets from the resolved vars and the gathered distribution.

    Reproduces the role's variable derivations, per family: the templated
    repository URLs from the lower-cased ``distribution`` and the release
    codename (D2), the man-directory ``when`` pair, the ``apt_pin.j2`` render
    (D3) and the rpm filename/URL pair with its ``dnf.rpm`` hint (D6). Only
    the fields the family's arm reads are computed strictly: the codename is
    required on the Debian side (its URL needs it when not overridden),
    while RedHat never reads it.
    """
    is_redhat = family == "RedHat"
    version = hv.version
    rpm_filename = hv.rpm or f"rabbitmq-server-{version}-1.el8.noarch.rpm"
    rpm_url = hv.rpm_url or f"{RPM_URL_ROOT}/v{version}/{rpm_filename}"
    rpm_package, rpm_version = rpm_identity(rpm_filename)
    if is_redhat:
        # No Suites/URL segments to feed: the codename and the derived apt
        # pair are unread, and the man-directory workaround is a Debian task.
        codename = ""
        erlang_uri = rabbitmq_uri = ""
        make_man = False
    else:
        codename = distribution_release(info)
        distribution = str(info.get("name") or "").lower()
        if not distribution:
            raise ValueError(
                "cannot read the distribution name from the distribution facts "
                f"(name={info.get('name')!r}); the RabbitMQ and Erlang apt "
                "repository URLs need it"
            )
        erlang_uri = hv.erlang_apt_repository or f"{ERLANG_APT_ROOT}/{distribution}/{codename}"
        rabbitmq_uri = hv.apt_repository or f"{APT_ROOT}/{distribution}/{codename}"
        make_man = man_directory_gate(info)
    return RabbitmqPlan(
        daemon=hv.daemon,
        service_running=hv.state == "started",
        service_enabled=hv.enabled,
        make_man_directory=make_man,
        erlang_uri=erlang_uri,
        erlang_keyring_url=hv.erlang_apt_gpg_url,
        rabbitmq_uri=rabbitmq_uri,
        rabbitmq_keyring_url=hv.apt_gpg_url,
        codename=codename,
        pin_content=apt_pin_content(version),
        apt_spec=f"rabbitmq-server={version}-1",
        rpm_url=rpm_url,
        rpm_path=f"/tmp/{rpm_filename}",
        rpm_package=rpm_package,
        rpm_version=rpm_version,
        rpm_gpg_url=hv.rpm_gpg_url,
    )


# --- the stage deploys --------------------------------------------------------


def debian_setup(plan: RabbitmqPlan) -> Deploy:
    """``tasks/setup-Debian.yml``, task for task, in the file's own order.

    The man-directory request carries the task's ``when`` pair as the plan's
    gate (D1); the two ``deb822_repository`` tasks are ``apt.sources_file``
    requests with the URL ``signed_by`` form (D4), which installs
    ``/etc/apt/keyrings/erlang.asc`` and ``/etc/apt/keyrings/rabbitmq.asc``
    itself; the pin template is the pre-rendered ``files.install`` (D3), root
    owner/group/mode verbatim from the task; ``apt: update_cache=true`` is the
    stateless ``apt.update`` -- like Ansible's task without
    ``cache_valid_time`` it refreshes and reports a change on every run; the
    two package tasks are plain installs, the RabbitMQ one carrying the
    ``name=version`` pin spelling (the ``-1`` Debian revision of
    ``rabbitmq-server={{ rabbitmq_version }}-1``).
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if plan.make_man_directory:
            yield op(
                files.directory,
                name="Ensure 'man' directory exists.",
                path=MAN_PATH,
                mode="0755",
                recursive=True,
                sudo=True,
            )
        yield op(
            apt.sources_file,
            name="Add Erlang repository",
            filename="erlang",
            types="deb",
            uris=(plan.erlang_uri,),
            suites=(plan.codename,),
            components=("main",),
            signed_by=plan.erlang_keyring_url,
            sudo=True,
        )
        yield op(
            apt.sources_file,
            name="Add RabbitMQ repository",
            filename="rabbitmq",
            types="deb",
            uris=(plan.rabbitmq_uri,),
            suites=(plan.codename,),
            components=("main",),
            signed_by=plan.rabbitmq_keyring_url,
            sudo=True,
        )
        yield op(
            files.install,
            name="Setup Erlang version pin",
            content=plan.pin_content,
            dest=PIN_PATH,
            user="root",
            group="root",
            mode="0644",
            sudo=True,
        )
        yield op(apt.update, name="Update apt cache.", sudo=True)
        yield op(
            apt.packages,
            name="Ensure erlang is installed.",
            packages=("erlang",),
            present=True,
            sudo=True,
        )
        yield op(
            apt.packages,
            name="Ensure RabbitMQ is installed.",
            packages=(plan.apt_spec,),
            present=True,
            sudo=True,
        )

    return deploy


def redhat_setup(plan: RabbitmqPlan) -> Deploy:
    """``tasks/setup-RedHat.yml``, task for task, in the file's own order.

    The distro ``erlang`` install comes first (upstream order -- it needs no
    vendor repository). The ``rpm_key`` task becomes the leading
    ``control(files.fetch_url)`` barrier feeding ``dnf.key`` the armored key
    as a stream, gated on the pinned short id (D5); the barrier closes the
    ``erlang`` wave, so the import lands after the distro package, as the
    task list did. ``get_url`` is ``files.download_url`` (control-side fetch,
    binary body, the default ``0644`` the task's ``/tmp`` target needs for
    its sha1 read-back) and ``yum: name=/tmp/...`` is ``dnf.rpm`` with the
    filename-derived convergence hint (D6), so a cleaned ``/tmp`` still
    answers "installed" from the rpm database.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            dnf.packages,
            name="Ensure erlang is installed.",
            packages=("erlang",),
            present=True,
            sudo=True,
        )
        key_text = yield control(files.fetch_url, plan.rpm_gpg_url, preview="")
        # Built here, once per host, in the driver's single pass: a stream is
        # hashable but identity-compared, and module level would share one
        # consumed stream across hosts (model rule 3, D5).
        yield op(
            dnf.key,
            name="Add GPG keys.",
            src=io.BytesIO(key_text.encode("utf-8")),
            keyid=RABBITMQ_KEY_ID,
            sudo=True,
        )
        yield op(
            files.download_url,
            name="Download RabbitMQ package.",
            url=plan.rpm_url,
            dest=plan.rpm_path,
            mode="0644",
            sudo=True,
        )
        yield op(
            dnf.rpm,
            name="Ensure RabbitMQ is installed.",
            src=plan.rpm_path,
            package=plan.rpm_package,
            version=plan.rpm_version,
            sudo=True,
        )

    return deploy


def ensure_service(plan: RabbitmqPlan) -> Deploy:
    """``main.yml``'s closing task: started (or stopped) and enabled (D7).

    One request; the unit name is :attr:`RabbitmqVars.daemon`, which doubles
    as the package's service name upstream (``rabbitmq-server``).
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            systemd.service,
            name="Ensure rabbitmq is started and enabled (if configured).",
            service=plan.daemon,
            running=plan.service_running,
            enabled=plan.service_enabled,
            sudo=True,
        )

    return deploy


# --- the role ----------------------------------------------------------------


def rabbitmq(v: VarsSet[RabbitmqVars]) -> Deploy:
    """Install and configure RabbitMQ on Ubuntu and RedHat hosts.

    Args:
        v: The role's resolved variables, one :class:`RabbitmqVars` per host
            (``resolve_vars(RabbitmqVars, "rabbitmq", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`. It publishes no outputs -- no
        other role consumes them -- so it returns ``None`` on every path,
        including the family guard's early return.

    Raises:
        ValueError: ``version`` is not dotted digits, an Ubuntu host's
            distribution facts carry no ``VERSION_CODENAME`` or no name (the
            repository URLs would render empty), a declared-RedHat host
            gathers a distribution outside the RedHat family, or an
            overridden ``rpm`` name is not ``NAME-VERSION-RELEASE.ARCH.rpm``
            (the ``dnf.rpm`` hint cannot derive). Each is raised in the body,
            after the ``LinuxDistribution`` barrier and before any request it
            would gate, so nothing is half-applied. A bad ``version`` raises
            during variable resolution instead, before any host is contacted.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if host.family not in TARGET_FAMILIES:
            return None
        hv = v.for_host(host)

        # Wave 0: the distribution read the repository URLs, the man gate and
        # the RedHat re-check key off (D1).
        info = yield fact(LinuxDistribution)
        if host.family == "RedHat" and info.get("family") != "RedHat":
            raise ValueError(
                f"{host.name}: declared RedHat family but the distribution is "
                f"{info.get('name')!r} (family {info.get('family')!r}) -- "
                "check the inventory family"
            )
        plan = rabbitmq_plan(hv, info, host.family)

        # The setup wave(s): the family's own arm, then the service task. On
        # Ubuntu one wave carries everything (no barrier between requests --
        # the driver applies in yield order); on RedHat the key-fetch control
        # barrier splits the arm at the task the fetch feeds.
        if host.family == "RedHat":
            yield from redhat_setup(plan)(host)
        else:
            yield from debian_setup(plan)(host)
        yield from ensure_service(plan)(host)

        return None

    return deploy


__all__ = [
    "RabbitmqVars",
    "rabbitmq",
]
