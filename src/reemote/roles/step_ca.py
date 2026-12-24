# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The step_ca role (migrated from ``maxhoesel.smallstep.step_ca``).
#
# Runs a Smallstep certificate authority on Ubuntu and RedHat hosts by wrapping
# the :mod:`reemote.modules.step_ca` operations into one resumable deploy: the
# download prerequisites, the ``step`` service account, the pinned ``step`` and
# ``step-ca`` release archives, the CA password file, the ``STEPPATH`` directory
# layout, the ``.step`` symlink ``step`` uses to find its config, a one-time
# ``step ca init``, and the running/enabled ``step-ca.service`` unit -- with the
# role's ``restart step-ca`` handler fired when a fresh binary lands.
# :func:`step_ca` is the whole task list and :class:`StepCaVars` is
# ``defaults/main.yml``, bound from the inventory's ``step_ca`` role mapping by
# :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` or ``"RedHat"`` OS family (both carry
# systemd). A host outside the target family (Alpine's OpenRC, which has no unit
# manager for ``configure_service``) returns before its first ``yield`` with an
# empty :class:`StepCaOutputs` and emits no requests, no barriers and no log
# lines at all.
#
# The stream is one deploy body. A ``control`` fetch resolves the literal
# ``latest`` version from the ``smallstep/certificates`` GitHub releases API, and
# two more ``control`` fetches pull each repository's published ``checksums.txt``
# so the ``install_binaries`` digests are derived rather than hand-pinned. The
# task requests -- prerequisites, account, binaries, password, directories,
# symlink, init, service -- then share the next wave, which
# ``checkpoint("configure done")`` closes: ``changed_hosts`` reads whether the
# binary install changed and selects the hosts for the ``restart step-ca``
# handler, exactly the role's ``notify``. Wave counts are host-dependent: a
# pinned version skips the releases lookup, and a converged host whose binaries
# already report the wanted version makes ``install_binaries`` self-silent, so no
# notification fires and the handler wave does not exist.
#
# Deviations from the Ansible role, all deliberate:
#
# * **D1** the collection's platform list freezes to the ``("Ubuntu", "RedHat")``
#   family guard; Alpine's OpenRC has no ``systemctl`` for ``configure_service``,
#   and the role ships no ``vars/<OS>.yml`` -- ``defaults/main.yml`` is its only
#   variable file, so the defaults are the frozen module constants.
# * **D2** ``run_once: true`` + ``delegate_to: localhost`` on the releases API
#   becomes a per-host ``control`` barrier; the ``retries: 3``/``delay: 5`` loop
#   is dropped -- an unreachable API raises ``OSError`` out of the deploy.
# * **D3** the role shipped no archive digests (its ``unarchive`` verified
#   nothing), but reemote's ``install_binaries`` requires two ``sha256`` digests:
#   they are fetched control-side from each repo's published ``checksums.txt``
#   (the ``<sha256>  <filename>`` rows) and parsed by :func:`parse_checksums`.
#   This is the version-resolution precedent (D2) extended to auto-derive digests.
# * **D4** ``step`` and ``step-ca`` are coupled to ONE version, resolved from the
#   ``certificates`` repo: ``install_binaries`` expands ``{version}`` in both
#   archive URLs. The collection let the included ``step_cli`` role resolve the
#   CLI's own latest, and its ``step_cli_install`` gate is carried here as inert
#   (the operation always installs both binaries).
# * **D5** the ``restorecon`` task (RedHat, SELinux-enabled, version-gated) is not
#   reproduced: reemote's ``selinux.restorecon`` is deliberately stateless (it
#   always reports a change), so an unconditional call inside the self-gating
#   install wave would break the role's idempotence, and the operation installs
#   via ``install -m 0755`` into ``/usr/local/bin`` (not ``/usr/bin``).
# * **D6** a single CA password file: the role writes a root password (for init)
#   and a separate intermediate password (for the service, defaulted from the
#   root one in ``check.yml``); ``step_ca`` models one ``password_file`` used by
#   both ``initialize_ca`` and ``configure_service``, so the role writes
#   :attr:`StepCaVars.root_password` there once and never removes temp files.
# * **D7** DNS subject alternative names: the role interpolated
#   ``ansible_facts.fqdn``/``default_ipv4``/``default_ipv6``; here
#   :attr:`StepCaVars.dns_names` is a plain tuple (default ``("localhost",)``)
#   that a composing role builds from host facts.
# * **D8** the initial provisioner: the role inits a throwaway ``tmp_provisioner``
#   and removes it after changing the key passwords; ``initialize_ca`` seeds the
#   real named provisioner (:attr:`StepCaVars.provisioner_name`, default
#   ``"admin"``) directly, so there is no remove-provisioner step.
# * **D9** the unit file is ``step_ca.configure_service``'s hardened render, not
#   the collection's ``step-ca.service.j2`` (different ``ExecStart``/STEPPATH,
#   the ``ConditionFileNotEmpty`` lines, the sandbox set); ``bind_capability`` is
#   the only unit knob the role exposes.
# * **D10** the opt-in branches -- existing root/key import, ``--ssh``, and the
#   RA ``--ra``/``--issuer``/``--credentials-file`` trio -- are scoped out;
#   :attr:`StepCaVars.ssh` is carried inert so an existing inventory still binds.
# * **D11** the ``restart step-ca`` handler is modelled in-stream:
#   ``changed_hosts(yield checkpoint("configure done"), (INSTALL_NAME,))`` selects
#   the hosts whose binary install changed, then ``service_handler`` restarts
#   ``step-ca``. ``configure_service`` still restarts on a unit-file change on its
#   own -- the two triggers are the role's binary-install ``notify`` and its
#   ``systemd`` task, kept distinct.
# * **D12** the ``tempfile`` download directory and the ``always`` cleanup of the
#   unpacked archive vanish: ``install_binaries`` stages in its own ``mktemp``
#   with an ``EXIT`` trap that removes it.
# """

