# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The containerd role (migrated from ``geerlingguy.containerd``).
#
# Installs ``containerd.io`` from the Docker CE vendor repository (the role
# reuses ``geerlingguy.docker``'s ``docker_apt_*``/``docker_yum_*`` variables
# verbatim) and writes its default configuration: on Ubuntu the
# ``python3-debian`` dependency and the deb822 repository with its URL-signed
# keyring; on RedHat the rpm key, the ``docker-ce.repo`` download and the
# ``[docker-ce-nightly]`` toggle, plus ``container-selinux``. Both families then
# share the rest of the task list -- the package, the unit's running/enabled
# state, the ``/etc/containerd`` directory, the ``containerd config default``
# probe whose output becomes ``/etc/containerd/config.toml`` (optionally with
# the systemd cgroup driver switched on), the ``restart containerd`` handler and
# its ``meta: flush_handlers``. :func:`containerd` is the whole task list and
# :class:`ContainerdVars` is ``defaults/main.yml``, bound from the inventory
# entry's ``containerd`` role mapping by
# :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` and ``"RedHat"`` OS families -- the only two
# the upstream role ships a setup file for. ``meta/main.yml`` declares Fedora,
# Debian and Ubuntu, and the CI matrix runs ``rockylinux9``, ``ubuntu2404``,
# ``debian13`` and ``fedora42``; there is no ``setup-Alpine.yml``, no Alpine
# ``meta`` entry and no Alpine CI, so an Alpine host is excluded by the guard as
# parity, not scope (D1).
#
# The stream is four waves on a fresh Ubuntu host and six on RedHat, one fewer
# once converged -- the ``LinuxDistribution`` read, RedHat's two control
# fetches, the probe barrier, the ``notify`` checkpoint and the handler wave
# (design doc section 5):
#
# 0. ``fact(LinuxDistribution)`` -- the Ubuntu arm needs
#    ``release_meta.VERSION_CODENAME`` for the repository's ``Suites`` and the
#    lower-cased distribution name for its URL segment; the RedHat arm needs
#    ``name`` alone, for the upstream ``Fedora``-or-``centos`` ternary. Either
#    way everything after this barrier is a pure function of the frozen plan,
#    and a declared-RedHat host is re-checked against the read here.
# 1. RedHat only: ``control(files.fetch_url)`` -- the ``rpm_key`` source is read
#    control-side (the docker/repo_epel shape), so the armored key's text comes
#    back as a barrier result and the stream is built from it.
# 2. RedHat only: ``control(files.fetch_url)`` again, for the ``docker-ce.repo``
#    text the ``get_url`` task fetched -- :func:`apply_nightly_enabled` edits it
#    before the one write (D5/D6). An Ubuntu stream skips both waves and numbers
#    the rest two lower.
# 3. :func:`debian_setup` or :func:`redhat_setup`, then :func:`install` -- the
#    package, the unit state and the config directory. No barrier sits between
#    them, so they share the wave the probe below closes.
# 4. ``act(Shell, "containerd config default")`` -- only while
#    ``config_default_write``; the ``command``/``register`` pair, whose exit
#    status the body fail-checks (D7).
# 5. :func:`configure` -- the one ``files.install`` of the transformed probe
#    output, closed by ``checkpoint("configure done")``, the ``notify`` read.
# 6. :func:`handler` -- ``restart containerd``, only for a host that sits in
#    that report; nobody notified on a converged host, so the wave disappears.
#
# Deviations from the Ansible role, all deliberate:
#
# * D1: the family parity set is ``("Ubuntu", "RedHat")`` and the guard is the
#   body's opening ``if``, not a ``when=`` on each task: a host outside it
#   returns before its first ``yield`` and emits no requests, no barriers and no
#   log lines. Debian hosts map onto the ``"Ubuntu"`` selector (the inventory
#   ``family`` field has three values), and the repository URL still follows the
#   *gathered* distribution name, so a Debian host gets
#   ``…/linux/debian`` exactly as ``{{ ansible_facts.distribution | lower }}``
#   gave it.
# * D2: the play-level ``become`` the role assumes (its own tasks carry none, and
#   the molecule play has it commented out) is spelled per-request as
#   ``sudo=True``: reemote has no play, and the run-as user comes from the
#   inventory ``privilege`` section.
# * D3: ``deb822_repository`` + ``register: docker_repository`` + the
#   ``when: docker_repository is changed`` ``apt: update_cache`` triple is one
#   ``apt.sources_file(update_cache=True)``: the index refresh is yielded only
#   after a real sources change (issue #14), which is the same fire-on-change
#   rule with one fewer barrier. The URL ``signed_by`` form (issue #17) fetches
#   the armored key control-side and installs the repo-named
#   ``/etc/apt/keyrings/docker.asc`` itself, so no separate key task is needed.
#   That fetch is unconditional -- the operation reads the URL before comparing
#   the keyring it would write -- so a converged Ubuntu host still fetches the
#   key once per pass and changes nothing, just as RedHat re-reads both files.
# * D4: ``rpm_key`` reads **control-side** -- ``files.fetch_url`` feeds the
#   armored key to ``dnf.key`` as a stream, since ``dnf.key`` takes key content
#   and not a URL. The :data:`DOCKER_KEY_ID`` gate (the same Docker CE signing
#   key the docker role pins) is what makes the import idempotent: upstream's
#   ``rpm_key`` consults the rpm keyring, while an unguarded import would report
#   a change on every pass.
# * D5/D6: ``get_url`` and ``ini_file`` collapse into ONE content-gated write.
#   Taken literally the pair never converges: ``get_url`` (``force: yes``, no
#   ``checksum``) compares the URL's bytes with the destination's, and the very
#   next task has just rewritten those bytes, so every run re-downloads the file
#   and re-applies the toggle -- a genuine upstream idempotence defect, not a
#   shape the migration must inherit. The fetch stays control-side
#   (``control(files.fetch_url)``, the seam ``files.download_url`` would have used),
#   the toggle becomes the pure :func:`apply_nightly_enabled` (``ini_file``'s
#   section-scoped ``enabled = <value>`` rendering, every other line left
#   byte-identical), and the result goes through ``files.install`` at mode
#   ``0644`` -- the task's own ``owner``/``group``/``mode``. The end state is
#   what upstream reaches, the write is content-idempotent, and only the
#   ``get_url`` task's name survives the fold: the ``ini_file`` task no longer
#   has a request of its own to carry.
# * D7: ``command: containerd config default`` + ``changed_when: false`` +
#   ``register`` becomes an ``act(Shell)`` barrier (reemote has no command
#   operation). ``changed_when: false`` is what a barrier already is -- a
#   ``Result`` is data and never records a change -- but the task still fails
#   the play on a non-zero exit, so the body checks ``exit_status`` and raises
#   :class:`~reemote.CommandError` itself.
# * D8: the ``/tmp/containerd_config.toml`` staging copy, the two
#   ``lineinfile`` edits and the ``copy: remote_src: true`` are ONE control-side
#   transform plus ONE ``files.install(content=…, dest=/etc/containerd/config.toml)``:
#   the probe's stdout is transformed in memory (:func:`apply_cgroup_systemd`
#   reproduces both ``lineinfile`` tasks exactly) and installed directly. The
#   staging file is therefore never created, so the role's
#   ``Cleanup temporary file`` task has nothing to remove and is not carried
#   over. Idempotence moves from "``copy`` compares src with dest" to
#   "``install`` compares content", so a converged host writes nothing and
#   notifies nobody, as upstream's did. On a containerd 2.x daemon the pair's
#   ``insertafter`` anchor is absent from the dump -- the section was renamed to
#   ``io.containerd.cri.v1.runtime`` and is single-quoted -- so both the role and
#   this transform append the ``true`` line at end of file instead of nesting it;
#   the live run confirmed that is what upstream would have written too.
# * D9: the ``notify: restart containerd`` on the ``SystemdCgroup = false``
#   removal is dead upstream -- that task also carries ``changed_when: false``,
#   so it can never notify -- and neither can the staging copy or the other
#   ``lineinfile``. Only ``Copy config.toml to /etc/containerd`` reaches the
#   handler, so :data:`NOTIFYING` holds exactly that one name.
#   ``register: containerd_dir`` is likewise never read and is dropped.
# * D10: ``meta: flush_handlers`` is the in-stream checkpoint:
#   ``changed_hosts(yield checkpoint("configure done"), NOTIFYING)`` then
#   ``service_handler(notified, (SERVICE,), action="restarted")``.
# * D11: the molecule pre-task ``apt: update_cache=yes cache_valid_time=600`` is
#   folded into the dependency request as
#   ``update=True, cache_valid_time=600`` (the packer precedent): it is the
#   harness's cache refresh, it is what makes a first install off a fresh vendor
#   repo reliable, and the stamp gate keeps it off a converged host. The play's
#   other pre-task -- the ``systemctl is-system-running`` wait -- is container
#   scaffolding, not role behavior, and is not migrated.
# * D12: variable validation becomes pydantic validation: ``package_state`` and
#   ``service_state`` are ``Literal`` fields, the URLs are http(s)-checked and
#   the names non-empty, so a bad value raises ``ValidationError`` (a
#   ``ValueError``) in ``resolve_vars`` before any host is contacted.
#
# No template engine is needed: the config file is the probe's own stdout with
# two literal line edits, so this role never imports
# :mod:`reemote.roles._render` and needs no ``reemote[templates]`` extra.
# """

