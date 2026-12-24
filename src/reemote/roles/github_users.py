# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The GitHub users role (migrated from ``geerlingguy.github-users``).
#
# Creates the accounts named in ``github_users`` on Ubuntu, RedHat and Alpine
# hosts, fills each one's ``~/.ssh/authorized_keys`` from the public keys that
# account publishes on GitHub (``<github_url>/<user>.keys``), and removes the
# accounts named in ``github_users_absent``. :func:`github_users` is the whole
# three-task list and :class:`GithubUsersVars` is ``defaults/main.yml``, bound
# from the inventory entry's ``github_users`` role mapping by
# :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"``, ``"RedHat"`` and ``"Alpine"`` OS families
# -- every family the inventory schema allows, because the upstream tasks are
# family-agnostic account management (no package module, no service, no
# ``include_vars`` dispatch; deviation D1). A host outside them returns before
# its first ``yield`` and emits no requests, no barriers and no log lines.
#
# The stream is one deploy body of two request stages and one ``control``
# barrier (design doc section 5.7), in the role's task order:
#
# 0. :func:`create_users` -- task 1, one :func:`~reemote.modules.server.user`
#    request per account, home and shell pinned (the whole of wave 0).
# 1. ``control(fetch_github_keys, urls)`` -- the ``authorized_key`` URL read,
#    published keys parsed into literal key strings; the barrier closes
#    wave 0 and its answer is what wave 1's requests are built from.
# 2. :func:`authorize_keys` then :func:`remove_absent` -- tasks 2 and 3, in
#    task order (wave 1); the driver applies a request before it pulls the
#    next one, so a user exists before its key file is written and every
#    removal runs after every key write, with no wave of its own.
#
# With an empty ``users`` list there is nothing to fetch, so the barrier is
# skipped and the removals land in wave 0: a ``dry=True`` preview of that
# configuration plans every request it has.
#
# Deviations from the Ansible role, all deliberate:
#
# * **D1** the target set is the three families the inventory schema allows.
#   Upstream ``meta/main.yml`` names Ubuntu/Debian/Fedora/openSUSE/FreeBSD plus
#   ``GenericLinux``/``GenericUNIX`` and never names Alpine, but its tasks
#   contain no OS branch at all and Ansible's own ``user`` module ships a
#   BusyBox (Alpine) backend, so Alpine is supported upstream in fact.
# * **D2** the default login shell is **per-family** (:data:`DEFAULT_SHELLS`:
#   ``/bin/bash`` on Ubuntu and RedHat, ``/bin/sh`` on Alpine) instead of the
#   role's one hard-coded ``/bin/bash`` -- a stock Alpine image ships no bash,
#   so the upstream default writes an unusable shell there. An entry's own
#   ``shell`` always wins, exactly as ``item.shell | default(...)`` did.
# * **D3** the ``.keys`` URLs are read **control-side** in one ``control``
#   barrier and parsed into literal key strings; Ansible's ``authorized_key``
#   downloads the URL on the target, which reemote has no transport for. The
#   controller needs egress to :attr:`GithubUsersVars.url`; a fetch failure
#   (a 404 for an unknown account) aborts the run before any key file is
#   touched, and all users of one host are fetched in one barrier, so one
#   wave boundary sits between the creations and the key writes.
# * **D4** ``manage_dir: true`` and the default path become the explicit
#   ``authorized_key_directory``/``authorized_key_filename`` pair built from
#   the plan's ``/home/<user>`` -- the same home task 1 pinned -- so the
#   operation never resolves the ``Home`` fact for a user this run created.
# * **D5** ``exclusive`` maps to ``delete_keys``: the file is rewritten to
#   exactly the published keys, comments and blank lines included in the
#   discard. An empty ``.keys`` answer therefore *clears* the file rather than
#   being read as "no data to act on".
# * **D6** ``createhome: true`` maps to ``create_home=True`` and reemote's
#   ``ensure_home`` (on by default) additionally re-creates and re-owns a
#   missing home for an *existing* user, which upstream only does at creation.
# * **D7** the play's ``become: true`` becomes an escalation meta-parameter on
#   every request; reemote has no play-level privilege, and the run-as identity
#   and its password come from the inventory ``privilege`` section, never from
#   an operation argument. *Which* tool is asked for is D9.
# * **D8** Alpine account management runs BusyBox's own tools, as upstream's
#   ``user`` module does: :func:`~reemote.modules.server.user` resolves the
#   ``addgroup`` applet to the ``busybox`` binary and renders
#   ``adduser -D``/``deluser`` when the two are the same file (issues #77,
#   #89), so a stock Alpine host needs no ``shadow`` package while an Ubuntu
#   host carrying ``busybox-static`` keeps its own ``useradd``. Secondary
#   membership lands as the two-argument
#   ``adduser``/``delgroup`` forms; the change the role never asks for
#   (``usermod``-style edits, forced removal) raises ``OperationError`` there
#   rather than being silently dropped.
# * **D9** the escalation tool defaults **per family**
#   (:data:`DEFAULT_BECOME_METHODS`: ``sudo`` on Ubuntu and RedHat, ``doas`` on
#   Alpine) and is overridable with ``become_method`` (``sudo``, ``doas``,
#   ``su`` or ``none``). Ansible picks the tool with the inventory's
#   ``ansible_become_method``; a stock Alpine image ships no sudo at all -- only
#   a passwordless ``doas`` -- so the sudo-only spelling the other roles use
#   cannot elevate there.
# * **D10** the elevated *read* an operation falls back to when the login user
#   cannot see a path picks its own escalation tool per host -- an explicit
#   inventory ``privilege.method``, else a ``sudo`` then ``doas`` then ``su``
#   probe -- instead of inheriting the request's ``become_method``. ``useradd
#   -m``'s ``0750`` home (BusyBox ``adduser -D``'s ``2755``) hides the key file
#   from the login user on every later pass, so the read-back needs root, and a
#   fact's ``process()`` has no request to read a flag from: ``op``'s
#   meta-parameters deliberately provide no channel into it. Issue #78 gave
#   every elevated read that host-side choice, so a sudo-less Alpine
#   re-verifies through ``doas`` and converges on a repeat run, and a host that
#   can elevate with nothing reads the path as absent rather than aborting.
#   The two choices agree on a stock Alpine image, which ships only ``doas``,
#   and can differ on a host carrying both tools.
# """

