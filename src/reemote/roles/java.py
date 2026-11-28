# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The Java role (migrated from ``geerlingguy.java``).
#
# Installs the distribution's default OpenJDK package and optionally exports
# ``JAVA_HOME`` through a ``/etc/profile.d`` script: the version-keyed
# ``vars/Ubuntu-<major>.yml`` and ``vars/RedHat-<major>.yml`` package
# selection, the ``man1`` directory workaround (Debian bug 863199 / role
# issue #64), the apt or dnf install, and the optional ``java_home.sh``
# profile template. :func:`java` is the whole task list and :class:`JavaVars`
# is ``defaults/main.yml``, bound from the inventory entry's ``java`` role
# mapping by :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` and ``"RedHat"`` OS families -- the two
# families the role ships setup files and vars tables for (its README leads
# with "RedHat/CentOS, Amazon, and Debian/Ubuntu" and molecule's default
# instance is rockylinux9). A host outside both families (e.g. Alpine, which
# the role has no path for at all) returns before its first ``yield`` and
# emits no requests, no barriers and no log lines at all. The role's FreeBSD
# branch is out of scope (reemote is Linux-only) and its Debian release
# tables have no inventory family of their own, so its ``include_vars``
# dispatch collapses to the frozen :data:`UBUNTU_JAVA_PACKAGES`,
# :data:`REDHAT_JAVA_PACKAGES`, :data:`FEDORA_JAVA_PACKAGES` and
# :data:`AMAZON_JAVA_PACKAGES` tables below -- switched by family, then keyed
# by the gathered *major version*, which is why the role still needs a read
# of the machine before it can build a single request.
#
# The stream is two waves -- one barrier, one request wave (design doc section
# 18.12):
#
# 0. ``fact(LinuxDistribution)`` -- the family's vars table the gathered major
#    version selects on, the ≥ 18 ``man1`` gate reads, and the re-check that
#    the declared family matches the machine.
# 1. :func:`install` -- the ``man1`` directory (Ubuntu only, when gated), the
#    apt install with the folded cache refresh (D1) or the plain dnf install
#    (D6), and the JAVA_HOME profile install + mode convergence (when
#    :attr:`JavaVars.home` is set), family-agnostic like the role's final
#    template task.
#
# The role has no handlers, no ``register``/``when`` outcome reads and no
# command/shell tasks, so there is **no checkpoint and no second read**: its
# only mid-play fact was the ``include_vars`` dispatch, which now sits inside
# the body as a barrier instead of in a gather-then-factory split (the old
# example's ``build_java(plans)`` freeze disappears with the two-phase model).
# Neither raises half-applies anything: both error paths fire at the barrier,
# before the request wave is built.
#
# No template engine is needed: the role's one template is the single line
# ``export JAVA_HOME={{ java_home }}``, which :func:`render_java_home`
# reproduces with a plain f-string, so this role never imports
# :mod:`reemote.roles._render` and needs no ``reemote[templates]`` extra.
#
# Deviations from the Ansible role, all deliberate:
#
# * D1: the molecule converge playbook's apt-index refresh ``pre_task``
#   (``update_cache=true cache_valid_time=600 changed_when=false``, itself
#   gated ``when: os_family == 'Debian'``) is folded into
#   ``apt.packages(update=True, cache_valid_time=600)`` so the role is
#   self-contained on a fresh Ubuntu host; the RedHat half installs with no
#   metadata refresh, exactly as ``setup-RedHat.yml`` does. The refresh is
#   gated on the ``AptUpdateStamp`` fact against the controller's UTC clock;
#   a stale-cache refresh reports ``changed=True`` where the pre_task forced
#   ``changed_when: false``.
# * D2: the template renders with an f-string, not Jinja2 -- byte-identical
#   for this one line, trailing newline kept (the apache precedent's
#   ``keep_trailing_newline=True``).
# * D3: a gathered distribution outside the host's declared family (and a
#   RedHat-family name the role ships no vars for) fails fast at the barrier
#   instead of dispatching to another OS's vars; the raise is the role's, not
#   the driver's, because a barrier result is data.
# * D4: an unsupported release fails fast **even when the package list is
#   overridden** -- the role's ``include_vars`` runs unconditionally and
#   errors with "file not found" before the override is ever consulted.
# * D6: the RedHat family maps ``setup-RedHat.yml`` task-for-task: the
#   generic ``package:`` becomes ``dnf.packages`` under the same request
#   name. Fedora hosts read ``vars/Fedora.yml`` and Amazon hosts
#   ``vars/Amazon-<version>.yml`` exactly as upstream dispatches by
#   ``ansible_facts.distribution``; the Amazon release is keyed on the
#   gathered *major* where upstream uses the raw ``distribution_version``
#   (identical for "2" and "2023", the two shipped vars files).
# * the host-family guard is the body's opening ``if``, not a ``when=`` on
#   every request: a host outside :data:`TARGET_FAMILIES` emits no requests
#   and no ``[skipped]`` lines.
# * variable validation becomes pydantic validation: an invalid
#   :attr:`JavaVars.packages` or :attr:`JavaVars.home` raises
#   ``ValidationError`` -- a ``ValueError``, so the runner maps it -- before
#   any host is contacted (the old example's ``TypeError`` gates included).
# """

