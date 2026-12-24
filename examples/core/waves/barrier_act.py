# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: an ``act`` barrier -- run a bespoke command and branch on its Result.

This is a *usage* example, not part of the library. An ``act`` barrier is the
action counterpart of the ``fact`` barrier: the driver runs an ``action``
on the real host, the wave closes, and the body resumes with the ``Result``.
The decisive property is that an action *interprets nothing* -- a non-zero
exit is data in the Result, not an exception, so the body can branch on
exit statuses a fact would have raised over (exit 127, command-not-found, is
exactly the status a fact read turns into ``CommandNotFoundError``).

The stream, run over SSH against the inventory hosts:

1. probe ``nginx -v`` -- on a host without nginx this exits 127 and prints
   nothing useful; that *is* the "not installed" datum, read from the Result;
2. install ``nginx`` with the family's own manager (``apt``/``dnf``/``apk``
   and that family's escalation tool -- a stock Alpine image ships no
   ``sudo``, only passwordless ``doas``);
3. probe again -- exit 0 now, with ``nginx version: nginx/x.y.z`` on stderr
   (nginx prints its version there, not on stdout);
4. parse the version and record it to ``/etc/deployed-nginx-version``, only
   on hosts whose second probe actually produced one.

Because the two probes read *live* host state, the barrier is load-bearing:
the second probe would be a lie if it ran before the install applied, and
``run_waves``'s one-request-per-step ordering is what makes it honest.

In a full dry preview (``run_waves(..., dry=True, preview_barriers=True)``) the
``Shell`` barriers do not run: ``Shell.preview_result`` assumes exit 0 with
empty output, so the first probe reads as not installed, the second reports no
parseable version, and the version-gated record is omitted from the plan. The
install step is planned and marked ``(estimated)`` and both probe lines are
``(assumed)``; only a real apply runs the probes and records the version.

The example undoes itself: a cleanup deploy in a ``finally`` removes the
version record and uninstalls the demo package again, on every family.

Run it with::

    uv run python examples/core/waves/barrier_act.py --inventory inventory.json
"""

import asyncio
import json
import re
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
    Shell,
    apk,
    apt,
    dnf,
    files,
    op,
    run,
    run_waves,
    validate_inventory,
)
from reemote.stages import StageItem, act

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_waves`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_waves import inventory_parser

# The package manager and the escalation tool per OS family, selected from
# the host's static ``family``: a host is never addressed by a manager it
# does not have, and a stock Alpine image ships no ``sudo`` at all -- only a
# passwordless ``doas``.
PACKAGE_MODULES = {"Ubuntu": apt.packages, "RedHat": dnf.packages, "Alpine": apk.packages}
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

PROBE = "nginx -v"
VERSION_FILE = "/etc/deployed-nginx-version"
NGINX_PACKAGES = ("nginx",)

# ``nginx -v`` prints ``nginx version: nginx/x.y.z`` on *stderr*; the regex
# reads both streams so the parse does not care which one carried it.
VERSION_RE = re.compile(r"nginx/(\S+)")


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameter for this family's tool."""
    return {BECOME_METHODS.get(family, "sudo"): True}


def parse_version(result: dict) -> str | None:
    """The nginx version a probe reported, or ``None`` when it found none.

    A non-zero exit is *data*: ``None`` is the parsed form of "the command
    was not there" (exit 127) or "it printed nothing parseable" -- the
    caller, not the library, decides what those mean.
    """
    if result["exit_status"] != 0:
        return None
    text = result["stdout"] + result["stderr"]
    match = VERSION_RE.search(text)
    return match.group(1) if match else None


def deploy(host: Host) -> Generator[StageItem]:
    """Probe, install, probe again, record what the second probe reported.

    The stream: an ``act`` barrier whose result says "absent", the install,
    an ``act`` barrier whose result says "present, version x.y.z", and a
    request gated on the parsed answer. Each barrier closes its wave; the
    requests between them ran for real before the next probe fired.
    """
    before = yield act(Shell, command=PROBE, name="Probe nginx before install")
    print(
        f"{host.name}: before install exit={before['exit_status']} "
        f"({'not installed' if parse_version(before) is None else parse_version(before)})"
    )

    yield op(
        PACKAGE_MODULES[host.family],
        name="Install nginx",
        packages=NGINX_PACKAGES,
        **privilege_kwargs(host.family),
    )

    after = yield act(Shell, command=PROBE, name="Probe nginx after install")
    version = parse_version(after)
    print(f"{host.name}: after install exit={after['exit_status']} version={version}")

    if version is not None:
        yield op(
            files.install,
            name="Record the deployed version",
            dest=VERSION_FILE,
            content=f"nginx {version}\n",
            mode="0644",
            **privilege_kwargs(host.family),
        )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Undo the example: remove the version record, uninstall nginx."""
    yield op(
        files.file,
        name="Remove the version record",
        path=VERSION_FILE,
        present=False,
        **privilege_kwargs(host.family),
    )
    yield op(
        PACKAGE_MODULES[host.family],
        name="Uninstall nginx",
        packages=NGINX_PACKAGES,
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
        print("\n== Wave tree: probe, install, probe, gated record ==")
        print(report.tree())

        # After a successful run every host must have answered the second
        # probe with a parseable version -- the install guarantees it. (The
        # *first* probe is not asserted: its exit status is data, and a host
        # that already carried nginx would honestly report a version there.)
        recorded = [
            entry.host
            for entry in report.merged().log
            if entry.name == "Record the deployed version" and entry.changed
        ]
        print(f"\nversion recorded on: {', '.join(recorded) or 'nobody'}")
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
        print("\n== Cleaning up: remove the version record, uninstall ==")
        try:
            await run(inventory, cleanup)
        except Exception as exc:
            print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
            if ok:
                raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