import json
import re
from collections.abc import Generator
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

from ..core import op
from ..handlers import changed_hosts, service_handler
from ..hosts import Host
from ..modules import apt, dnf, files
from ..modules import step_ca as sc
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, checkpoint, control

# --- role constants (defaults/main.yml, Ubuntu + RedHat) ----------------------

#: OS families this role can target. Alpine is excluded because ``configure_service``
#: needs a systemd unit manager, which OpenRC is not.
TARGET_FAMILIES: tuple[str, ...] = ("Ubuntu", "RedHat")

#: The version keyword that triggers the GitHub release lookup.
LATEST = "latest"

#: The releases API ``main.yml``'s ``uri`` task queries to resolve ``latest``.
CA_RELEASE_API_URL = (
    "https://api.github.com/repos/smallstep/certificates/releases/latest"
)

#: The two ``install_binaries`` source-URL templates (``{version}`` expanded by the
#: operation itself; the architecture is substituted at build time).
CLI_URL_TEMPLATE = (
    "https://github.com/smallstep/cli/releases/download/"
    "v{version}/step_linux_{version}_%s.tar.gz"
)
CA_URL_TEMPLATE = (
    "https://github.com/smallstep/certificates/releases/download/"
    "v{version}/step-ca_linux_{version}_%s.tar.gz"
)

#: The published per-release checksum files ``install_binaries`` digests derive from.
CHECKSUMS_ASSET = "checksums.txt"

#: Packages ``install_binaries`` needs present on the target to fetch the archives
#: (the role's ``unarchive`` fetched differently; the operation runs ``curl``).
PREREQ_PACKAGES: tuple[str, ...] = ("ca-certificates", "curl")

#: The account name the module ships as its default (the collection's
#: ``step_ca_user`` default was ``step-ca``; the reemote operations are coherent
#: on ``step`` for the account, group and every path owner).
DEFAULT_USER = "step"

#: The service unit and its ``/etc/systemd/system`` path.
SERVICE = "step-ca.service"
UNIT_PATH = "/etc/systemd/system/step-ca.service"

#: The download base every ``releases/download`` URL shares.
RELEASE_DOWNLOAD_BASE = "https://github.com/smallstep"

#: The stable request names (the notification channel). ``INSTALL_NAME`` is the
#: single notifier, mirroring the role's ``notify: restart step-ca`` on the
#: binary-install tasks (D11).
PREREQ_NAME = "Install step download prerequisites"
USER_NAME = "Create the step service account"
INSTALL_NAME = "Install pinned Smallstep binaries"
PASSWORD_NAME = "Write the CA password file"
DIRS_NAME = "Reconcile the CA directories"
LINK_NAME = "Link the .step path into STEPPATH"
INIT_NAME = "Initialize the certificate authority"
SERVICE_NAME = "Run the CA under systemd"
NOTIFYING: tuple[str, ...] = (INSTALL_NAME,)

