# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: manage htpasswd entries via files.htpasswd.

This is a *usage* example, not part of the library. ``files.htpasswd`` is the
counterpart of Ansible's ``community.general.htpasswd`` module: it adds, updates
or removes **one** ``name:hash`` line of an Apache/Nginx htpasswd file, leaving
every other line of that file alone.

Like ``files.transform``, the write goes the spool-and-install way, which is
what lets one request converge the usual protected file:

1. Read: the operation reads the file's current text with the ``FileContents``
   fact (``None`` when absent). A ``0640`` file the login user cannot read is
   re-read elevated, so a restrictive mode still converges.
2. Edit: ``htpasswd_entry`` produces the desired text control-side. A managed
   line whose stored hash already *verifies* the wanted password is reproduced
   byte-for-byte; only a new or stale line is re-hashed with a fresh salt.
3. Install: the write is delegated to ``files.install`` -- an unprivileged scp
   spools the text to a dest-derived ``/tmp`` path, then one elevated
   ``sh -c`` installs it with ``mkdir -p``/``chown``/``chmod``/``rm -rf``.

Two properties are worth knowing before using it:

* **The hashing happens on the control machine**, in pure Python: ``$apr1$``
  (Apache's MD5-crypt), ``$1$``, ``{SHA}``, ``$2y$`` bcrypt and traditional DES.
  The target needs no ``htpasswd(1)``, no passlib and no ``crypt()`` (removed in
  Python 3.13), and because the hash -- not the password -- is what lands in the
  file, and the file rides a spool descriptor, **no password or hash ever
  appears in a plan or log line**.
* **Idempotence is per entry, and content-only.** The file converges because the
  stored hash is verified, not compared, so the random salt never churns. A
  ``hash_scheme`` change alone does *not* rewrite an entry (a stored ``$apr1$``
  line still verifies), and an owner/group/mode-only drift does not re-install --
  ``files.file`` converges metadata, as the ``htpasswd`` role's companion step
  shows.

The parameter is ``username``, not Ansible's ``name``: ``op()`` already reads
``name`` as the request label, so no operation can take it (the ``crontab``
module's ``cron_name`` set the precedent).

The script also exercises the control-side helpers directly before it touches a
host: ``files.htpasswd_scheme`` canonicalises the aliases, ``files.htpasswd_hash``
draws a salted hash, ``files.htpasswd_verify`` checks a password against a stored
hash, and ``files.htpasswd_entry`` is a fixpoint that leaves a verified line
byte-identical (the printed summary reports only booleans and scheme names,
never a password or hash). It then runs the same deploy twice: the first
creates the file and the two entries, the second reads the result back and
reports no change on any host. A cleanup pass then removes the ``.htpasswd``
file and its demo directory so the host is left as found. Unlike the pytest
suite -- which injects the test framework's ``SimulatedHost`` via ``run``'s
``host_factory`` and never touches the network -- this example uses the
*default* factory (``Host.from_inventory``), so each plain ``Host`` lazily
opens an asyncssh connection and really reads and writes the file.

No ``when`` guard is carried here, and the elevation is family-aware: a stock
Alpine image ships no ``sudo`` at all -- only a passwordless ``doas`` -- so a
hard-coded ``sudo=True`` would render on the wire and fail there. Each elevated
request instead spreads ``privilege_kwargs(host.family)`` from the table below,
the spelling ``files_ini_option.py`` establishes. The requests' own commands
are family-neutral shell text, so the same deploy runs on every host in the
inventory, and plan and log show a real command (or "no change") in each host's
lockstep slot instead of a ``[skipped: when guard ...]`` line.

The script assumes the supporting software is already provisioned: run the
standalone ``provision_files.py --inventory inventory.json --present True``
first. It uses only ``files.htpasswd``, ``files.file`` and ``files.directory``
and does not provision anything itself. The inventory path is given by
``--inventory`` (e.g. ``inventory.json``); edit that file to target your
machines. ``--check`` stops after the dry plan; a real run applies both
requests and then removes the demo file and directory in a cleanup pass.

Run it with::

    uv run python examples/modules/files/files_htpasswd.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    files,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_files`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_files import inventory_parser

# The directory and file to manage: a demo htpasswd file under /etc, in a
# directory the install creates for it. Point this at a real one (eg
# /etc/apache2/.htpasswd) on your own hosts.
HTPASSWD_DIR = "/etc/reemote-htpasswd-demo"
HTPASSWD_PATH = f"{HTPASSWD_DIR}/.htpasswd"

# The two users to publish, in the two schemes worth demonstrating. No real
# secrets: this is a demo file, and the passwords never leave the control
# machine anyway -- only their hashes are written.
USERS = (
    ("alice", "alice-password-1", "apr_md5_crypt"),
    ("bob", "bob-password-2", "bcrypt"),
)

# A user that is *not* wanted: managing its absence is the other half of the
# operation, and needs no password.
RETIRED_USER = "carol"


# The escalation tool per OS family: the elevated half needs root, but a
# stock Alpine image ships no sudo at all, only a passwordless doas, so the
# sudo-only spelling that works on Ubuntu and RedHat cannot elevate there.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


# Demo credentials for the control-side helper round trip. They are never
# printed -- only the booleans and canonical scheme names are.
HELPER_DEMO_USER = "demo"
HELPER_DEMO_PASSWORD = "demo-password"


def control_side_helper_summary() -> dict[str, object]:
    """Exercise the four htpasswd helpers without touching a host.

    ``htpasswd_scheme`` canonicalises aliases, ``htpasswd_hash`` draws a fresh
    salted hash, ``htpasswd_verify`` checks the password against it, and
    ``htpasswd_entry`` is a fixpoint that keeps a verified line byte-identical.
    Only booleans and canonical scheme names are returned, so no password or
    hash value ever reaches the printed summary.
    """
    canonical = files.htpasswd_scheme("apr_md5_crypt")
    hashed = files.htpasswd_hash(HELPER_DEMO_PASSWORD, canonical)
    entry = files.htpasswd_entry(
        None, HELPER_DEMO_USER, HELPER_DEMO_PASSWORD, canonical
    )
    return {
        "canonical_schemes": {
            alias: files.htpasswd_scheme(alias) for alias in ("sha1", "bcrypt")
        },
        "hash_verifies": files.htpasswd_verify(HELPER_DEMO_PASSWORD, hashed),
        "entry_fixpoint": (
            files.htpasswd_entry(
                entry, HELPER_DEMO_USER, HELPER_DEMO_PASSWORD, canonical
            )
            == entry
        ),
    }


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure both users, then ensure the retired one is gone.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases (a branch on a mutable fact would raise DeterminismError). The three
    requests share one file: the driver applies each before pulling the next, so
    by the time ``bob`` is edited the read-back already holds ``alice``'s line,
    and the removal sees both. Each request is flagged with the family's
    escalation tool for the install half -- the scp spool transfer always
    rides as the login user.
    """
    become = privilege_kwargs(host.family)
    for name, password, scheme in USERS:
        yield op(
            files.htpasswd,
            name=f"Allow {name}",
            path=HTPASSWD_PATH,
            username=name,
            password=password,
            hash_scheme=scheme,
            # The default 0640 keeps the stored hashes off every local account;
            # pass owner/group to hand the file to a service user instead.
            mode="0640",
            **become,
        )
    yield op(
        files.htpasswd,
        name=f"Drop {RETIRED_USER}",
        path=HTPASSWD_PATH,
        username=RETIRED_USER,
        present=False,
        **become,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the demo htpasswd file and its directory."""
    become = privilege_kwargs(host.family)
    yield op(
        files.file,
        name="Remove demo htpasswd file (cleanup)",
        path=HTPASSWD_PATH,
        present=False,
        **become,
    )
    yield op(
        files.directory,
        name="Remove demo htpasswd directory (cleanup)",
        path=HTPASSWD_DIR,
        present=False,
        **become,
    )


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

        # Exercise the control-side helpers first: this needs no host and proves
        # the hash/verify/entry contract the operation relies on.
        print("\n== Control-side htpasswd helpers ==")
        print(json.dumps(control_side_helper_summary(), indent=2))

        # --dry: prepare phase only. The file is still read over SSH
        # (read-only) so the plan reflects each host's pre-deployment state;
        # nothing is spooled or installed.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # First real run: spool + install the entries on every host.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Log: manage htpasswd entries (first run) ==")
            assert report is not None
            print(format_log(report))

            # Second run of the SAME deploy: FileContents now reads back the hashes
            # the first run drew. They verify, so no line is rewritten despite the
            # fresh salts and every request reports no change.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Log: manage htpasswd entries (second run, no-op) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            print("\n== Cleaning up the demo htpasswd file ==")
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
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
