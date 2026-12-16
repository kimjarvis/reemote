# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: create, adjust and remove a user account on real hosts of every family.

This is a *usage* example, not part of the library. It shows reemote's
``server.user`` operation, baseline ``server.user`` parity for user
accounts: the deploy creates a ``deploy`` service account with a login
shell and a GECOS comment, puts it in the ``apps`` group, then *appends*
the ``staff`` group to it, normalizes an ``audit`` account to *no*
secondary groups and *no* GECOS comment (the explicit empty values
``groups=()``/``comment=""``), and finally removes a ``legacy`` account that
is no longer wanted -- all elevated, because ``useradd``,
``usermod``, ``userdel`` and the home-directory ``mkdir``/``chown`` pair
all need root.

The operation is idempotent: it reads the ``Users`` fact (every
``/etc/passwd`` row joined with ``id``'s groups, the ``lastlog`` row and the
shadow hash) and yields a command only where the account differs from the
request -- ``useradd`` for an
absent user, a ``usermod`` carrying just the differing fields for a
present one, ``userdel`` for ``present=False`` (the legacy account asks
``remove_home``/``force``, so it renders ``userdel -rf``). A second run therefore
plans no change. Two details are worth seeing in the plan:

* the ``ensure_home`` branch (on by default) is the baseline's delegation to
  ``files.directory``, inlined as ``mkdir -p /home/deploy`` plus ``chown
  deploy:deploy /home/deploy`` when the home is missing, a plain
  ``chown`` when only the owner differs, and no command at all when the
  home is a symlink. ``create_home=False`` here means ``useradd`` builds
  nothing from the skeleton, so that pair is what actually creates the
  directory;
* the append step shows the per-phase fact cache. In the *plan* both user
  requests read the same pre-deployment state, so both show a change; in
  the *apply* each step re-reads the facts, so step 4 sees the groups
  step 3 wrote and sends only ``usermod -a -G staff``.

``groups`` is passed as a tuple: every ``op()`` argument must stay
hashable for ``compose(dedupe=True)``, so a list would be rejected with
``UnhashableArgumentError``. The two secondary groups are created first
by ``server.group`` requests, which the lockstep barrier completes before
the account is touched. The audit step shows the empty-value states: an
explicit ``groups=()`` reconciles the account to no secondary memberships
(``usermod -G ''``, the Ansible ``groups: ""`` normalization) and
``comment=""`` clears the GECOS field (``usermod -c ''``), each planned
only while the ``Users`` fact still shows something to clear -- ``None``,
the default, would leave both alone. The baseline's ``public_keys``/``delete_keys`` options
are deliberately dropped -- that branch rides ``files.line`` appends and
an elevated ``files.put``, neither of which reemote has -- so the script
manages no ``authorized_keys`` file; the baseline's plan-time ``Which`` guards
are dropped too, so a missing ``useradd`` surfaces at apply as
``CommandNotFoundError`` from the exit status. ``password`` is also left
unset here: it takes a pre-encrypted shadow hash, which a shared demo
inventory should not carry.

Unlike the pytest suite -- which injects the test framework's
``SimulatedHost`` via ``run``'s ``host_factory`` and never touches the
network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection, reads ``/etc/passwd``, ``/etc/group``, ``/etc/shadow`` and the
home directory status for real, and runs the account commands under sudo
where needed.

Every failure mode of the run -- an unreachable host, a rejected
elevation, an ``OperationError`` for a home path that exists as something
other than a directory, or a ``useradd``/``usermod`` that exits non-zero
(a group that turns out to be missing, for instance) -- reaches ``main``
as a typed error whose message already names the host, so ``main`` catches
them and prints one line each instead of a traceback.

Note that the ``legacy`` removal is irreversible: the example snapshots the
``Users`` and ``Groups`` facts before applying and a cleanup deploy in a
``finally`` removes the ``deploy`` and ``audit`` accounts it created, restores
the fields it changed on pre-existing accounts, and removes the ``apps`` and
``staff`` groups it created, so the account table comes back as it was found
-- but a ``legacy`` account that existed before the run and was removed with
its home directory cannot be recreated faithfully. On a BusyBox host the
cleanup cannot restore a shell or GECOS comment it changed on an existing
account, because BusyBox ``modpasswd``/``adduser`` cannot update those fields;
secondary groups are restored on every family. On the shadow-suite hosts a
pre-existing ``deploy`` account whose login shell was empty also keeps the
login shell the deploy set: ``server.user`` treats an empty ``shell`` request
as leave-alone on update, so the cleanup skips that futile restore.
``--check`` (``-c``) stops after the read-only dry plan and skips the cleanup
because nothing is applied.