from collections.abc import Generator
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

from ..core import op
from ..hosts import Host
from ..modules import apt, dnf, files
from ..modules.server import LinuxDistribution
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, fact

# --- role constants (defaults/main.yml + vars/<OS>-*.yml, both target families) --

#: The two families the role ships setup/vars paths for; an off-family host
#: (e.g. Alpine, which upstream has no path for at all) emits nothing.
TARGET_FAMILIES: tuple[str, ...] = ("Ubuntu", "RedHat")

#: ``setup-Debian.yml``'s man-directory workaround: openjdk's postinst fails
#: on a minimal Ubuntu image without /usr/share/man/man1 (Debian bug 863199,
#: geerlingguy/ansible-role-java#64). The task runs on Ubuntu >= 18 only.
MAN_DIR = "/usr/share/man/man1"

#: ``tasks/main.yml``'s final template task destination.
JAVA_HOME_PROFILE = "/etc/profile.d/java_home.sh"

#: The gate below >= 18 for the man1 task -- the role's
#: ``distribution_version is version('18', '>=')`` condition, frozen.
MAN_DIR_MIN_MAJOR = 18

#: The molecule converge playbook's pre_task refreshes the apt index with
#: ``cache_valid_time: 600`` before the role runs; the role itself does not.
#: Folded into the install request so the role works on a fresh host
#: (deviation D1).
APT_CACHE_VALID_TIME = 600

#: The role's ``vars/Ubuntu-<major>.yml`` ``__java_packages`` lists, frozen
#: as tuples (one per supported release, exactly as the role ships them).
#: The include_vars dispatch selects by the gathered major version; an
#: unsupported major raises, as the role's include_vars would fail with
#: "file not found" (deviation D4).
UBUNTU_JAVA_PACKAGES: dict[int, tuple[str, ...]] = {
    12: ("openjdk-7-jdk",),
    14: ("openjdk-7-jdk",),
    16: ("openjdk-8-jdk",),
    18: ("openjdk-11-jdk",),
    20: ("openjdk-11-jdk",),
    22: ("openjdk-17-jdk",),
    24: ("openjdk-21-jdk",),
    26: ("openjdk-25-jdk",),
}

#: The distributions ``tasks/main.yml`` dispatches to
#: ``vars/RedHat-<major>.yml`` (its ``include_vars`` ``when:`` list, verbatim).
REDHAT_DISTRIBUTION_NAMES: tuple[str, ...] = (
    "CentOS",
    "Red Hat Enterprise Linux",
    "RedHat",
    "OracleLinux",
    "Rocky",
    "AlmaLinux",
)

#: ``vars/RedHat-<major>.yml`` ``__java_packages``, frozen like the Ubuntu
#: table; an unsupported major raises as the role's include_vars would (D4).
REDHAT_JAVA_PACKAGES: dict[int, tuple[str, ...]] = {
    7: ("java-1.8.0-openjdk",),
    8: ("java-11-openjdk",),
    9: ("java-17-openjdk",),
    10: ("java-21-openjdk",),
}