#: The policies ``initialize_ca`` accepts as its ``deployment_type``.
DEPLOYMENT_TYPES: tuple[str, ...] = ("standalone", "linked", "hosted")

_SHA256 = re.compile(r"[0-9a-fA-F]{64}")


# --- variables ---------------------------------------------------------------


class StepCaVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``step_ca`` role mapping, so ``ca_name`` there sets
    :attr:`ca_name`. The model is frozen, so it stays hashable through the deploy
    body (a :class:`~reemote.rolevars.VarsSet` is closed over by the factory), and
    ``extra="forbid"`` turns a typo in that mapping into a ``ValidationError``
    raised before any host is contacted.

    :attr:`ca_name` and :attr:`root_password` are required -- the role's
    ``check.yml`` asserts both are set -- so an inventory that names neither fails
    at resolution rather than mid-play.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The release to install (``step_ca_version``); ``"latest"`` resolves through
    #: the certificates releases API in the body (deviations D2, D3).
    version: str = LATEST
    #: The release architecture in GitHub's spelling (``step_ca_arch`` maps
    #: ``x86_64`` -> ``amd64``, ``aarch64`` -> ``arm64``; the role fixes one here).
    arch: str = "amd64"
    #: The human-readable CA name (``step_ca_name``), required.
    ca_name: str
    #: The CA password written to the single password file (``step_ca_root_password``),
    #: required; the intermediate password is folded onto it (deviation D6).
    root_password: str
    #: The service account, group and file owner (``step_ca_user``); the module's
    #: coherent default is ``step`` (see the module docstring).
    user: str = DEFAULT_USER
    #: ``STEPPATH``: the CA root directory (``step_ca_path``) every config, secret,
    #: db and cert path is derived from.
    path: str = "/etc/step-ca"
    #: Where the ``step``/``step-ca`` binaries are installed (the collection's
    #: ``step_ca_executable`` directory; the module installs into ``/usr/local/bin``).
    bin_dir: str = "/usr/local/bin"
    #: DNS subject alternative names (``step_ca_dns``; deviation D7).
    dns_names: tuple[str, ...] = ("localhost",)
    #: The CA listen address (``step_ca_address``).
    address: str = ":443"
    #: The initial provisioner ``step ca init`` seeds (deviation D8).
    provisioner_name: str = "admin"
    #: ``step ca init --deployment-type``.
    deployment_type: str = "standalone"
    #: Whether ``step-ca.service`` should run (``configure_service(running=)``).
    running: bool = True
    #: Whether the unit is enabled at boot.
    enabled: bool = True
    #: Grant ``CAP_NET_BIND_SERVICE`` in the unit for a privileged port.
    bind_capability: bool = False
    #: ``step_ca_ssh``: carried inert -- the ``--ssh`` PKI is scoped out (deviation D10).
    ssh: bool = False
    #: ``step_cli_install``: carried inert -- ``install_binaries`` always installs
    #: the CLI alongside the CA (deviation D4).
    cli_install: bool = True

    @field_validator("version")
    @classmethod
    def _version_form(cls, value: str) -> str:
        """Non-empty and path-safe: the version reaches a URL and a checksum row."""
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"step_ca_version must be a non-empty string, got {value!r}")
        value = value.strip()
        if "/" in value or value.startswith("."):
            raise ValueError(
                f"step_ca_version must be a plain release name, got {value!r}"
            )
        return value

    @field_validator("arch")
    @classmethod
    def _arch_form(cls, value: str) -> str:
        """Non-empty and path-safe: the architecture names the archive file."""
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"step_ca_arch must be non-empty, got {value!r}")
        value = value.strip()
        if "/" in value or " " in value:
            raise ValueError(
                f"step_ca_arch must be a plain architecture name, got {value!r}"
            )
        return value

    @field_validator("ca_name")
    @classmethod
    def _ca_name_required(cls, value: str) -> str:
        """``check.yml``: ``step_ca_name`` must be defined and non-empty."""
        if not isinstance(value, str) or not value.strip():
            raise ValueError("step_ca_name must be a non-empty string")
        return value.strip()

    @field_validator("root_password")
    @classmethod
    def _password_required(cls, value: str) -> str:
        """``check.yml``: ``step_ca_root_password`` must be defined and non-empty."""
        if not isinstance(value, str) or not value:
            raise ValueError("step_ca_root_password must be a non-empty string")
        return value

    @field_validator("user")
    @classmethod
    def _user_form(cls, value: str) -> str:
        """A plain account name; it owns every CA path."""
        if not isinstance(value, str) or not value.strip():
            raise ValueError("step_ca_user must be a non-empty account name")
        if "/" in value or " " in value:
            raise ValueError(f"step_ca_user must be a plain name, got {value!r}")
        return value.strip()

    @field_validator("path", "bin_dir")
    @classmethod
    def _absolute_dir(cls, value: str) -> str:
        """``STEPPATH`` and the binary directory must be absolute paths."""
        if not isinstance(value, str) or not value.startswith("/"):
            raise ValueError(f"step_ca path/bin_dir must be an absolute path, got {value!r}")
        return value.rstrip("/") or "/"

    @field_validator("dns_names")
    @classmethod
    def _dns_names_form(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """At least one non-empty name (``initialize_ca``'s own guard, up front)."""
        names = tuple(str(dns).strip() for dns in value)
        if not names or any(not dns for dns in names):
            raise ValueError("step_ca_dns_names must hold at least one non-empty name")
        return names

    @field_validator("address")
    @classmethod
    def _address_form(cls, value: str) -> str:
        """Non-empty: it is ``step ca init --address`` and the CA's bind line."""
        if not isinstance(value, str) or not value.strip():
            raise ValueError("step_ca_address must be a non-empty address")
        return value.strip()

    @field_validator("provisioner_name")
    @classmethod
    def _provisioner_form(cls, value: str) -> str:
        """Non-empty: the initial provisioner ``step ca init`` seeds."""
        if not isinstance(value, str) or not value.strip():
            raise ValueError("step_ca_provisioner_name must be a non-empty name")
        return value.strip()

    @field_validator("deployment_type")
    @classmethod
    def _deployment_known(cls, value: str) -> str:
        """Only the three ``step ca init --deployment-type`` values."""
        if value not in DEPLOYMENT_TYPES:
            raise ValueError(
                f"step_ca_deployment_type must be one of "
                f"{', '.join(DEPLOYMENT_TYPES)}, got {value!r}"
            )
        return value


# --- outputs -----------------------------------------------------------------


@dataclass(frozen=True)
class StepCaOutputs:
    """What :func:`step_ca` publishes to a composing role.

    :attr:`version` is the concrete release the role installed -- ``latest``
    already resolved through the releases API -- so a parent can pin a second
    role (a bouncer, a client) to the same build. It is ``None`` on a host the
    role skipped because it sits outside :data:`TARGET_FAMILIES`.
    """

    version: str | None = None


# --- pure helpers ------------------------------------------------------------


def parse_release_tag(text: str) -> str:
    """``main.yml``'s ``set_fact``: ``tag_name`` without its leading ``v``.

    Reproduces ``{{ (release.json.tag_name)[1:] }}`: a ``v0.30.2`` tag becomes
    ``0.30.2``. A tag that does not start with ``v`` is used verbatim (the role
    would have chopped a real first character, which is a bug the port declines
    to inherit). Anything else -- no JSON body, no ``tag_name`` -- raises, because
    the version reaches a URL, a checksum row and the ``install_binaries`` semver
    guard.
    """
    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValueError(
            f"{CA_RELEASE_API_URL} did not return a JSON object: {text[:80]!r}"
        ) from exc
    tag = payload.get("tag_name") if isinstance(payload, dict) else None
    if not isinstance(tag, str) or not tag:
        raise ValueError(f"{CA_RELEASE_API_URL} returned no 'tag_name': {text[:80]!r}")
    return tag.removeprefix("v")


def parse_checksums(text: str, filename: str) -> str:
    """The ``<sha256>  <filename>`` row of a published ``checksums.txt``.

    Smallstep's checksum files are ``sha256sum`` output: the digest, two spaces,
    then the archive name (a leading ``*`` or ``./`` names the same file in
    binary/relative mode). Returns the 64-hex digest for ``filename`` and raises
    when the row is absent or malformed -- an unusable digest is a hard error, as
    ``install_binaries`` would otherwise install an unverified archive.
    """
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 2:
            continue
        name = fields[1].lstrip("*")
        name = name.removeprefix("./")
        if name == filename and _SHA256.fullmatch(fields[0]):
            return fields[0]
    raise ValueError(f"{filename!r} not found (or malformed) in the checksums file")


def cli_archive_name(version: str, arch: str) -> str:
    """The CLI tarball basename, matching :data:`CLI_URL_TEMPLATE`."""
    return f"step_linux_{version}_{arch}.tar.gz"


def ca_archive_name(version: str, arch: str) -> str:
    """The CA tarball basename, matching :data:`CA_URL_TEMPLATE`."""
    return f"step-ca_linux_{version}_{arch}.tar.gz"


def cli_checksums_url(version: str) -> str:
    """The ``cli`` release's published ``checksums.txt`` asset URL."""
    return (
        f"{RELEASE_DOWNLOAD_BASE}/cli/releases/download/v{version}/{CHECKSUMS_ASSET}"
    )


def ca_checksums_url(version: str) -> str:
    """The ``certificates`` release's published ``checksums.txt`` asset URL."""
    return (
        f"{RELEASE_DOWNLOAD_BASE}/certificates/releases/download/v{version}"
        f"/{CHECKSUMS_ASSET}"
    )


def cli_source_url(arch: str) -> str:
    """The ``install_binaries`` CLI URL (a ``{version}`` template)."""
    return CLI_URL_TEMPLATE % arch


def ca_source_url(arch: str) -> str:
    """The ``install_binaries`` CA URL (a ``{version}`` template)."""
    return CA_URL_TEMPLATE % arch


# --- the deploy stages (each returns a per-host generator) --------------------


def install(hv: StepCaVars, version: str, cli_sha256: str, ca_sha256: str) -> Deploy:
    """The binary-install half: ``install.yml``'s unarchive and move tasks.

    One ``step_ca.install_binaries`` request carrying the resolved version and the
    two digests derived control-side. The operation probes both installed versions
    and self-silences when they already match, so a converged host reports no
    change (and, being :data:`NOTIFYING`'s only name, fires no handler).
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            sc.install_binaries,
            name=INSTALL_NAME,
            version=version,
            cli_source_url=cli_source_url(hv.arch),
            cli_sha256=cli_sha256,
            ca_source_url=ca_source_url(hv.arch),
            ca_sha256=ca_sha256,
            bin_dir=hv.bin_dir,
            sudo=True,
        )

    return deploy


def configure(hv: StepCaVars) -> Deploy:
    """The password, directories, symlink, init and service tasks.

    The role's remaining ``main.yml``/``init.yml``/``service.yml`` tasks in
    dependency order: the password file is written spool-and-install style at
    ``0400`` (never a plaintext argv), ``ensure_directories`` reconciles the
    ``STEPPATH`` layout and would tighten a hand-dropped password, the ``.step``
    symlink lets ``step`` find its config without an exported ``STEPPATH``,
    ``initialize_ca`` runs once guarded by ``ca.json``, and ``configure_service``
    installs the unit and reconciles its running/enabled state.
    """
    path = hv.path
    config_dir = f"{path}/config"
    secrets_dir = f"{path}/secrets"
    data_dir = f"{path}/db"
    certs_dir = f"{path}/certs"
    config_path = f"{config_dir}/ca.json"
    password_file = f"{secrets_dir}/password.txt"

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            files.install,
            name=PASSWORD_NAME,
            content=hv.root_password,
            dest=password_file,
            mode="0400",
            user=hv.user,
            group=hv.user,
            sudo=True,
        )
        yield op(
            sc.ensure_directories,
            name=DIRS_NAME,
            user=hv.user,
            group=hv.user,
            config_dir=config_dir,
            secrets_dir=secrets_dir,
            data_dir=data_dir,
            password_file=password_file,
            sudo=True,
        )
        yield op(
            files.link,
            name=LINK_NAME,
            path=f"{path}/.step",
            target=path,
            user=hv.user,
            group=hv.user,
            symbolic=True,
            sudo=True,
        )
        yield op(
            sc.initialize_ca,
            name=INIT_NAME,
            ca_name=hv.ca_name,
            dns_names=hv.dns_names,
            address=hv.address,
            provisioner_name=hv.provisioner_name,
            password_file=password_file,
            config_path=config_path,
            deployment_type=hv.deployment_type,
            user=hv.user,
            group=hv.user,
            step_bin=f"{hv.bin_dir}/step",
            sudo=True,
        )
        yield op(
            sc.configure_service,
            name=SERVICE_NAME,
            user=hv.user,
            service=SERVICE,
            unit_path=UNIT_PATH,
            step_ca_bin=f"{hv.bin_dir}/step-ca",
            config_path=config_path,
            password_file=password_file,
            data_dir=data_dir,
            certs_dir=certs_dir,
            running=hv.running,
            enabled=hv.enabled,
            bind_capability=hv.bind_capability,
            sudo=True,
        )

    return deploy


# --- the factory --------------------------------------------------------------


def step_ca(v: VarsSet[StepCaVars]) -> Deploy:
    """Install and run a Smallstep certificate authority on Ubuntu and RedHat hosts.

    Args:
        v: The role's resolved variables, one :class:`StepCaVars` per host
            (``resolve_vars(StepCaVars, "step_ca", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves` that returns :class:`StepCaOutputs`
        for every host it runs -- including a host outside the target families,
        whose outputs carry ``version=None``. A composing role sequences it with
        ``yield from scoped("step_ca", step_ca(v))(host)``.

    Raises:
        ValueError: A role variable is invalid (raised by pydantic while the
            variables are resolved), the releases API answers with no usable
            ``tag_name``, or one repository's ``checksums.txt`` lacks a
            well-formed digest row for the wanted archive.
        OSError: A control-side fetch (the releases API or a checksum file) cannot
            reach ``api.github.com``/``github.com``; the role's retries are not
            reproduced (deviation D2).
    """

    def deploy(host: Host) -> Generator[StageItem, Any, StepCaOutputs]:
        hv = v.for_host(host)
        if host.family not in TARGET_FAMILIES:
            # Outputs still have to be published: a composing role captures the
            # return value with `yield from` even for a host the role skipped.
            return StepCaOutputs(version=None)

        # The download prerequisites ``install_binaries`` needs on the target. One
        # request name per family so the plan reads identically on both branches.
        pkg = apt.packages if host.family == "Ubuntu" else dnf.packages
        yield op(
            pkg,
            name=PREREQ_NAME,
            packages=PREREQ_PACKAGES,
            sudo=True,
        )
        yield op(
            sc.ensure_user,
            name=USER_NAME,
            user=hv.user,
            group=hv.user,
            sudo=True,
        )

        version = hv.version
        if version == LATEST:
            # ``delegate_to: localhost`` + ``run_once`` as a per-host control read
            # (deviation D2); the resolved version is a local name, never a
            # rewritten host fact.
            api_text = yield control(
                files.fetch_url,
                CA_RELEASE_API_URL,
                preview='{"tag_name": "v1.0.0"}',
            )
            version = parse_release_tag(api_text)

        # Derive both digests control-side from the published checksum files
        # (deviation D3); fetch_url returns the file body as text on the controller.
        ca_checksums = yield control(
            files.fetch_url,
            ca_checksums_url(version),
            preview=f"{'0' * 64}  {ca_archive_name(version, hv.arch)}\n",
        )
        cli_checksums = yield control(
            files.fetch_url,
            cli_checksums_url(version),
            preview=f"{'0' * 64}  {cli_archive_name(version, hv.arch)}\n",
        )
        ca_sha256 = parse_checksums(ca_checksums, ca_archive_name(version, hv.arch))
        cli_sha256 = parse_checksums(cli_checksums, cli_archive_name(version, hv.arch))

        yield from install(hv, version, cli_sha256, ca_sha256)(host)
        yield from configure(hv)(host)

        # The checkpoint *is* the notify: it closes the wave holding the binary
        # install and reads whether it changed, and nothing is yielded between the
        # service request and it (rule 4).
        wave_report = yield checkpoint("configure done")
        notified = changed_hosts(wave_report, NOTIFYING)
        yield from service_handler(notified, ("step-ca",), action="restarted")(host)

        return StepCaOutputs(version=version)

    return deploy


__all__ = [
    "StepCaOutputs",
    "StepCaVars",
    "step_ca",
]