No supporting software is provided: the example relies only on the base
system's account tools.

No request carries a ``when`` guard: the state this operation manages exists
on every Linux distribution, so the deploy runs on the ``"Alpine"``,
``"Ubuntu"`` and ``"RedHat"`` hosts alike and no step renders as
``[skipped: when guard ...]`` in its lockstep slot. What does differ by family
is the escalator: ``is_alpine`` reads the static ``host.family`` and each
request passes ``sudo=not doas, doas=doas``, because the Alpine demo host
ships no ``sudo`` binary at all and its elevated commands have to ride the
driver's passwordless ``doas -n``. The login shell is picked the same way
(``login_shell``): the busybox Alpine host has ``/bin/ash`` and no
``/bin/bash``, and ``useradd -s`` would reject a missing shell. The account
commands name their backend the same static way (``busybox_accounts``) rather
than leaving it to the operation's own probe: the probe resolves the
``addgroup`` applet to the busybox binary and so would answer correctly here
(issue #89), but the static choice costs no extra fact round-trip and holds the
demo's commands fixed whatever each host has installed.

One BusyBox limit stays visible in this deploy: ``deluser`` has no ``-f``, so
the forced ``legacy`` removal would raise ``OperationError`` on a BusyBox host
that actually carries the account. No demo host does, so the step plans no
change there.

The inventory is read from the file named by ``--inventory`` (e.g. ``inventory.json``);
edit that file to target your machines.

Run it with::

    uv run python examples/modules/server/server_op_user.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationError,
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    server,
    validate_inventory,
)

# The server provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_server`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_server import inventory_parser


def is_alpine(host: Host) -> bool:
    """Whether the host escalates with ``doas`` rather than ``sudo``.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, so both deploy phases
    reach the same decision and the determinism guard holds. It is *not* a
    ``when`` guard -- no request is skipped on any host -- but the escalator
    choice: the Alpine demo host ships no ``sudo`` binary at all, so its
    elevated commands need the driver's passwordless ``doas -n``, while the
    Ubuntu and RedHat hosts elevate through ``sudo``.
    """
    return host.family == "Alpine"


def login_shell(host: Host) -> str:
    """The login shell to give the accounts on this host.

    Reads only the static ``host.family``: the Alpine demo host is a busybox
    system that ships ``/bin/ash`` and no ``/bin/bash``, while the Ubuntu and
    RedHat hosts both have bash. This is an argument choice, not a ``when``
    guard -- every host still gets the same account requests, and a shell the
    host does not have would make ``useradd``/``usermod`` fail.
    """
    return "/bin/ash" if host.family == "Alpine" else "/bin/bash"