import io
import re
from collections.abc import Generator
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator

from ..actions import Shell
from ..core import op
from ..handlers import changed_hosts, service_handler
from ..hosts import CommandError, Host
from ..modules import apt, dnf, files, systemd
from ..modules.server import LinuxDistribution
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, act, checkpoint, control, fact

# --- role constants (defaults/main.yml + both setup files) --------------------

#: The families the role runs on (D1); anything else returns before its first
#: ``yield`` and emits no requests, no barriers and no log lines. Upstream ships
#: a dedicated setup file for exactly these two.
TARGET_FAMILIES = ("Ubuntu", "RedHat")

#: ``docker_apt_repository``/``docker_yum_repo_url``/``docker_yum_gpg_key`` all
#: hang off this base; the role's defaults template it inline.
REPO_BASE = "https://download.docker.com/linux"

#: The rpm short id of the Docker Release (CE rpm) signing key served at
#: ``<base>/centos/gpg`` -- the same key the docker role pins (verified by the
#: live ``dnf.key`` scenarios under ``tests/fixtures/live/dnf/key/``).
#: ``DOCKER_KEY_ID`` gates the ``dnf.key`` import on the ``RpmGpgKeys`` fact
#: (D4).
DOCKER_KEY_ID = "621E9F35"

#: ``deb822_repository: name: docker`` -- the base name of both the ``.sources``
#: file and the keyring the URL ``signed_by`` installs.
APT_FILENAME = "docker"

