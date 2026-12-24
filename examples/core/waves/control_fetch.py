# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: a ``control`` barrier whose input comes from a per-host fact.

The §4.4 / §16.4 split of control-side IO: work identical for every host
belongs in an ``async def`` role factory, awaited once before the first pull;
work whose *input* is per-host state — a URL interpolated with the
distribution a host reported — cannot run before the deploy does, so it is a
``control`` barrier: the driver awaits the given coroutine function on the
controller and resumes the body with its return value. ``repo_epel`` fetches
its GPG key exactly this way (§18.1).

Two traps this makes visible. First, the *mis*split: hoisting this fetch into
a factory would pin one URL for every host — the RedHat, Debian-family and
Alpine hosts would share a key that fits none of them. Second, a ``control``
barrier returns **str, not a stream** (§16.10): the body wraps the text in
its own ``io.BytesIO`` — built inside, once, because the wave loop has a
single pass and a module-level stream would be handed out consumed to every
host after the first.

In a full dry preview (``run_waves(..., dry=True, preview_barriers=True)``) the
``control`` barrier never awaits ``fetch_key``: it resumes the body with its
``preview=""`` stand-in, so the empty text still builds the ``io.BytesIO`` and
the later ``files.put``/``files.install`` steps are planned and marked
``(estimated)``. ``preview`` is a reserved keyword of ``control`` and is never
forwarded to ``fetch_key``; a control left at the default ``preview=None``
would resume with ``None`` and truncate only that host on ``None.encode()``.

The stream runs over SSH against the inventory hosts. The ``fact`` barrier
reads the real ``LinuxDistribution`` from each host, whose ``family`` is the
*fact's* answer — ``"Debian"`` on the Ubuntu inventory entries, not
``"Ubuntu"`` — so the branch is a three-way split on the reported family,
each with its own key destination: the rpm-gpg tree on RedHat, the keyrings
directory on Debian-family hosts, the apk keys directory on Alpine. The
fetch itself is a local stub with ``files.fetch_url``'s shape (it returns
the armored text, embedding the URL it was asked for) so the sweep never
touches the network; swapping in the real function changes nothing about the
stream. The spool lands in the connecting user's ``/tmp`` (no elevation) and
the destination install takes the family's escalation tool.

The example undoes itself: a cleanup deploy in a ``finally`` removes the
spool directory and the installed key again, per family.

Run it with::

    uv run python examples/core/waves/control_fetch.py --inventory inventory.json
"""

import asyncio
import io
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
    op,
    run,
    run_waves,
    validate_inventory,
)
from reemote.modules.server import LinuxDistribution
from reemote.stages import StageItem, control, fact

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_waves`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_waves import inventory_parser

# The escalation tool per OS family (inventory family): a stock Alpine image
# ships no ``sudo`` at all -- only a passwordless ``doas``.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# The key destination per *fact* family -- what LinuxDistribution reports,
# not what the inventory declares: Ubuntu hosts report ``"Debian"``.
KEY_DESTS = {
    "RedHat": "/etc/pki/rpm-gpg/RPM-GPG-KEY-waves-demo",
    "Debian": "/usr/share/keyrings/waves-demo-archive-keyring.gpg",
    "Alpine": "/etc/apk/keys/waves-demo@example.com.key",
}

# Inventory family -> the family the fact reports, so the cleanup (which
# only has the inventory entry) removes the destination the deploy chose.
FACT_FAMILY = {"Ubuntu": "Debian", "RedHat": "RedHat", "Alpine": "Alpine"}

SPOOL_DIR = "/tmp/waves-demo-keys"


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameter for this family's tool."""
    return {BECOME_METHODS.get(family, "sudo"): True}


async def fetch_key(url: str) -> str:
    """Control-side fetch, shaped exactly like ``files.fetch_url``.

    Returns the fetched *text*, never a stream -- the same contract §16.10
    pins, so the body's wrapping is identical whether the bytes came from a
    stub or the network. The URL differs per host, so the returned text does
    too.
    """
    return (
        "-----BEGIN PGP PUBLIC KEY BLOCK-----\n"
        f"# fetched from {url}\n"
        "-----END PGP PUBLIC KEY BLOCK-----\n"
    )


def deploy(host: Host) -> Generator[StageItem]:
    """Read the distribution, fetch *its* key control-side, install it here.

    The stream: one request stage, a ``fact`` barrier feeding a ``control``
    barrier feeding a request stage — three different execution loci (host
    command, host read, controller await) in one generator body.
    """
    yield op(
        files.directory,
        name="Ensure the key spool directory",
        path=SPOOL_DIR,
    )

    # Wave-closing read: what is this machine, really? The declared family is
    # a hint; the fact is the answer the URL is built from.
    distro = yield fact(LinuxDistribution, name="Which distribution")
    family = distro["family"]
    if family not in KEY_DESTS:
        raise ValueError(
            f"{host.name}: unexpected fact family {family!r}; expected one of "
            f"{', '.join(sorted(KEY_DESTS))}"
        )
    dest = KEY_DESTS[family]
    url = f"https://example.invalid/keys/{family.lower()}.asc"

    # The control barrier: an await *on the controller* whose input is this
    # host's fact result -- the shape that cannot move into an async factory
    # without pinning one URL for every host. It returns str, not a stream.
    # The preview stand-in is empty text: a dry preview never awaits
    # ``fetch_key``, so the body resumes with ``""`` and the files.put and
    # files.install lines below still plan instead of truncating on
    # ``None.encode()``.
    key_text = yield control(
        fetch_key, url, name="Fetch archive key", preview=""
    )

    # Built here, in the single pass, per host: a module-level stream would be
    # rewound-to-empty for every host after the first (the §6.2 inversion).
    stream = io.BytesIO(key_text.encode("utf-8"))
    yield op(
        files.put,
        name="Stage key file",
        src=stream,
        dest=f"{SPOOL_DIR}/{host.name}.asc",
    )
    yield op(
        files.install,
        name="Install key file",
        dest=dest,
        content=key_text,
        mode="0644",
        **privilege_kwargs(host.family),
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Undo the example: remove the spool directory and the installed key."""
    yield op(
        files.directory,
        name="Remove the key spool directory",
        path=SPOOL_DIR,
        present=False,
    )
    yield op(
        files.file,
        name="Remove the installed key",
        path=KEY_DESTS[FACT_FAMILY[host.family]],
        present=False,
        **privilege_kwargs(host.family),
    )


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    print(f"== Inventory loaded from {inventory_path} ==")
    print(", ".join(entry["host"] for entry in inventory))
    if not inventory:
        print("\nEmpty inventory; nothing to do.")
        return

    ok = False
    try:
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree: fact feeds a per-host control fetch feeds a request ==")
        print(report.tree())

        # Every host staged and installed its key -- proof the per-host
        # branch resolved everywhere, on three different fact families.
        staged = [
            entry
            for entry in report.merged().log
            if entry.name == "Stage key file" and entry.changed
        ]
        assert {entry.host for entry in staged} == {
            entry["host"] for entry in inventory
        }, staged
        print(
            "\nper-family destinations: "
            + "; ".join(f"{family} -> {dest}" for family, dest in sorted(KEY_DESTS.items()))
        )
        ok = True
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed
        # error naming the host and the failing command. Print it -- no
        # traceback -- and exit non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Undo whatever landed, on every host, whatever happened above. A
        # cleanup failure must not replace the run's own error; a cleanup
        # failure after a successful run still exits non-zero.
        print("\n== Cleaning up: remove the spool and the installed key ==")
        try:
            await run(inventory, cleanup)
        except Exception as exc:
            print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
            if ok:
                raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
