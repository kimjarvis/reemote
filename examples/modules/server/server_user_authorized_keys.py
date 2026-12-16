# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: authorise SSH public keys in a user's ``authorized_keys`` file.

This is a *usage* example, not part of the library. It shows reemote's
``server.user_authorized_keys`` operation, baseline
``server.user_authorized_keys`` parity for SSH keys: the deploy makes sure a
user's ``~/.ssh`` directory (mode ``700``) and ``authorized_keys`` file
(mode ``600``) exist and are owned correctly, then appends the public keys
that are not already listed -- the baseline's documented flow, minus its
controller-side key-file paths (every entry here is a literal key string).

The operation is idempotent and reads four facts. The ``Home`` fact resolves
the directory when no ``authorized_key_directory`` is passed, a private
``_KeysPathStat`` probe compares the directory and the file against the
shared ``files.Directory``/``files.File`` state, the ``AuthorizedKeys``
fact (read with the explicit key-file path) lists the keys already present,
and the ``AuthorizedKeysFile`` raw-content fact reads the file's current
text so the missing keys can be appended controller-side -- only the
missing ones ride a write. Two details are worth seeing in the
plan:

* creating a key file from nothing yields the whole setup -- ``mkdir -p`` +
  ``chmod 700`` + ``chown`` for ``~/.ssh``, then ``touch`` + ``chmod 600`` +
  ``chown`` for ``authorized_keys`` -- before the write, while a
  run where everything already matches yields nothing at all;
* the write is a spool-and-install pair: the transformed text rides an
  unprivileged scp to a ``/tmp`` spool named after the key file, then an
  ``sh -c 'mkdir -p ... && cp ... && chmod 600 ... && rm -rf ...'`` install
  overlays the key file and removes the spool directory. The scp half stays
  unprivileged even under ``sudo=True`` -- transfers never elevate -- so a
  request for another user's keys shows two privilege levels in one log.

``public_keys`` is a tuple: every ``op()`` argument must stay hashable for
``compose(dedupe=True)``, so a list would be rejected with
``UnhashableArgumentError``. Here the keys are managed for the login user
themselves -- the name is read from the inventory entry's static
``connection`` data (the ``username`` key, or its ``user`` alias), never
hard-coded, so the example follows whatever user each host logs in as --
and no elevation is needed: writing into ``~/.ssh`` under your own home is
unprivileged. Managing keys for *another* user is the mirror
case: flag the request ``sudo=True``, since the directory and file sit in
that user's home. The baseline's ``delete_keys`` option is supported as well --
a whole-file rewrite to exactly the requested keys, riding the same
spool-and-install pair -- though this example only appends.

Unlike the pytest suite -- which injects the test framework's
``SimulatedHost`` via ``run``'s ``host_factory`` and never touches the
network -- this example uses the *default* factory (``Host.from_inventory``):
each plain ``Host`` lazily opens an asyncssh connection, reads the home
directory, the ``.ssh``/``authorized_keys`` stat, the existing keys and the
key file's text for real, and runs the setup and spool-and-install commands
where they differ.

Every failure mode of the run -- an unreachable host, a rejected elevation,
an ``OperationError`` for a user the host does not know (no home directory
to resolve) or a path that exists as the wrong type (an
``authorized_keys`` that is a directory, say), or a command that exits
non-zero -- reaches ``main`` as a typed error whose message already names the
host, so ``main`` catches them and prints one line each instead of a
traceback.

The run is self-restoring: a snapshot helper reads each host's home directory,
whether ``~/.ssh`` exists and the current ``authorized_keys`` content before
the run; a cleanup deploy in a ``finally`` then removes the file if it was
absent (and the ``.ssh`` directory if this run created it) or restores the
earlier content. ``--check`` (``-c``) stops after the read-only dry plan and
skips the cleanup because nothing is applied.

**Prerequisite.** The example manages the login user's own keys and needs no
supporting software from ``provision_server.py``; it does not provision
anything itself.

No request carries a ``when`` guard: the state this operation manages exists
on every Linux distribution, so the deploy runs on the ``"Alpine"``,
``"Ubuntu"`` and ``"RedHat"`` hosts alike and no step renders as
``[skipped: when guard ...]`` in its lockstep slot. What does differ by family
is the escalator: ``is_alpine`` reads the static ``host.family`` and each
request passes ``sudo=not doas, doas=doas``, because the Alpine demo host
ships no ``sudo`` binary at all and its elevated commands have to ride the
driver's passwordless ``doas -n``.

The inventory is read from the file named by ``--inventory`` (e.g. ``inventory.json``);
edit that file to target your machines.

Run it with::

    uv run python examples/modules/server/server_user_authorized_keys.py --inventory inventory.json
