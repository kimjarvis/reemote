# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: download a URL to a root-owned path with files.download_url.

This is a *usage* example, not part of the library. ``files.download_url`` is the
general download-to-path operation every package-repository role keeps needing:
it takes an ``http(s)`` URL and lands its body at a path the login user cannot
write directly (anything under ``/etc``), in ONE elevated request. It
retires the hand-rolled ``urllib.request`` + ``io.BytesIO`` workaround that
``dnf.key``/``apt.key``/``gpg.key`` force -- each of those *rejects* a URL
``src`` and pushes the fetch onto the caller -- and it is the general URL fetch
the package modules point a text ``.repo``/key-file download at
(``dnf.repo``/``dnf.rpm``/``apt.deb`` reject a URL ``src`` because they build or
install a host-side binary file, not because reemote cannot download).

The Docker CE role is the canonical case, and it hits the gap *twice*: it pulls
both the ``.repo`` stanza and the ASCII-armored GPG key from
``download.docker.com``. Ansible spells that as two ``get_url`` tasks (plus an
``rpm_key`` import); here both artifacts are text, so two ``files.download_url``
requests land them root-owned and converged:

1. ``docker-ce.repo`` -> a demo directory under ``/etc``
2. the GPG key -> the same directory (on a real RedHat host these land as
   ``/etc/yum.repos.d/docker-ce.repo`` and the ``gpgkey=``-referenced
   ``/etc/pki/rpm-gpg/RPM-GPG-KEY-DOCKER``; the demo stays neutral so every
   family can run the same deploy)

How it works -- and why it is one request, not two runs:

* **Control-side fetch.** The *control* machine opens the connection
  (``urllib`` in a worker thread), not the target host, so the download works
  when only the control side has internet egress and the host never needs
  ``curl``/``wget``. The cost is that the operation body runs once per phase
  (prepare, then apply), so the URL is fetched twice per host -- harmless for
  these small text artifacts.
* **Delegated write.** A UTF-8 body is decoded to text and handed to
  ``files.install``; a binary body rides install's bytes path as raw bytes
  (issue #23). Either way a download inherits install's content-only
  idempotence (a converged file yields zero commands), its dest-derived ``/tmp``
  spool, its owner/mode handling, its optional ``validate`` hook and its
  two-privilege-level signature: an *unprivileged* scp transfer of the spool
  plus an *elevated* ``sh -c`` install (``mkdir -p``/``cp``/optional
  ``chown``/``chmod``/``rm -rf``). The escalation kwargs elevate only the
  install half.
* **Text or binary.** A text body installs through ``FileContents``
  idempotence; a binary body (a ``.phar`` launcher, a ``.rpm``) installs
  through the binary-safe ``RemoteFileSha1`` idempotence -- never the
  text-decode ``ValueError`` -- so Ansible's ``get_url`` maps to one
  ``files.download_url`` request for both kinds. The canonical binary case is
  the geerlingguy.drush launcher: ``files.download_url(url=<drush.phar URL>,
  dest="/usr/local/bin/drush", mode="0755", sudo=True)``. Give a binary
  install a login-readable mode: the sha1 read-back runs unprivileged.

Reproducibility: pass ``checksum="sha256:<hexdigest>"`` (Ansible's ``get_url``
spelling) to verify the fetched bytes before anything is written. Pinning it is
also what makes the two-phase fetch deterministic -- both phases verify the same
digest, so the plan and the apply install byte-identical content. This example
omits it so it stays runnable against the live Docker URLs without a hardcoded
digest that would rot; add it in production from the vendor's published value.

The script downloads both artifacts, then runs the very same deploy a second
time: the first run writes, the second reports no change on every host (the
fetched content now equals what ``FileContents`` reads back). A cleanup pass
then removes both files and the demo directory so the shared host is left as
found.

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
first. It uses ``files.download_url``, ``files.file`` and ``files.directory``
and does not provision anything itself. The inventory path is given by
``--inventory`` (e.g. ``inventory.json``); edit that file to target your
machines. ``--check`` stops after the dry plan; a real run applies both passes
and then removes the downloaded artifacts in a cleanup pass.

Run it with::

    uv run python examples/modules/files/files_download_url.py --inventory inventory.json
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

# The two Docker CE artifacts the role pulls from download.docker.com. Both are
# text -- the .repo stanza and the ASCII-armored GPG key -- so both install
# through files.download_url. The URLs are plain hashable strs, equal across
# phases. The destinations are a neutral demo directory -- not the
# RedHat-only /etc/yum.repos.d and /etc/pki/rpm-gpg -- so the same deploy
# runs on every family; point them at the real paths on your own hosts.
DEMO_DIR = "/etc/reemote-download-demo"
REPO_URL = "https://download.docker.com/linux/centos/docker-ce.repo"
REPO_DEST = f"{DEMO_DIR}/docker-ce.repo"
KEY_URL = "https://download.docker.com/linux/centos/gpg"
KEY_DEST = f"{DEMO_DIR}/RPM-GPG-KEY-DOCKER"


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


def deploy(host: Host) -> Generator[OperationRequest]:
    """Download the Docker CE repo stanza and GPG key to their root-owned paths.

    The become spread elevates only the install half -- the scp spool transfer
    always rides as the login user, and the fetch happens control-side before
    either. The mode defaults to "0644", the standard for both a yum repo file
    and a world-readable GPG key. Add ``checksum="sha256:<hex>"`` to pin each
    artifact in production. Importing the key into the rpm keyring is a
    separate ``dnf.key`` request, which takes the key *content* as a
    control-side IO stream (``src=io.BytesIO(...)``) -- not this downloaded
    path, since ``dnf.key`` rejects a filename/URL ``src``.
    """
    become = privilege_kwargs(host.family)
    yield op(
        files.download_url,
        name="Download Docker CE repo",
        url=REPO_URL,
        dest=REPO_DEST,
        **become,
    )
    yield op(
        files.download_url,
        name="Download Docker CE GPG key",
        url=KEY_URL,
        dest=KEY_DEST,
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

        # Dry run: the plan materializes against pre-deployment state. The
        # fetch still happens (prepare runs the body) but nothing is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan: download Docker CE repo + key (--dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # First real run: fetch control-side, spool + install on every host
            # whose destination content differs.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Log: download Docker CE repo + key (first run) ==")
            assert report is not None
            print(format_log(report))

            # Second run of the SAME deploy: FileContents now reads back what the
            # first run installed, so every request reports no change.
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
        # The inventory file is missing/unreadable/not valid JSON, or the
        # control-side fetch failed (an unreachable URL or a non-2xx response
        # raises a URLError/HTTPError, both OSError subclasses). Python's own
        # message already names the file or URL and the reason, so print just
        # that -- no traceback worth showing.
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
