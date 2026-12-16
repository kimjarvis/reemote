# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: generate a user's SSH key pair, idempotently.

This is a *usage* example, not part of the library. It shows reemote's
``server.SshKeyPair`` fact and ``server.ssh_keypair`` operation, the
``user`` module's ``generate_ssh_key`` parity: the deploy gives a user an
``~/.ssh`` directory (mode ``700``, owned by them) and one key pair inside
it, and does nothing at all on the next run because the public half already
has a fingerprint.

The operation reads three facts. The ``Home`` fact resolves the directory
when no ``path`` is passed -- an unknown user raises ``OperationError``
rather than planning a literal ``None/.ssh`` mkdir -- a private
``_KeysPathStat`` probe compares the ``.ssh`` directory against the shared
``files.Directory`` state, and the ``SshKeyPair`` fact runs ``ssh-keygen -lf``
for the public half. That last read is two-tier: a key inside another user's
``700`` directory is unreadable as the login user, so the fact retries it
elevated and only then reports a fingerprint. Three details are worth seeing
in the plan:

* a user with no ``.ssh`` yet gets the whole setup -- ``mkdir -p`` +
  ``chmod 700`` + ``chown`` -- before the key pair, while a run where the
  pair already exists yields nothing at all;
* the generation is one ``ssh-keygen`` command, wrapped in ``sh -c`` so one
  ``sudo`` elevates the whole chain, and run as the target user through
  ``su -s /bin/sh <user>``: the pair is born owned by them at mode ``600``
  for the private half and ``644`` for the public one, so the key files need
  no follow-up state verbs of their own;
* a passphrase is refused rather than spooled: ``passphrase=...`` raises
  ``ValueError`` while the request materializes -- before a fact is read or a
  command sent -- because no secret may ride a plan, a command log or a
  ``/tmp`` file on the target (the ``gpg.gen_key`` ``%no-protection``
  precedent). Every pair this example generates is unprotected, commented
  with who and where it belongs to.

Elevation is not optional here, even for the login user's own home: the
keygen is run through ``su`` so the files land owned correctly, and only root
may ``su`` without a password, so every request is elevated -- with ``sudo`` on
the systemd hosts and with ``doas`` on the Alpine one, whose
``doas -n sh -c 'su -s /bin/sh ...'`` line the log shows. The key
type changes the default file name (``id_<type>``) and only ``rsa``/``rsa1``
carry the ``size`` as ``-b`` -- ``ed25519`` has no length at all, which is why
the plan below has no ``-b`` in it. Every ``op()`` argument must stay hashable
for ``compose(dedupe=True)``, which is why the values here are strings and
numbers rather than any container.

Unlike the pytest suite -- which injects the test framework's
``SimulatedHost`` via ``run``'s ``host_factory`` and never touches the
network -- this example uses the *default* factory (``Host.from_inventory``):
each plain ``Host`` lazily opens an asyncssh connection, reads the home
directory, the ``.ssh`` stat and the existing fingerprint for real, and runs
the setup and generation commands where they differ.

Every failure mode of the run -- an unreachable host, a rejected elevation, an
``OperationError`` for a user the host does not know (no home directory to
resolve) or a path that already exists as the wrong type (an ``.ssh`` that is a
regular file), or a command that exits non-zero -- reaches ``main`` as a typed
error whose message already names the host, so ``main`` catches them and prints
one line each instead of a traceback.

The run is self-restoring: a snapshot helper reads each host's home directory,
whether ``~/.ssh`` exists and whether each pair's public half has a fingerprint
before the run; a cleanup deploy in a ``finally`` then removes only the key
pairs this run generated (and the ``.ssh`` directory if this run created it),
leaving any pre-existing keys and directory untouched. ``--check`` (``-c``)
stops after the read-only dry plan and skips the cleanup because nothing is
applied. Re-running the script without cleanup is a no-op, because the
``SshKeyPair`` fact already reports a fingerprint for each public half -- only
``force=True`` would regenerate a pair, and this example never asks for that.

**Prerequisite.** The example assumes the base image's ``ssh-keygen`` is
present; no package from ``provision_server.py`` is required, and the example
does not provision anything itself.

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

    uv run python examples/modules/server/server_ssh_keypair.py --inventory inventory.json