from collections.abc import Generator, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from ..core import op
from ..hosts import Host
from ..modules import files, server
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, control

# --- role constants (defaults/main.yml, frozen per family) --------------------

#: The families this role deploys to -- every family the inventory schema
#: allows, because the upstream tasks carry no OS branch at all (deviation D1).
TARGET_FAMILIES: tuple[str, ...] = ("Ubuntu", "RedHat", "Alpine")

#: The role's ``github_url`` default: the base the ``.keys`` endpoint hangs off.
DEFAULT_URL = "https://github.com"

#: ``item.shell | default('/bin/bash')``, per family (deviation D2): Alpine
#: ships no bash, so the upstream default would record an unusable shell.
DEFAULT_SHELLS: dict[str, str] = {
    "Ubuntu": "/bin/bash",
    "RedHat": "/bin/bash",
    "Alpine": "/bin/sh",
}

#: ``become: true`` per family (deviation D9): a stock Alpine image ships no
#: sudo at all, only a passwordless ``doas``.
DEFAULT_BECOME_METHODS: dict[str, str] = {
    "Ubuntu": "sudo",
    "RedHat": "sudo",
    "Alpine": "doas",
}

#: The escalation tools ``become_method`` accepts -- the three meta-parameters
#: :func:`~reemote.core.op` takes, plus ``"none"`` for Ansible's
#: ``become: false``.
BECOME_METHODS: tuple[str, ...] = ("sudo", "doas", "su", "none")