def busybox_accounts(host: Host) -> bool:
    """Whether this host's account tools are the BusyBox applets.

    Reads only the static ``host.family``: the Alpine host manages accounts
    through ``adduser``/``deluser``/``addgroup``, while the Ubuntu and RedHat
    hosts use the shadow suite (``useradd``/``usermod``/``userdel``). Passing
    it as the operations' ``busybox=`` argument pins that backend rather than
    leaving it to the automatic probe, which resolves the ``addgroup`` applet
    to the busybox binary and so answers correctly even on the Ubuntu demo
    host, where a ``busybox`` binary is installed without being used for
    account management (issue #89); the static choice costs no extra fact
    round-trip. It selects command spelling, not eligibility: no request is
    skipped on any host.
    """
    return host.family == "Alpine"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Create the deploy account, append a group, normalize audit, remove legacy.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases -- the per-host choices (escalator, login shell and
    ``busybox=`` backend) all read the static ``host.family``; whether each
    account already exists -- and which of its fields differ -- is decided
    inside the operation against the freshly
    gathered ``Users`` fact, per phase.
    """
    doas = is_alpine(host)
    busybox = busybox_accounts(host)
    # Prerequisites first: the lockstep barrier finishes both group steps
    # before any host touches an account, so ``-G apps`` and the appended
    # ``-G staff`` always name groups that exist.
    yield op(
        server.group,
        name="Create the apps group",
        group="apps",
        busybox=busybox,
        sudo=not doas,
        doas=doas,
    )
    yield op(
        server.group,
        name="Create the staff group",
        group="staff",
        busybox=busybox,
        sudo=not doas,
        doas=doas,
    )
    # An absent account: ``useradd`` plus, through ``ensure_home``, the
    # ``mkdir -p``/``chown`` pair for ``/home/deploy``. A present one gets
    # only the fields that differ.
    yield op(
        server.user,
        name="Create the deploy account",
        user="deploy",
        shell=login_shell(host),
        comment="Deployment service account",
        groups=("apps",),
        busybox=busybox,
        sudo=not doas,
        doas=doas,
    )
    # ``append=True`` adds memberships without removing any: in the apply
    # phase the account already has ``apps``, so only ``staff`` rides the
    # ``usermod -a -G``.
    yield op(
        server.user,
        name="Append the staff group to the deploy account",
        user="deploy",
        groups=("staff",),
        append=True,
        busybox=busybox,
        sudo=not doas,
        doas=doas,
    )
    # Explicit empty values are declarable states, not "leave alone" (that
    # is None, the default): groups=() reconciles the audit account to no
    # secondary memberships (usermod -G '') and comment="" clears its GECOS
    # field (usermod -c ''), each planned only while the Users fact still
    # shows something to clear. An absent audit account is created plain:
    # useradd without -G/-c already matches the empty state.
    yield op(
        server.user,
        name="Normalize the audit account",
        user="audit",
        groups=(),
        comment="",
        busybox=busybox,
        sudo=not doas,
        doas=doas,
    )
    # The mirror image: ``userdel`` only where the account exists. ``force``
    # (``userdel -f``) refuses a removal that a logged-in session would block,
    # and ``remove_home`` (``userdel -r``) also deletes the home directory and
    # mail spool -- one ``userdel -rf legacy`` descriptor, planned only while
    # the account is still listed, so a re-run is a no-op.
    yield op(
        server.user,
        name="Remove the legacy account",
        user="legacy",
        present=False,
        remove_home=True,
        force=True,
        busybox=busybox,
        sudo=not doas,
        doas=doas,
    )


async def _read_accounts(
    inventory: list[dict[str, Any]],
) -> dict[str, tuple[dict[str, Any], frozenset[str]]]:
    """One unprivileged ``Users`` + ``Groups`` snapshot over every host.

    Each host is mapped to its pre-run user mapping and group-name set, so the
    cleanup deploy can remove only the accounts and groups this example created
    and restore fields it changed on pre-existing ones. Every connection opened
    here is closed again, whatever the gathers raise.
    """
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        users = await gather_fact(hosts, server.Users)
        groups = await gather_fact(hosts, server.Groups)
        return {
            host.name: (users[host.name], frozenset(groups[host.name]))
            for host in hosts
        }
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


def build_cleanup(
    snapshot: dict[str, tuple[dict[str, Any], frozenset[str]]],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Cleanup factory: remove created accounts/groups and restore changed fields.

    *snapshot* maps each host name to its pre-run users mapping and group-name
    set. The returned deploy removes each managed account that was absent and
    each managed group that was absent, and restores the pre-run secondary
    groups, shell and GECOS comment of accounts that already existed (shell and
    comment only on families whose tools support updating them, and shell only
    when the prior shell was non-empty because ``server.user`` treats an empty
    ``shell`` request as leave-alone on update). Both phases
    look the host up in the frozen mapping, so the sequence is deterministic,
    and a run that already restored the account table is a no-op.
    """

    def cleanup_accounts(host: Host) -> Generator[OperationRequest]:
        doas = is_alpine(host)
        busybox = busybox_accounts(host)
        prior_users, prior_groups = snapshot.get(
            host.name, ({}, frozenset())
        )
        # Remove the accounts this example created, before touching groups.
        for account in ("deploy", "audit"):
            if account not in prior_users:
                yield op(
                    server.user,
                    name=f"Remove the example {account} account",
                    user=account,
                    present=False,
                    remove_home=True,
                    busybox=busybox,
                    sudo=not doas,
                    doas=doas,
                )
        # Restore fields the deploy changed on pre-existing accounts.
        prior_deploy = prior_users.get("deploy")
        if prior_deploy is not None:
            prior_members = tuple(prior_deploy.get("groups") or ())
            restore_groups = frozenset(prior_members) != frozenset({"apps", "staff"})
            prior_shell = prior_deploy.get("shell") or ""
            # ``server.user`` treats an empty shell as leave-alone on update,
            # so an empty login shell cannot be restored; skip the futile
            # request and keep the documented edge case explicit.
            restore_shell = (
                not busybox
                and bool(prior_shell)
                and prior_shell != login_shell(host)
            )
            restore_comment = (
                not busybox
                and (prior_deploy.get("comment") or "")
                != "Deployment service account"
            )
            if restore_groups or restore_shell or restore_comment:
                kwargs: dict[str, Any] = {
                    "busybox": busybox,
                    "sudo": not doas,
                    "doas": doas,
                }
                if restore_groups:
                    kwargs["groups"] = prior_members
                if restore_shell:
                    kwargs["shell"] = prior_shell
                if restore_comment:
                    kwargs["comment"] = prior_deploy.get("comment") or ""
                yield op(
                    server.user,
                    name="Restore the deploy account fields",
                    user="deploy",
                    **kwargs,
                )
        prior_audit = prior_users.get("audit")
        if prior_audit is not None:
            prior_members = tuple(prior_audit.get("groups") or ())
            restore_groups = bool(prior_members)
            restore_comment = (
                not busybox
                and bool(prior_audit.get("comment"))
            )
            if restore_groups or restore_comment:
                kwargs = {
                    "busybox": busybox,
                    "sudo": not doas,
                    "doas": doas,
                }
                if restore_groups:
                    kwargs["groups"] = prior_members
                if restore_comment:
                    kwargs["comment"] = prior_audit.get("comment")
                yield op(
                    server.user,
                    name="Restore the audit account fields",
                    user="audit",
                    **kwargs,
                )
        # Remove only the groups this example created, after the accounts.
        for group in ("apps", "staff"):
            if group not in prior_groups:
                yield op(
                    server.group,
                    name=f"Remove the example {group} group",
                    group=group,
                    present=False,
                    busybox=busybox,
                    sudo=not doas,
                    doas=doas,
                )

    return cleanup_accounts


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        snapshot = await _read_accounts(inventory)
        cleanup = build_cleanup(snapshot)

        # --dry: prepare phase only. The account list, the kernel name and
        # the home directory status are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no
        # account is created, changed or removed.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts. Each step
            # re-reads the facts, so a second run of this script plans no change
            # anywhere.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Undo what this example changed whatever happened above -- the
            # shared hosts must come back as the sweep found them. A cleanup
            # failure must not replace the deploy's own error: print it and
            # exit non-zero only when the deploy itself succeeded.
            print("\n== Cleaning up the example accounts and groups ==")
            try:
                await run(inventory, cleanup)
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON. Python's
        # own message already names the file and the reason, so print just that
        # -- no host was contacted and there is no traceback worth showing.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, which is the
        # whole report -- and it fails before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except HostConnectionError as exc:
        # A host could not be reached over SSH at all. Report it plainly --
        # naming every unreachable host -- instead of dumping an asyncssh
        # traceback, and exit non-zero so the failure is script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except OperationError as exc:
        # The requested home path already exists as something other than a
        # directory (a plain file, say). The prepare phase aborted before
        # anything was sent; the message names the host and the path.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except PrivilegeError as exc:
        # The host was reached but rejected the ``sudo=True`` elevation -- a
        # wrong ``sudo_password``, or a run-as user the login user may not
        # become. One line naming the host; the detail stays on ``__cause__``.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except CommandError as exc:
        # An account command exited non-zero (``usermod`` refusing a group
        # that does not exist, for instance). The typed message already names
        # the host, the credential-free command and its stderr, so print just
        # that.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