#: ``get_url: dest``/``ini_file: dest`` -- the repo file both RedHat tasks edit.
YUM_REPOFILE = "/etc/yum.repos.d/docker-ce.repo"

#: ``ini_file: section``/``option`` -- the nightly section's ``enabled`` toggle.
NIGHTLY_SECTION = "docker-ce-nightly"
NIGHTLY_OPTION = "enabled"

#: ``setup-Debian.yml``'s ``apt: name: [python3-debian]``. Ansible's
#: ``deb822_repository`` module needs it on the host; reemote generates the
#: deb822 text control-side but keeps the dependency, so the host still matches
#: the role's post-state (the docker role's case).
DEPENDENCY_PACKAGES = ("python3-debian",)

#: ``setup-RedHat.yml``'s hardcoded ``package: name: container-selinux``.
SELINUX_PACKAGE = "container-selinux"

#: ``containerd_package``'s default. Unlike the docker role this one names a
#: single package, and the variable is a string, not a list.
DEFAULT_PACKAGE = "containerd.io"

#: The unit both the service task and the ``restart containerd`` handler manage.
SERVICE = "containerd"

#: ``file: path: /etc/containerd`` -- the directory the config file lives in.
CONFIG_DIR = "/etc/containerd"
CONFIG_PATH = f"{CONFIG_DIR}/config.toml"

#: ``command: containerd config default`` -- the probe that produces the whole
#: file (D7). Held as one string so the raise names exactly what ran.
CONFIG_PROBE = "containerd config default"

#: The two lines and the section header the cgroup-driver ``lineinfile`` pair
#: works on, verbatim from the role -- including its 12-space indentation.
RUNC_OPTIONS_HEADER = (
    '[plugins."io.containerd.grpc.v1.cri".containerd.runtimes.runc.options]'
)
CGROUP_ON = "            SystemdCgroup = true"
CGROUP_OFF = "            SystemdCgroup = false"