class GithubUserSpec(BaseModel):
    """One ``github_users`` (or ``github_users_absent``) list item.

    The role accepts both of the shapes its ``item.name | default(item)``
    idiom produced: a bare account-name string, or a mapping naming the
    account plus its ``shell`` and ``groups``. ``groups`` accepts either form
    the README publishes -- a comma-separated string or a YAML list -- and is
    stored as a tuple, which is what :func:`~reemote.modules.server.user`
    needs to keep the request hashable.

    Only :attr:`name` is read for an entry of ``absent``; a ``shell`` or
    ``groups`` key there is accepted and unused, exactly as the role's
    deletion task ignores it.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The account name (``item.name | default(item)``).
    name: str
    #: The login shell; ``None`` takes :data:`DEFAULT_SHELLS` for the family.
    shell: str | None = None
    #: The secondary groups. ``None`` means the entry omitted the key --
    #: upstream's ``default(omit)``, which leaves membership alone; an
    #: explicit empty tuple reconciles it to *no* secondary groups.
    groups: tuple[str, ...] | None = None

    @model_validator(mode="before")
    @classmethod
    def _normalize_item(cls, data: Any) -> Any:
        """Accept a bare name string and either ``groups`` spelling.

        Pure shape normalisation, done before pydantic sees the value: the
        role's Jinja did the same two things (``default(item)`` for a string
        item, and the ``user`` module's comma-separated ``groups`` text). An
        omitted ``groups`` key stays absent so it still resolves to ``None``
        rather than to the empty tuple.
        """
        if isinstance(data, str):
            return {"name": data}
        if isinstance(data, Mapping):
            raw = dict(data)
            groups = raw.get("groups")
            if isinstance(groups, str):
                raw["groups"] = tuple(
                    part
                    for part in (chunk.strip() for chunk in groups.split(","))
                    if part
                )
            elif isinstance(groups, (list, tuple)):
                raw["groups"] = tuple(
                    part for part in (str(entry).strip() for entry in groups) if part
                )
            return raw
        return data

    @field_validator("name")
    @classmethod
    def _name_non_empty(cls, value: str) -> str:
        """A blank account name would reach ``useradd`` with no argument."""
        if not value.strip():
            raise ValueError("name must be a non-empty account name")
        return value

    @field_validator("shell")
    @classmethod
    def _shell_non_empty(cls, value: str | None) -> str | None:
        """An explicit empty shell is a mistake, not "take the default"."""
        if value is not None and not value.strip():
            raise ValueError("shell must be a non-empty path or null")
        return value


class GithubUsersVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``github_users`` role mapping, so ``users`` there sets
    :attr:`users` (upstream ``github_users``) and ``url`` sets
    :attr:`url` (upstream ``github_url``). Sequences are tuples so the frozen
    model stays hashable through the deploy body.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The accounts to create and authorize (``github_users``).
    users: tuple[GithubUserSpec, ...] = ()
    #: The accounts to delete afterwards (``github_users_absent``).
    absent: tuple[GithubUserSpec, ...] = ()
    #: ``github_users_authorized_keys_exclusive``: rewrite rather than append.
    authorized_keys_exclusive: bool = True
    #: ``github_url``: the base the ``/<user>.keys`` endpoint hangs off.
    url: str = DEFAULT_URL
    #: The escalation tool to ask for (D9). ``None`` -- the default -- takes
    #: :data:`DEFAULT_BECOME_METHODS` for the host's family; Ansible's
    #: counterpart is the inventory's ``ansible_become_method``.
    become_method: str | None = None

    @field_validator("url")
    @classmethod
    def _url_is_an_http_base(cls, value: str) -> str:
        """Keep the URL a fetchable base: http(s), non-empty, no trailing slash.

        :func:`files.fetch_url` rejects any other scheme, and the key URL is
        built by joining this base with ``<name>.keys``, so a trailing slash
        would produce a double one.
        """
        if not value.startswith(("http://", "https://")):
            raise ValueError(f"url must be an http(s) URL, got {value!r}")
        return value.rstrip("/")

    @field_validator("become_method")
    @classmethod
    def _become_method_is_known(cls, value: str | None) -> str | None:
        """Only the three meta-parameters, or ``none``; anything else is a typo."""
        if value is not None and value not in BECOME_METHODS:
            raise ValueError(
                f"become_method must be one of {BECOME_METHODS}, got {value!r}"
            )
        return value

    @field_validator("users", "absent")
    @classmethod
    def _no_duplicate_names(
        cls, value: tuple[GithubUserSpec, ...]
    ) -> tuple[GithubUserSpec, ...]:
        """One account named twice is a conflict the role silently ran twice."""
        names = [entry.name for entry in value]
        if len(names) != len(set(names)):
            raise ValueError("account names must be unique within a list")
        return value


@dataclass(frozen=True)
class GithubAccountPlan:
    """One account's resolved create/authorize targets.

    Built by :func:`github_users_plan` from the entry, the family and the
    configured base URL, so every value the requests interpolate is decided
    before a request is built -- the home the key file lives under is the same
    string in both stages by construction (deviation D4).
    """

    name: str
    shell: str
    home: str
    groups: tuple[str, ...] | None
    key_url: str


@dataclass(frozen=True)
class GithubUsersPlan:
    """One host's whole resolved task list, in the role's task order."""

    accounts: tuple[GithubAccountPlan, ...]
    key_urls: tuple[str, ...]
    absent: tuple[str, ...]
    exclusive: bool
    become: str


def github_users_plan(hv: GithubUsersVars, family: str) -> GithubUsersPlan:
    """Resolve the entries, the key URLs and the per-family shell for one host.

    Pure: no host read, no IO. The family decides only the default shell
    (deviation D2) -- an entry that names a ``shell`` keeps it, which is what
    ``item.shell | default('/bin/bash')`` did -- and the default escalation
    tool (D9).
    """
    default_shell = DEFAULT_SHELLS[family]
    accounts = tuple(
        GithubAccountPlan(
            name=entry.name,
            shell=entry.shell or default_shell,
            home=f"/home/{entry.name}",
            groups=entry.groups,
            key_url=f"{hv.url}/{entry.name}.keys",
        )
        for entry in hv.users
    )
    return GithubUsersPlan(
        accounts=accounts,
        key_urls=tuple(account.key_url for account in accounts),
        absent=tuple(entry.name for entry in hv.absent),
        exclusive=hv.authorized_keys_exclusive,
        become=hv.become_method or DEFAULT_BECOME_METHODS[family],
    )


def parse_github_keys(text: str) -> tuple[str, ...]:
    """The published-key body to the literal key strings ``authorized_key`` got.

    GitHub's ``/<user>.keys`` endpoint returns one public key per line. Blank
    lines and ``#`` comment lines carry no key, so they are dropped; every
    remaining line is forwarded verbatim, options and comment field included,
    because :func:`~reemote.modules.server.user_authorized_keys` compares keys
    as whole strings (deviation D5).
    """
    return tuple(
        stripped
        for stripped in (line.strip() for line in text.splitlines())
        if stripped and not stripped.startswith("#")
    )


async def fetch_github_keys(urls: tuple[str, ...]) -> tuple[tuple[str, ...], ...]:
    """Fetch every ``<github_url>/<user>.keys`` body and parse it (deviation D3).

    Control-side IO run by the ``control`` barrier, never an operation:
    :func:`~reemote.modules.files.fetch_url` is a coroutine helper and reemote
    has no target-side URL transport. The result is aligned with
    :attr:`GithubUsersPlan.key_urls` by position, so the body can zip it back
    onto the accounts without a dict (which would not be hashable anyway). An
    unreachable URL, a non-2xx response or a non-UTF-8 body raises
    ``OSError``/``ValueError`` out of the barrier, before a key file is written.
    """
    bodies: list[tuple[str, ...]] = []
    for url in urls:
        bodies.append(parse_github_keys(await files.fetch_url(url)))
    return tuple(bodies)


# --- the deploy stages (each returns a per-host generator) --------------------


def privilege_kwargs(method: str) -> dict[str, bool]:
    """The resolved become method as :func:`~reemote.core.op` flags (D9).

    ``op`` takes ``sudo``, ``doas`` and ``su`` as meta-parameters and combines
    them in the fixed order doas then sudo then su, so exactly one is ever set
    here; ``"none"`` sets none at all, which is Ansible's ``become: false``.
    The run-as user and its password stay in the inventory ``privilege``
    section, where the driver reads them.

    This reaches the request's own commands only. The elevated *read* an
    operation falls back to when the login user cannot see a path chooses its
    own tool host-side -- the inventory's ``privilege.method``, else a
    ``sudo``/``doas``/``su`` probe (deviation D10).
    """
    if method == "none":
        return {}
    return {method: True}


def create_users(plan: GithubUsersPlan) -> Deploy:
    """Task 1, ``user: state=present`` over ``github_users`` (requests 1..N).

    Every Jinja default is already frozen in the plan: the home is the
    ``/home/<name>`` the task templated, the shell the per-family default or
    the entry's own (D2), and ``groups`` is ``None`` exactly where the task
    passed ``default(omit)`` -- which is the *leave membership alone* state,
    while an explicit ``()`` reconciles to no secondary groups. ``create_home``
    is the task's ``createhome: true`` (D6); the request elevates (D7/D9).
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        for account in plan.accounts:
            yield op(
                server.user,
                name=f"GitHub user present ({account.name})",
                user=account.name,
                shell=account.shell,
                home=account.home,
                groups=account.groups,
                create_home=True,
                **privilege_kwargs(plan.become),
            )

    return deploy