"""

import asyncio
import getpass
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path, PurePosixPath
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


def login_user(host: Host) -> str:
    """The user a host is logged in as, from its static ``connection`` data.

    The managed account is the login user themselves: the ``username`` key of
    the inventory entry, or its ``user`` alias. With neither in the connection
    asyncssh falls back to the local user, so this does too. A hard-coded name
    would not exist on hosts that log in as somebody else, and the operation
    rejects an unknown user. Static data only -- the same answer in both deploy
    phases.
    """
    return host.connection.get("username") or host.connection.get("user") or getpass.getuser()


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
    """Give the login user two SSH key pairs in their own ``~/.ssh``.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases; whether the directory and each pair already exist is
    decided inside the operation against the freshly gathered facts, per
    phase.
    """
    doas = is_alpine(host)
    user = login_user(host)
    # First request: an unprotected ed25519 pair at the default
    # ``~/.ssh/id_ed25519``, commented with who and where it belongs to. sudo
    # is required even for the login user's own home, because the keygen runs
    # as that user through su.
    yield op(
        server.ssh_keypair,
        name="Generate the ed25519 login key",
        user=user,
        type="ed25519",
        comment=f"{user}@{host.name}",
        sudo=not doas,
        doas=doas,
    )
    # Second, identical request demonstrates the per-phase fact cache: in the
    # *plan* both requests read the same pre-deployment state, so both show a
    # change; in the *apply* each step re-reads the facts, so this step sees
    # the pair the first step generated and yields nothing -- a no-op.
    yield op(
        server.ssh_keypair,
        name="Re-generate the same key (idempotence check)",
        user=user,
        type="ed25519",
        comment=f"{user}@{host.name}",
        sudo=not doas,
        doas=doas,
    )
    # Third request: the RSA variant at the default ``~/.ssh/id_rsa`` with the
    # conventional 4096 bits, commented with where it lives. Where an
    # ``id_rsa`` already exists this is a no-op -- the public half's
    # fingerprint is the state the operation compares against. No passphrase is
    # passed: a non-empty one raises ``ValueError`` at materialization, because
    # passphrase-protected generation is out of scope.
    yield op(
        server.ssh_keypair,
        name="Generate an RSA key pair",
        user=user,
        type="rsa",
        size=4096,
        comment=f"{user}@{host.name}-rsa",
        sudo=not doas,
        doas=doas,
    )


async def _read_keypairs(
    inventory: list[dict[str, Any]],
) -> dict[str, tuple[str | None, bool, tuple[str, ...]]]:
    """Snapshot each host's home, ``.ssh`` presence and absent key pairs.

    Returns ``{host.name: (home, ssh_existed, absent_public_paths)}``. The
    ``absent_public_paths`` tuple names the expected public halves whose
    ``SshKeyPair`` fingerprint was ``None`` before the run, so the cleanup
    deploy can remove exactly the pairs this run generated.
    """
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        async def inspect(host: Host) -> tuple[str | None, bool, tuple[str, ...]]:
            user = login_user(host)
            home = await server.Home.process(host, user)
            if home is None:
                return None, False, ()
            ssh_dir = f"{home}/.ssh"
            dir_info = await files.Directory.process(host, ssh_dir)
            dir_existed = bool(dir_info)
            absent: list[str] = []
            for public_path in (
                f"{ssh_dir}/id_ed25519.pub",
                f"{ssh_dir}/id_rsa.pub",
            ):
                fingerprint = await server.SshKeyPair.process(
                    host, user, path=public_path
                )
                if fingerprint is None:
                    absent.append(public_path)
            return home, dir_existed, tuple(absent)

        results = await asyncio.gather(*(inspect(host) for host in hosts))
        return {host.name: result for host, result in zip(hosts, results)}
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


def build_cleanup(
    snapshot: dict[str, tuple[str | None, bool, tuple[str, ...]]],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Deploy factory: remove the key pairs this run generated."""

    def cleanup_keys(host: Host) -> Generator[OperationRequest]:
        doas = is_alpine(host)
        _home, dir_existed, absent_paths = snapshot.get(
            host.name, (None, False, ())
        )
        for public_path in absent_paths:
            private_path = public_path.removesuffix(".pub")
            yield op(
                files.file,
                name=f"Remove {private_path}",
                path=private_path,
                present=False,
                sudo=not doas,
                doas=doas,
            )
            yield op(
                files.file,
                name=f"Remove {public_path}",
                path=public_path,
                present=False,
                sudo=not doas,
                doas=doas,
            )
        if absent_paths and not dir_existed:
            ssh_dir = PurePosixPath(absent_paths[0]).parent.as_posix()
            yield op(
                files.directory,
                name="Remove the example .ssh directory",
                path=ssh_dir,
                present=False,
                sudo=not doas,
                doas=doas,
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

        # The snapshot on its own, before anything is deployed: each host's
        # home directory, whether ``.ssh`` exists and which expected key pairs
        # have no fingerprint yet. Every pair absent here is generated by the
        # deploy and removed again by the cleanup below.
        snapshot = await _read_keypairs(inventory)
        print("\n== Key pairs absent before the run (server.SshKeyPair) ==")
        for entry in inventory:
            name = entry["host"]
            _home, _dir_existed, absent_paths = snapshot.get(
                name, (None, False, ())
            )
            missing = ", ".join(absent_paths) or "none (all present)"
            print(f"{name}: {missing}")

        # --dry: prepare phase only. The home directory, the ``.ssh`` stat and
        # the fingerprints are still gathered over SSH (read-only) so the plan
        # reflects each host's real pre-deployment state; nothing is created
        # and no key is generated.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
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
            # Remove only the key pairs this run generated, and the ``.ssh``
            # directory if this run created it -- any pre-existing key stays.
            # A cleanup failure must not replace the deploy's own error: print
            # it and exit non-zero only when the deploy itself succeeded.
            print("\n== Cleaning up the example key pairs ==")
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
        # resolve), or the ``.ssh`` path already exists as the wrong type (an
        # ``.ssh`` that is a regular file, say). The prepare phase aborted
        # before anything was sent; the message names the host and the user or
        # path.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except PrivilegeError as exc:
        # The host was reached but rejected the elevation -- which this deploy
        # always asks for, since the keygen runs as the target user. One line
        # naming the host; the detail stays on ``__cause__``.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except CommandError as exc:
        # A setup or generation command exited non-zero -- no ``ssh-keygen`` on
        # the host, or an unwritable home. The typed message already names the
        # host, the credential-free command and its stderr, so print just that.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