#: The molecule pre-task's ``cache_valid_time=600`` (D11).
CACHE_VALID_TIME = 600

#: The request names that queue ``restart containerd`` -- exactly one (D9).
NOTIFYING = frozenset({"Copy config.toml to /etc/containerd"})


class ContainerdVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``containerd`` role mapping, so ``containerd_package``
    there sets :attr:`package`. Upstream spells its repository variables
    ``docker_apt_*``/``docker_yum_*`` because the role borrows the docker role's
    names; they keep that meaning here under the ``containerd`` prefix, and the
    ``apt_*``/``yum_*`` URL fields default to ``None`` so
    :func:`containerd_plan` reproduces the role's own templated derivations from
    :attr:`repo_url` and the gathered distribution.

    ``containerd_apt_ignore_key_error`` is deliberately absent: the role declares
    it and never reads it -- no task consumes it -- so there is no behavior for a
    field to drive.

    The model is frozen and everything reaching :func:`~reemote.core.op` is
    hashable, so sequences are ``tuple`` (never a ``list``).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``containerd_package``.
    package: str = DEFAULT_PACKAGE
    #: ``containerd_package_state``: ``absent`` removes the package (and with it
    #: the unit and the config file the later tasks would then fail on, exactly
    #: as upstream's play does).
    package_state: Literal["present", "latest", "absent"] = "present"

    # --- the service ---------------------------------------------------------
    #: ``containerd_service_state``.
    service_state: Literal["started", "stopped", "restarted", "reloaded"] = "started"
    #: ``containerd_service_enabled``.
    service_enabled: bool = True

    # --- the configuration file ---------------------------------------------
    #: ``containerd_config_default_write``: gate the probe and the write.
    config_default_write: bool = True
    #: ``containerd_config_cgroup_driver_systemd``: the role's own comment says
    #: it is only valid with :attr:`config_default_write`; both gates must be
    #: open for the cgroup edit to apply, so the field needs no cross-check.
    config_cgroup_driver_systemd: bool = False

    # --- repository ----------------------------------------------------------
    #: The base for every derived URL (the role's defaults inline it).
    repo_url: str = REPO_BASE
    #: ``docker_apt_release_channel``: the repository component.
    apt_release_channel: str = "stable"
    #: ``docker_apt_repository``: ``None`` derives
    #: ``<repo_url>/<distribution | lower>``.
    apt_repo_url: str | None = None
    #: ``docker_apt_gpg_key``: ``None`` derives
    #: ``<repo_url>/<distribution | lower>/gpg``.
    apt_gpg_key: str | None = None
    #: ``docker_yum_repo_url``: ``None`` derives
    #: ``<repo_url>/<segment>/docker-ce.repo``.
    yum_repo_url: str | None = None
    #: ``docker_yum_gpg_key``: ``None`` derives ``<repo_url>/centos/gpg`` -- the
    #: upstream default is the centos path literally, with no Fedora ternary.
    yum_gpg_key: str | None = None
    #: ``docker_yum_repo_enable_nightly``: the ``enabled`` value written into the
    #: ``[docker-ce-nightly]`` section, as the role's quoted ``'0'``.
    yum_repo_enable_nightly: str = "0"

    @field_validator("package", "apt_release_channel", "yum_repo_enable_nightly")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        """An empty package name or channel is a typo, not "unset"."""
        if not value:
            raise ValueError("must be a non-empty string")
        return value

    @field_validator("repo_url")
    @classmethod
    def _no_trailing_slash(cls, value: str) -> str:
        """The derived URLs concatenate a path segment directly."""
        if value.endswith("/"):
            raise ValueError("repo_url must not end with a slash")
        return value

    @field_validator("apt_repo_url", "apt_gpg_key", "yum_repo_url", "yum_gpg_key")
    @classmethod
    def _url_supported(cls, value: str | None) -> str | None:
        """``files.download_url`` and the ``signed_by`` URL form take http(s) only."""
        if value is not None and not value.startswith(("http://", "https://")):
            raise ValueError(f"must be an http(s) URL, got {value!r}")
        return value


# --- frozen per-host plan ----------------------------------------------------