def authorize_keys(
    plan: GithubUsersPlan, bundles: tuple[tuple[str, ...], ...]
) -> Deploy:
    """Task 2, ``authorized_key: key=<url>`` over ``github_users`` (requests N+1..).

    ``bundles`` is the ``control`` barrier's parsed answer, aligned with
    :attr:`GithubUsersPlan.accounts` by position. The explicit directory and
    filename replace ``manage_dir: true`` and the module's default path (D4):
    the home this run just pinned is the path, so no ``Home`` fact read is
    needed for a user who did not exist before the wave. ``delete_keys`` is
    the role's ``exclusive`` (D5), and writing into another user's ``~/.ssh``
    needs root (D7/D9).
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        for account, keys in zip(plan.accounts, bundles, strict=True):
            yield op(
                server.user_authorized_keys,
                name=f"GitHub authorized keys ({account.name})",
                user=account.name,
                public_keys=keys,
                delete_keys=plan.exclusive,
                authorized_key_directory=f"{account.home}/.ssh",
                authorized_key_filename="authorized_keys",
                **privilege_kwargs(plan.become),
            )

    return deploy


def remove_absent(plan: GithubUsersPlan) -> Deploy:
    """Task 3, ``user: state=absent`` over ``github_users_absent`` (last requests).

    A bare removal: the role passes no ``remove``, so the home and mail spool
    stay behind (``remove_home=False``, the default). Running after every key
    write keeps the role's task order; an account that is already gone plans
    nothing, so a converged host no-ops.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        for name in plan.absent:
            yield op(
                server.user,
                name=f"GitHub user absent ({name})",
                user=name,
                present=False,
                **privilege_kwargs(plan.become),
            )

    return deploy