#: ``vars/Fedora.yml``, dispatched by bare distribution name (no version key).
FEDORA_JAVA_PACKAGES: tuple[str, ...] = ("java-1.8.0-openjdk",)

#: ``vars/Amazon-<version>.yml``, keyed by the gathered release the way
#: upstream keys its file names (deviation D6).
AMAZON_JAVA_PACKAGES: dict[str, tuple[str, ...]] = {
    "2": ("java-17-amazon-corretto",),
    "2023": ("java-11-amazon-corretto",),
}


# --- variables ---------------------------------------------------------------


class JavaVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``java`` role mapping, so ``packages`` and ``home``
    there set :attr:`packages` and :attr:`home`.

    The model is frozen, so it stays hashable through the deploy body
    (:class:`~reemote.rolevars.VarsSet` is closed over by the factory), and
    :attr:`packages` is a ``tuple``, never a ``list`` (design doc section 8.1).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``java_packages``: ``None`` reproduces the role's
    #: ``set_fact: java_packages={{ __java_packages | list }}`` -- the vars
    #: table selects from the gathered major version. An explicit tuple (even
    #: an empty one, which installs nothing) wins over the table.
    packages: tuple[str, ...] | None = None
    #: ``java_home``: the empty default skips the profile template task, as
    #: the role's ``when: java_home is defined and java_home != ""`` does; a
    #: non-empty value is rendered into :data:`JAVA_HOME_PROFILE`.
    home: str = ""

    @field_validator("packages", mode="before")
    @classmethod
    def _normalize_sequence(cls, value: Any) -> Any:
        """A list becomes a tuple; a non-sequence falls through for pydantic to reject."""
        if isinstance(value, (list, tuple)):
            return tuple(value)
        return value

    @field_validator("packages")
    @classmethod
    def _entries_non_empty(cls, value: tuple[str, ...] | None) -> tuple[str, ...] | None:
        """Every entry must be a non-empty package name; the empty list is valid."""
        if value is None:
            return value
        if not all(isinstance(item, str) and item for item in value):
            raise ValueError("packages must hold non-empty package names")
        return value


# --- frozen per-host plan ------------------------------------------------------


@dataclass(frozen=True)
class JavaPlan:
    """One host's resolved targets, built by :func:`java_plan` after the barrier.

    Everything the deploy reads is decided here: the family switch (which
    half of :func:`install` runs), the vars-table selection (or override), the
    >= 18 man-directory gate and the rendered JAVA_HOME profile content.
    Frozen and hashable; it replaces the old example's ``plans`` dict keyed by
    host name -- under a per-host body the plan is a local.
    """

    packages: tuple[str, ...]
    man_dir: bool
    java_home_content: str | None
    #: The declared family the plan was built for; selects ``apt`` vs ``dnf``
    #: in :func:`install`. Every other request is family-agnostic.
    family: str = "Ubuntu"


# --- pure helpers ------------------------------------------------------------


def render_java_home(java_home: str) -> str:
    """``templates/java_home.sh.j2``, pre-rendered control-side.

    The template is a single ``export JAVA_HOME={{ java_home }}`` line with no
    other Jinja2 syntax, so a plain f-string is the whole renderer -- no
    Jinja2 dependency (the apache migration needs one; this role does not,
    deviation D2). The trailing newline is kept, matching the template source
    byte-for-byte (the apache precedent's ``keep_trailing_newline=True``).
    """
    return f"export JAVA_HOME={java_home}\n"