@dataclass(frozen=True)
class ContainerdPlan:
    """One host's resolved targets, built by :func:`containerd_plan`.

    Everything is decided from the resolved variables plus the single
    ``LinuxDistribution`` read -- the Ubuntu codename and URL segment, the
    RedHat Fedora-or-centos ternary -- and the plan is frozen right after that
    barrier, so every deploy below is a pure function of this one object.
    ``apt_uri``/``apt_gpg_key`` serve the Ubuntu arm, ``yum_repo_url``/
    ``yum_gpg_key`` the RedHat one (the first is the ``.repo`` *file* URL, not a
    base); the unused arm keeps a derived value rather than an empty one, since
    nothing reads it.
    """

    family: str
    codename: str
    apt_uri: str
    apt_gpg_key: str
    release_channel: str
    yum_repo_url: str
    yum_gpg_key: str
    nightly_enabled: str
    package: tuple[str, ...]
    package_present: bool
    package_latest: bool
    service_running: bool
    service_restarted: bool
    service_reloaded: bool
    service_enabled: bool
    write_config: bool
    cgroup_systemd: bool


def distribution_codename(info: dict[str, Any]) -> str:
    """``ansible_facts.distribution_release`` from a LinuxDistribution read.

    Ubuntu's and Debian's ``/etc/os-release`` carry ``VERSION_CODENAME`` (e.g.
    ``noble``), which the fact upper-cases into ``release_meta``. A missing
    codename is a hard error: the role's ``suites:`` would render empty and apt
    would reject the source.
    """
    codename = (info.get("release_meta") or {}).get("VERSION_CODENAME")
    if not codename:
        raise ValueError(
            "cannot read VERSION_CODENAME from the distribution facts "
            f"(release_meta={info.get('release_meta')!r}); the Docker apt "
            "repository needs the release codename for its Suites"
        )
    return str(codename)


def distribution_segment(info: dict[str, Any]) -> str:
    """``ansible_facts.distribution | lower`` -- the apt repository's segment.

    The fact's ``name`` is the pretty form (``Ubuntu``, ``Debian``), so
    lower-casing it reproduces the role's template exactly on both distributions
    the ``"Ubuntu"`` selector covers (D1).
    """
    return str(info.get("name") or "").lower()


def yum_segment(info: dict[str, Any]) -> str:
    """The RedHat URL segment from upstream's ``(distribution == "Fedora")``.

    The role's ternary is two-valued, not the docker role's three: every
    non-Fedora EL host -- CentOS, Rocky, Alma, RHEL -- gets ``centos``.
    """
    return "fedora" if str(info.get("name") or "") == "Fedora" else "centos"


def apply_nightly_enabled(text: str, value: str) -> str:
    """The ``ini_file`` nightly toggle, as one pure edit of the fetched text.

    ``ini_file`` renders ``enabled = <value>`` inside ``[docker-ce-nightly]``
    (its default spacing, option and value taken from the role) and leaves every
    other section, option, comment and blank line byte-identical. A missing
    option is inserted after the section's last non-blank line, a missing
    section is appended blank-line-separated at the end, and a line already
    rendered exactly as asked returns the text whole -- so the edit is a
    fixpoint and the write it feeds converges on the second pass (D5/D6). The
    trailing-newline state of the input is preserved.

    This is the section-scoped half of ``files.ini_option``'s behaviour applied
    control-side instead of remote-side, which is what lets the ``get_url`` and
    ``ini_file`` tasks share one write; the operation itself is not usable here
    because it reads the file the write below has not produced yet.
    """
    header = f"[{NIGHTLY_SECTION}]"
    rendered = f"{NIGHTLY_OPTION} = {value}"
    key = re.compile(rf"^\s*{NIGHTLY_OPTION}\s*[:=]")
    lines = text.splitlines()

    start = -1
    end = len(lines)
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not (stripped.startswith("[") and stripped.endswith("]")):
            continue
        if start >= 0:
            end = index
            break
        if stripped == header:
            start = index

    if start < 0:
        if lines and lines[-1].strip():
            lines.append("")
        lines.extend((header, rendered))
        return "\n".join(lines) + "\n"

    for index in range(start + 1, end):
        stripped = lines[index].strip()
        if not stripped or stripped[0] in "#;":
            continue
        if key.match(lines[index]):
            if lines[index] == rendered:
                return text
            lines[index] = rendered
            break
    else:
        insert = end
        while insert > start + 1 and not lines[insert - 1].strip():
            insert -= 1
        lines.insert(insert, rendered)

    return "\n".join(lines) + ("\n" if text.endswith("\n") else "")