# --- the factory --------------------------------------------------------------


def github_users(v: VarsSet[GithubUsersVars]) -> Deploy:
    """Create GitHub-backed accounts and authorize their published keys.

    Args:
        v: The role's resolved variables, one :class:`GithubUsersVars` per
            host (``resolve_vars(GithubUsersVars, "github_users", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`. Publishes nothing, so the
        generator returns ``None``; a composing role sequences it with
        ``yield from scoped("github_users", github_users(v))(host)``.

    Raises:
        OSError: A ``.keys`` URL is unreachable or answers non-2xx -- raised
            out of the ``control`` barrier, after the accounts exist and
            before any key file is written.
        ValueError: A role variable is invalid (raised by pydantic while the
            variables are resolved), or a fetched body is not UTF-8 text.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        # The family guard is the body's opening ``if`` (model rule 7, D1): an
        # off-target host returns before it resolves its variables or yields
        # anything, so it needs no vars entry and emits no request/barrier.
        if host.family not in TARGET_FAMILIES:
            return
        hv = v.for_host(host)
        plan = github_users_plan(hv, host.family)

        # Wave 0: task 1, the account creations.
        yield from create_users(plan)(host)

        if plan.accounts:
            # The barrier closes wave 0: it is the role's only read of anything
            # outside the inventory, and it takes per-host variable state, so it
            # runs on the controller (D3). One barrier for the whole list.
            bundles = yield control(
                fetch_github_keys,
                plan.key_urls,
                name="Fetch GitHub public keys",
                preview=tuple(() for _ in plan.accounts),
            )
            # Wave 1: tasks 2 and 3 in task order. The driver applies each
            # request before pulling the next, so no further barrier is
            # needed between the key writes and the removals.
            yield from authorize_keys(plan, bundles)(host)
        yield from remove_absent(plan)(host)

    return deploy


__all__ = [
    "GithubUserSpec",
    "GithubUsersVars",
    "github_users",
]
