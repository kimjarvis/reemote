# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: download a URL directly on the target host with files.download.

This is a *usage* example, not part of the library. ``files.download`` is the
host-side download: the *target* runs ``curl`` (or ``wget``) itself, so the
artifact crosses the network once, straight onto the host, and never touches the
control machine. That is the shape to reach for when the fleet has internet
egress and your laptop -- or a locked-down control host -- does not.

It is the mirror image of ``files.download_url``, which fetches control-side and
pushes the bytes over scp. Neither subsumes the other:

* ``files.download_url`` -- the control machine fetches; the target needs no
  egress and no ``curl``/``wget``. The body is fetched once per phase and rides
  an unprivileged scp spool plus an elevated ``sh -c`` install.
* ``files.download`` -- the target fetches; the control machine can be offline.
  Every command is shell text, so one ``sudo``/``doas`` request covers the
  download, the digest check, the move and the metadata steps.

How it works:

* **Which tool.** ``Which`` picks ``curl`` when the host has it, then ``wget``,
  and otherwise renders pyinfra's ``( curl ... ) || ( wget ... )`` fallback -- so
  a host with one tool gets one clean command line and a host with neither fails
  at apply with both spellings visible in the log.
* **Spool, verify, move.** The body lands in a dest-derived ``/tmp`` spool file
  (``temp_dir`` overrides the directory), each pinned digest is verified *on the
  spool* with ``sha256sum``/``shasum``/``sha256`` spelling fallbacks, and only
  then is the spool renamed onto ``dest``. A failed fetch or a bad digest
  removes the spool and aborts the run, so a truncated or tampered artifact
  never replaces the destination (pyinfra verifies the installed file instead,
  after the move).
* **Idempotence** is pyinfra's ladder, read from facts rather than by re-running
  the tool: an absent ``dest`` downloads, ``force`` always does, ``cache_time``
  compares the host's own clock (``Date``) against the file's mtime, and each
  ``sha1sum``/``sha256sum``/``sha384sum``/``md5sum`` pin compares the digest the
  destination already holds. A converged file yields no commands -- but a
  changed ``user``/``group``/``mode`` is still reconciled without a re-download.

Reproducibility: pin ``sha256sum`` in production from the vendor's published
value -- the destination's digest then decides idempotence instead of a
re-fetch, and a tampered or truncated body fails before it is moved into place.
This example deliberately pins no digest: a hardcoded value for a live vendor
URL rots, and a stale one would fail the run rather than demonstrate it.

The script downloads both artifacts, then runs the very same deploy a second
time: the first run creates the demo directory and writes both files, the
second reports no change on every host. A cleanup pass then removes both files
and the demo directory so the shared host is left as found.

No ``when`` guard is carried here, and the elevation is family-aware: a stock
Alpine image ships no ``sudo`` at all -- only a passwordless ``doas`` -- so a
hard-coded ``sudo=True`` would render on the wire and fail there. Each elevated
request instead spreads ``privilege_kwargs(host.family)`` from the table below,
the spelling ``files_download_url.py`` establishes.

The script assumes the supporting software is already provisioned: run the
standalone ``provision_files.py --inventory inventory.json --present True``
first, which installs ``curl`` on the Ubuntu and Alpine hosts (RedHat ships
it with ``rpm``). It uses
``files.directory``, ``files.download`` and ``files.file`` and does not
provision anything itself.
The inventory path is given by ``--inventory`` (e.g. ``inventory.json``); edit
that file to target your machines. The hosts also need outbound HTTPS.
``--check`` stops after the dry plan; a real run applies both passes and then
removes the downloaded artifacts in a cleanup pass.

Run it with::

    uv run python examples/modules/files/files_download.py --inventory inventory.json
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

# The two Docker CE artifacts, fetched by the *hosts*. The destinations are a
# neutral demo directory -- not the RedHat-only /etc/yum.repos.d and
# /etc/pki/rpm-gpg -- so the same deploy runs on every family.
DEMO_DIR = "/etc/reemote-download-demo"
REPO_URL = "https://download.docker.com/linux/centos/docker-ce.repo"
REPO_DEST = f"{DEMO_DIR}/docker-ce.repo"
KEY_URL = "https://download.docker.com/linux/centos/gpg"
KEY_DEST = f"{DEMO_DIR}/RPM-GPG-KEY-DOCKER"


# The escalation tool per OS family: writing under /etc needs root, but a stock
# Alpine image ships no sudo at all, only a passwordless doas.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Download the Docker CE repo stanza and GPG key on each target host.

    The become spread elevates the whole request -- the fetch, the digest check,
    the ``mv`` into the root-owned directory and the metadata steps are all
    shell text, so one flag covers them (unlike ``files.download_url``, whose
    scp spool transfer never elevates). ``cache_time`` re-fetches a copy older
    than a day, which is how a second run stays a no-op without pinning a
    digest for a live vendor file. ``files.download`` requires the
    destination's parent directory to exist, so the deploy first ensures the
    demo directory with ``files.directory``.
    """
    become = privilege_kwargs(host.family)
    yield op(
        files.directory,
        name="Ensure demo download dir",
        path=DEMO_DIR,
        mode="0755",
        **become,
    )
    yield op(
        files.download,
        name="Download Docker CE repo",
        src=REPO_URL,
        dest=REPO_DEST,
        mode="0644",
        cache_time=86400,
        **become,
    )
    yield op(
        files.download,
        name="Download Docker CE GPG key",
        src=KEY_URL,
        dest=KEY_DEST,
        mode="0644",
        cache_time=86400,
        **become,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the downloaded artifacts and the demo directory."""
    become = privilege_kwargs(host.family)
    yield op(
        files.file,
        name="Remove Docker CE repo (cleanup)",
        path=REPO_DEST,
        present=False,
        **become,
    )
    yield op(
        files.file,
        name="Remove Docker CE GPG key (cleanup)",
        path=KEY_DEST,
        present=False,
        **become,
    )
    yield op(
        files.directory,
        name="Remove demo download dir (cleanup)",
        path=DEMO_DIR,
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

        # Dry run: the plan materializes against pre-deployment state. Nothing
        # is fetched either -- the host's own curl would only run at apply.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan: download Docker CE repo + key (--dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # First real run: each host fetches, verifies and installs its copy.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Log: download Docker CE repo + key (first run) ==")
            assert report is not None
            print(format_log(report))

            # Second run of the SAME deploy: both files are younger than their
            # cache_time, so every request reports no change.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Log: download Docker CE repo + key (second run, no-op) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            print("\n== Cleaning up downloaded artifacts ==")
            try:
                await run(inventory, cleanup)
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing/unreadable/not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema; the
        # message names the offending entry by its list index.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # A host-level failure -- including the download's own non-zero exit on
        # an unreachable URL or a 404 -- is a typed error naming the host and
        # the failing command. Print that, no traceback.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