def apply_cgroup_systemd(text: str) -> str:
    """The role's two cgroup ``lineinfile`` tasks, as one pure transform.

    ``Set Cgroup driver to systemd`` inserts the 12-space
    ``SystemdCgroup = true`` line after the last line matching its
    ``insertafter`` regular expression -- the ``[…runc.options]`` section header
    -- and does nothing when the line is already there; ``Make sure
    SystemdCgroup = false is not set`` removes every exact match of the false
    line. Both comparisons are whole-line, as ``lineinfile``'s are: a
    differently-indented ``SystemdCgroup`` line neither counts as the match nor
    is removed. Applied in that order to the pristine probe output the result is
    one ``true`` line directly under the header and no ``false`` line anywhere,
    and the transform is a fixpoint: re-running it on its own output changes
    nothing, which is what lets the second pass report no change.

    When no line ends with the header -- containerd 2.x renamed the section to
    ``io.containerd.cri.v1.runtime`` and quotes plugin paths with single quotes,
    so the double-quoted 1.x regex matches nothing -- ``insertafter`` finds no
    anchor and Ansible appends the line at the end of the file, so this function
    does the same: the deviation is upstream's, not the migration's. Verified
    live on containerd.io 2.4.2, where the 12-space ``false`` line still sits in
    the renamed section (so the removal half of the pair still fires) and the
    ``true`` line lands as the file's last line, inside the trailing
    ``[stream_processors.…]`` table -- which the daemon ignores on startup.
    """
    lines = [line for line in text.splitlines() if line != CGROUP_OFF]
    if CGROUP_ON not in lines:
        anchor = -1
        for index, line in enumerate(lines):
            if line.endswith(RUNC_OPTIONS_HEADER):
                anchor = index
        if anchor >= 0:
            lines.insert(anchor + 1, CGROUP_ON)
        else:
            lines.append(CGROUP_ON)
    joined = "\n".join(lines)
    return joined + "\n" if text.endswith("\n") else joined


def containerd_plan(
    hv: ContainerdVars, info: dict[str, Any], family: str
) -> ContainerdPlan:
    """Freeze the per-host targets from the vars and the gathered distribution.

    Reproduces the role's variable derivations per family: the apt pair under
    ``<repo_url>/<distribution | lower>`` with the codename as its Suites, the
    yum pair under the ``Fedora``-or-``centos`` segment (the key URL following
    the *centos* path, as ``docker_yum_gpg_key`` is written). The two state
    enums split into the operations' ``present``/``latest`` and
    ``running``/``restarted``/``reloaded`` booleans.
    """
    is_redhat = family == "RedHat"
    segment = distribution_segment(info)
    state = hv.package_state
    service_state = hv.service_state
    return ContainerdPlan(
        family=family,
        codename="" if is_redhat else distribution_codename(info),
        apt_uri=hv.apt_repo_url if hv.apt_repo_url is not None else (
            f"{hv.repo_url}/{segment}"
        ),
        apt_gpg_key=hv.apt_gpg_key if hv.apt_gpg_key is not None else (
            f"{hv.repo_url}/{segment}/gpg"
        ),
        release_channel=hv.apt_release_channel,
        yum_repo_url=hv.yum_repo_url if hv.yum_repo_url is not None else (
            f"{hv.repo_url}/{yum_segment(info)}/docker-ce.repo"
        ),
        yum_gpg_key=hv.yum_gpg_key if hv.yum_gpg_key is not None else (
            f"{hv.repo_url}/centos/gpg"
        ),
        nightly_enabled=hv.yum_repo_enable_nightly,
        package=(hv.package,),
        package_present=state != "absent",
        package_latest=state == "latest",
        service_running=service_state != "stopped",
        service_restarted=service_state == "restarted",
        service_reloaded=service_state == "reloaded",
        service_enabled=hv.service_enabled,
        write_config=hv.config_default_write,
        cgroup_systemd=hv.config_cgroup_driver_systemd,
    )