def release_major(info: dict[str, Any]) -> int:
    """``ansible_facts.distribution_version.split('.')[0]`` from a fact read.

    The ``LinuxDistribution`` fact's ``major`` may arrive as an int or a str;
    both normalize here. A missing or non-numeric version is a hard error --
    the role's dispatch cannot run without it.
    """
    try:
        return int(info["major"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(
            "cannot read the major version from the distribution "
            f"facts (major={info.get('major')!r})"
        ) from exc


def ubuntu_major(info: dict[str, Any]) -> int:
    """The Ubuntu half of the dispatch: the name re-check, then the major.

    A host declared ``Ubuntu`` that reports another distribution is a hard
    error -- the inventory family said ``Ubuntu`` (deviation D3).
    """
    name = info.get("name")
    if name != "Ubuntu":
        raise ValueError(
            f"this role targets Ubuntu; the host reports {name!r} "
            "(LinuxDistribution.name) -- check the inventory family"
        )
    return release_major(info)


def redhat_packages(info: dict[str, Any]) -> tuple[str, ...]:
    """The RedHat half of the dispatch, mirroring the role's name switch.

    ``tasks/main.yml`` sends Fedora to ``vars/Fedora.yml``, Amazon to
    ``vars/Amazon-<version>.yml`` and the six RHEL-family names to
    ``vars/RedHat-<major>.yml``; every other gathered name fails fast
    (deviation D3), as would an unsupported release whose vars file the role
    does not ship (deviation D4). The family re-check rides along: a host
    declared RedHat that reports another family is a wrong inventory.
    """
    name = info.get("name")
    if info.get("family") != "RedHat":
        raise ValueError(
            f"this role targets the RedHat family; the host reports {name!r} "
            f"(family {info.get('family')!r}) -- check the inventory family"
        )
    if name == "Fedora":
        return FEDORA_JAVA_PACKAGES
    if name == "Amazon":
        release = str(release_major(info))
        if release not in AMAZON_JAVA_PACKAGES:
            supported = ", ".join(sorted(AMAZON_JAVA_PACKAGES))
            raise ValueError(
                f"the role ships no vars/Amazon-{release}.yml "
                f"(supported Amazon Linux releases: {supported})"
            )
        return AMAZON_JAVA_PACKAGES[release]
    if name in REDHAT_DISTRIBUTION_NAMES:
        major = release_major(info)
        if major not in REDHAT_JAVA_PACKAGES:
            supported = ", ".join(str(m) for m in sorted(REDHAT_JAVA_PACKAGES))
            raise ValueError(
                f"the role ships no vars/RedHat-{major}.yml "
                f"(supported RedHat majors: {supported})"
            )
        return REDHAT_JAVA_PACKAGES[major]
    raise ValueError(
        f"the role ships no vars for the RedHat-family distribution {name!r} "
        "(supported: " + ", ".join(REDHAT_DISTRIBUTION_NAMES) + ", Fedora, Amazon)"
    )


def java_plan(hv: JavaVars, info: dict[str, Any], family: str) -> JavaPlan:
    """Freeze every read the deploy needs: vars table, man1 gate, render.

    Pure, and called immediately after the ``LinuxDistribution`` barrier: the
    declared ``family`` picks the half of the role's ``include_vars`` dispatch
    to run, the gathered major version selects the release's package list, the
    ``>= 18`` man-directory gate is frozen (it is a ``setup-Debian.yml`` task,
    so RedHat plans never carry it), and the JAVA_HOME template becomes a
    plain ``str`` (hashable). An unknown release raises here -- the role's
    include_vars fails with "file not found" the same way, even when the
    package list is overridden (deviation D4).
    """
    man_dir = False
    if family == "Ubuntu":
        major = ubuntu_major(info)
        if major not in UBUNTU_JAVA_PACKAGES:
            supported = ", ".join(str(m) for m in sorted(UBUNTU_JAVA_PACKAGES))
            raise ValueError(
                f"the role ships no vars/Ubuntu-{major}.yml "
                f"(supported Ubuntu majors: {supported}); the role's "
                "include_vars task fails on an unsupported release the same way"
            )
        packages = UBUNTU_JAVA_PACKAGES[major]
        man_dir = major >= MAN_DIR_MIN_MAJOR
    else:
        packages = redhat_packages(info)
    if hv.packages is not None:
        packages = hv.packages
    return JavaPlan(
        packages=packages,
        man_dir=man_dir,
        java_home_content=render_java_home(hv.home) if hv.home else None,
        family=family,
    )


# --- the deploy --------------------------------------------------------------


def install(plan: JavaPlan) -> Deploy:
    """The whole role as one request wave: man1, apt-or-dnf, JAVA_HOME profile.

    Every read the role takes mid-play (the include_vars major-version
    dispatch) was frozen into the plan at the barrier, so this deploy is a
    pure function of it. Only the package request is family-aware -- the
    role's ``apt``/generic ``package:`` tasks become ``apt.packages`` on
    Ubuntu and ``dnf.packages`` on RedHat under the same request name (the
    firewall precedent); the ``setup-Debian.yml`` man1 directory is Ubuntu-only
    by upstream's own gate, and the JAVA_HOME profile lands identically on
    both families. The role has no handlers, so there is no notification
    split and no checkpoint.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if plan.man_dir:
            # setup-Debian.yml's first task, gated on Ubuntu >= 18 (frozen
            # into the plan). files.directory converges the mode on an
            # existing directory too, as Ansible's file module does.
            yield op(
                files.directory,
                name="Ensure 'man' directory exists",
                path=MAN_DIR,
                mode="0755",
                sudo=True,
            )

        if plan.family == "RedHat":
            # setup-RedHat.yml is the single generic ``package:`` task, and it
            # refreshes no metadata (deviation D6); the molecule pre_task it
            # never had is folded in only on the apt half (D1).
            yield op(
                dnf.packages,
                name="Ensure Java is installed",
                packages=plan.packages,
                sudo=True,
            )
        else:
            # Deviation D1: the role's apt task carries no update_cache; its
            # molecule converge playbook refreshes the index in a pre_task.
            # Folded in here so the role is self-contained on a fresh host.
            # The refresh is gated on the AptUpdateStamp fact against the
            # controller's UTC clock, so a converged host with a fresh cache
            # yields no update command.
            yield op(
                apt.packages,
                name="Ensure Java is installed",
                packages=plan.packages,
                update=True,
                cache_valid_time=APT_CACHE_VALID_TIME,
                sudo=True,
            )

        if plan.java_home_content is not None:
            # The template task, pre-rendered control-side (deviation D2).
            # files.install's idempotence is content-only: a converged file
            # yields no commands even if its mode drifted.
            yield op(
                files.install,
                name="Set JAVA_HOME if configured",
                content=plan.java_home_content,
                dest=JAVA_HOME_PROFILE,
                mode="0644",
                sudo=True,
            )
            # The paired files.file converges the mode:0644 the template task
            # enforces on every run -- the apache precedent's ports.conf
            # companion. A no-op when the mode already matches.
            yield op(
                files.file,
                name="Set JAVA_HOME profile script mode",
                path=JAVA_HOME_PROFILE,
                mode="0644",
                sudo=True,
            )

    return deploy


# --- the role ----------------------------------------------------------------


def java(v: VarsSet[JavaVars]) -> Deploy:
    """Install the distribution's default OpenJDK and optionally export JAVA_HOME.

    Args:
        v: The role's resolved variables, one :class:`JavaVars` per host
            (``resolve_vars(JavaVars, "java", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`. It publishes no outputs -- no
        other role consumes them -- so it returns ``None`` on every path,
        including the family guard's early return.

    Raises:
        ValueError: The gathered distribution does not match the host's
            declared Ubuntu/RedHat family, carries no readable major version,
            names a RedHat-family distribution the role ships no vars for, or
            names a release the role ships no ``vars/<OS>-<major>.yml`` for.
            Each is raised in the body, immediately after the
            ``LinuxDistribution`` barrier and before any request is built, so
            an unsupported host fails without mutating anything.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        if host.family not in TARGET_FAMILIES:
            return

        # Wave 0: the include_vars dispatch source, and the only proof that
        # the declared family matches the machine. Both error paths raise
        # here, at the barrier -- the role's only error paths, and neither
        # leaves a half-applied host because no request has been built yet.
        info = yield fact(LinuxDistribution)
        plan = java_plan(hv, info, host.family)

        # Wave 1: the whole role in one request wave. No checkpoint follows:
        # nothing reads an outcome, and a checkpoint on an unread report would
        # only add a barrier-only wave (design doc section 4.3).
        yield from install(plan)(host)

    return deploy


__all__ = [
    "JavaVars",
    "java",
]