"""

import asyncio
import getpass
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
    files,
    format_log,
    format_plan,
    op,
    run,
    server,
    validate_inventory,
)

# The shared provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_server`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_server import inventory_parser

# The public keys to authorise, as literal key strings (never file paths --
# The baseline's controller-side ``os.path.exists`` branch is deliberately
# dropped). A tuple, because ``op()`` arguments must stay hashable.
DESKTOP_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIDemoDesktopKeyMaterial00 desktop@home"
LAPTOP_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIDemoLaptopKeyMaterial0000 laptop@cafe"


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


def deploy(host: Host) -> Generator[OperationRequest]:
    """Authorise the demo keys in the login user's authorized_keys file.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases; whether the ``.ssh`` directory, the key file and each key
    already exist is decided inside the operation against the freshly
    gathered facts, per phase.
    """
    # The managed user is the login user themselves, read from the entry's
    # static ``connection`` data (the ``username`` key or its ``user``
    # alias) -- a hard-coded name would not exist on hosts that log in as
    # somebody else, and the operation rejects an unknown user. With no
    # username in the connection asyncssh falls back to the local user, so
    # this does too. Static data: the same name in both deploy phases.
    user = (
        host.connection.get("username")
        or host.connection.get("user")
        or getpass.getuser()
    )
    # First request: create ``~/.ssh`` (mode 700) and ``authorized_keys``
    # (mode 600) if they are missing, then append both keys. For the login
    # user's own home no elevation is needed; managing another user's keys
    # would carry ``sudo=True`` instead.
    yield op(
        server.user_authorized_keys,
        name="Authorise the desktop and laptop keys",
        user=user,
        public_keys=(DESKTOP_KEY, LAPTOP_KEY),
    )
    # Second, identical request demonstrates the per-phase fact cache: in the
    # *plan* both requests read the same pre-deployment state, so both show a
    # change; in the *apply* each step re-reads the facts, so this step sees
    # the keys the first step wrote and yields nothing -- a no-op.
    yield op(
        server.user_authorized_keys,
        name="Re-authorise the same keys (idempotence check)",
        user=user,
        public_keys=(DESKTOP_KEY, LAPTOP_KEY),
    )


async def _read_key_files(
    inventory: list[dict[str, Any]],
) -> dict[str, tuple[str, str, str | None, bool]]:
    """Snapshot each host's ``.ssh``, key-file path, prior content and presence.

    Returns ``{host.name: (ssh_dir, key_path, prior_content, dir_existed)}``
    using each host's static login user. The cleanup deploy removes a file
    that was absent or restores the earlier text.
    """
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        async def inspect(
            host: Host,
        ) -> tuple[str, str, str | None, bool]:
            user = (
                host.connection.get("username")
                or host.connection.get("user")
                or getpass.getuser()
            )
            home = await server.Home.process(host, user)
            if home is None:
                return "", "", None, False
            ssh_dir = f"{home}/.ssh"
            key_path = f"{ssh_dir}/authorized_keys"
            dir_info = await files.Directory.process(host, ssh_dir)
            dir_existed = bool(dir_info)
            prior = await server.AuthorizedKeysFile.process(host, key_path)
            return ssh_dir, key_path, prior, dir_existed

        results = await asyncio.gather(*(inspect(host) for host in hosts))
        return {host.name: result for host, result in zip(hosts, results)}
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


def build_cleanup(
    snapshot: dict[str, tuple[str, str, str | None, bool]],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Deploy factory: remove or restore the login user's key file."""

    def cleanup_keys(host: Host) -> Generator[OperationRequest]:
        entry = snapshot.get(host.name)
        if entry is None:
            return
        ssh_dir, key_path, prior_content, dir_existed = entry
        if prior_content is None:
            yield op(
                files.file,
                name="Remove the example authorized_keys",
                path=key_path,
                present=False,
            )
            if not dir_existed:
                yield op(
                    files.directory,
                    name="Remove the example .ssh directory",
                    path=ssh_dir,
                    present=False,
                )
        else:
            yield op(
                files.install,
                name="Restore the earlier authorized_keys",
                content=prior_content,
                dest=key_path,
                mode="0600",
            )

    return cleanup_keys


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

        snapshot = await _read_key_files(inventory)

        # --dry: prepare phase only. The home directory, the ``.ssh``/
        # ``authorized_keys`` stat and the existing keys are still gathered
        # over SSH (read-only) so the plan reflects each host's real
        # pre-deployment state; nothing is created and no key is appended.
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
            # Remove the file this run created (and the ``.ssh`` directory if
            # this run made it) or restore the earlier content. A cleanup
            # failure must not replace the deploy's own error: print it and
            # exit non-zero only when the deploy itself succeeded.
            print("\n== Cleaning up the example authorized_keys ==")
            try:
                await run(inventory, build_cleanup(snapshot))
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
        # The managed user does not exist on the host (no home directory to
        # resolve), or the ``.ssh`` path or the key file already exists as
        # the wrong type (an ``authorized_keys`` that is a directory, say).
        # The prepare phase aborted before anything was sent; the message
        # names the host and the user or path.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except PrivilegeError as exc:
        # The host was reached but rejected the elevation. One line naming the
        # host; the detail stays on ``__cause__``. (Not requested here -- the
        # login user's own keys are unprivileged -- but kept for the
        # another-user ``sudo=True`` variant.)
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except CommandError as exc:
        # A setup or install command exited non-zero. The typed message already
        # names the host, the credential-free command and its stderr, so print
        # just that.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