# --- deploys -----------------------------------------------------------------


def debian_setup(plan: ContainerdPlan) -> Deploy:
    """``tasks/setup-Debian.yml``: the dependency and the signed repository.

    Task-for-task, in the file's own order. The ``register``/``when`` pair that
    gated the cache refresh is folded into ``update_cache=True`` on the sources
    request (D3), and the URL ``signed_by`` form carries the key, so the file's
    two tasks become two requests.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            apt.packages,
            name="Ensure dependencies are installed.",
            packages=DEPENDENCY_PACKAGES,
            update=True,
            cache_valid_time=CACHE_VALID_TIME,
            sudo=True,
        )
        yield op(
            apt.sources_file,
            name="Add Docker repository.",
            filename=APT_FILENAME,
            types=("deb",),
            uris=(plan.apt_uri,),
            suites=(plan.codename,),
            components=(plan.release_channel,),
            signed_by=plan.apt_gpg_key,
            update_cache=True,
            sudo=True,
        )

    return deploy


def redhat_setup(
    plan: ContainerdPlan, key_stream: io.BytesIO, repo_text: str
) -> Deploy:
    """``tasks/setup-RedHat.yml``: the key, the repo file and the selinux package.

    Three requests for the file's four tasks -- the ``get_url``/``ini_file``
    pair is the one content-gated write of D5/D6, whose text is the second
    ``control`` barrier's result toggled by :func:`apply_nightly_enabled`.
    Nothing here is gated, because upstream carries no ``when`` in this file.
    ``key_stream`` is the armored text the body's first ``control`` barrier
    fetched, wrapped once per host (D4). No request notifies
    ``restart containerd``: none of these tasks carries a ``notify`` either.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            dnf.key,
            name="Add Docker GPG key.",
            src=key_stream,
            keyid=DOCKER_KEY_ID,
            sudo=True,
        )
        yield op(
            files.install,
            name="Add Docker repository.",
            content=apply_nightly_enabled(repo_text, plan.nightly_enabled),
            dest=YUM_REPOFILE,
            mode="0644",
            sudo=True,
        )
        yield op(
            dnf.packages,
            name="Ensure container-selinux is installed.",
            packages=(SELINUX_PACKAGE,),
            sudo=True,
        )

    return deploy


def install(plan: ContainerdPlan) -> Deploy:
    """``tasks/main.yml`` 1-3: the package, the unit's state, the config directory.

    Upstream's generic ``package`` module resolves to the family's own manager,
    so the install is one request through ``apt`` or ``dnf`` (the docker
    precedent). ``state: "{{ containerd_package_state }}"`` splits into
    ``present``/``latest`` exactly as the role's three legal values mean, and
    the service task's ``state``/``enabled`` map onto the operation's keywords
    as ``apache``'s do. The directory request is the bare ``file`` task, so it
    carries no mode or owner -- the elevated ``mkdir -p`` leaves it root-owned at
    the umask default, which is what ``/etc/containerd`` ships as.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if plan.family == "RedHat":
            yield op(
                dnf.packages,
                name="Ensure containerd is installed.",
                packages=plan.package,
                present=plan.package_present,
                latest=plan.package_latest,
                sudo=True,
            )
        else:
            yield op(
                apt.packages,
                name="Ensure containerd is installed.",
                packages=plan.package,
                present=plan.package_present,
                latest=plan.package_latest,
                sudo=True,
            )
        yield op(
            systemd.service,
            name="Ensure containerd is started and enabled at boot.",
            service=SERVICE,
            running=plan.service_running,
            restarted=plan.service_restarted,
            reloaded=plan.service_reloaded,
            enabled=plan.service_enabled,
            sudo=True,
        )
        yield op(
            files.directory,
            name="Ensure containerd config directory exists.",
            path=CONFIG_DIR,
            sudo=True,
        )

    return deploy


def configure(plan: ContainerdPlan, content: str) -> Deploy:
    """``tasks/main.yml``'s config block: one content-gated write (D8).

    ``content`` is the probe's stdout, run through :func:`apply_cgroup_systemd`
    only when the role's cgroup gate is open. The request name is the
    :data:`NOTIFYING` entry -- the only task whose change reaches the handler --
    and the write is the spool-and-install form: the transfer rides the login
    user's scp to a ``/tmp`` spool, and the elevated ``sh -c`` installs it
    root-owned at ``0644``, which is what the role's ``copy`` leaves behind.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            files.install,
            name="Copy config.toml to /etc/containerd",
            content=content,
            dest=CONFIG_PATH,
            mode="0644",
            sudo=True,
        )

    return deploy


def handler(notified: frozenset[str]) -> Deploy:
    """``handlers/main.yml``: ``restart containerd``.

    An empty ``notified`` set yields no request, which is the converged no-op
    Ansible's handler gives for free. ``restarted`` on a stopped unit starts it,
    faithful to the ``service`` module the handler uses.
    """
    return service_handler(notified, (SERVICE,), action="restarted")


# --- the role ----------------------------------------------------------------


def containerd(v: VarsSet[ContainerdVars]) -> Deploy:
    """Install and configure containerd on Ubuntu and RedHat hosts.

    Args:
        v: The role's resolved variables, one :class:`ContainerdVars` per host
            (``resolve_vars(ContainerdVars, "containerd", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`. It publishes no outputs -- no
        other role consumes them -- so it returns ``None`` on every path,
        including the family guard's early return.

    Raises:
        ValueError: The distribution read carries no ``VERSION_CODENAME`` (an
            Ubuntu host), or a host declared into the RedHat family gathers a
            distribution outside it (the docker/certbot re-check -- the segment
            ternary and the ``dnf`` requests are only meaningful on EL).
        CommandError: ``containerd config default`` exited non-zero, which the
            role's unguarded ``command`` task fails the play on too (D7). Each
            is raised inside the body, after the relevant barrier and before the
            requests it would gate, so nothing is half-applied.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if host.family not in TARGET_FAMILIES:
            return
        hv = v.for_host(host)

        # Wave 0: the read the repository's URL, Suites and segment come from
        # (the include_tasks dispatch, frozen). A declared-RedHat host is
        # re-checked against the gathered distribution here -- the only proof the
        # family matches the machine, and the raise runs before a single request.
        info = yield fact(LinuxDistribution)
        if host.family == "RedHat" and info.get("family") != "RedHat":
            raise ValueError(
                f"{host.name}: declared RedHat family but the distribution is "
                f"{info.get('name')!r} (family {info.get('family')!r}) -- "
                "check the inventory family"
            )
        plan = containerd_plan(hv, info, host.family)

        # The setup wave, then the package/unit/directory wave -- no barrier
        # between them, so they share one wave (the upstream plays ran them in
        # order too, and the first read the role takes comes after). The RedHat
        # arm needs both of its control-side sources first: ``files.fetch_url``
        # returns text, never a stream, so the key stream is built here, once,
        # in this single pass (D4), and the repo text is toggled before it is
        # installed (D5/D6).
        if plan.family == "RedHat":
            key_text = yield control(files.fetch_url, plan.yum_gpg_key, preview="")
            repo_text = yield control(files.fetch_url, plan.yum_repo_url, preview="")
            yield from redhat_setup(
                plan, io.BytesIO(key_text.encode("utf-8")), repo_text
            )(host)
        else:
            yield from debian_setup(plan)(host)
        yield from install(plan)(host)

        # The config wave: the probe barrier, then the write it feeds. Skipping
        # both on ``containerd_config_default_write: false`` leaves the file the
        # package shipped, as upstream's two ``when:`` gates do.
        if plan.write_config:
            result = yield act(
                Shell,
                command=CONFIG_PROBE,
                name="Get defaults from containerd.",
                sudo=True,
            )
            if result["exit_status"] != 0:
                raise CommandError(
                    host.name,
                    CONFIG_PROBE,
                    result["exit_status"],
                    result["stderr"],
                )
            content = (
                apply_cgroup_systemd(result["stdout"])
                if plan.cgroup_systemd
                else result["stdout"]
            )
            yield from configure(plan, content)(host)

        # The handler wave: ``meta: flush_handlers``, read against the wave that
        # just closed (D10). The checkpoint has to sit here -- one placed after
        # the handler would read the restart's own entries instead.
        report = yield checkpoint("configure done")
        notified = changed_hosts(report, NOTIFYING)
        yield from handler(notified)(host)

    return deploy


__all__ = [
    "ContainerdVars",
    "containerd",
]
