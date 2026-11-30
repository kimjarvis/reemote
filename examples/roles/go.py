# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``go`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.go`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``go`` role mapping (``version``, ``platform``, ``arch``, ``checksum``,
   ``download_dest`` and ``download_url``, the whole of
   :class:`~reemote.roles.go.GoVars`) is bound under the bare field names, the
   call-site ``GO_OVERRIDES`` below wins over them, and a bad value raises
   before any host is contacted.
3. Build the deploy -- ``go(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs. This role yields one ``act`` barrier, the version probe,
   so the stream is two waves; ``run_waves`` still owns the host connections and
   closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and stubs the tarball fetch -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real, and the controller really downloads the tarball from
``dl.google.com``. Edit ``inventory.json`` in the current directory to target
your machines.

The call-site overrides channel
-------------------------------

``GO_OVERRIDES`` pins ``version`` and ``checksum`` *together*, to the pair
Google publishes for the current stable release. The role's own defaults are
upstream's faithful pin -- ``go_version: "1.17.3"`` with its 2021 digest, exactly
``defaults/main.yml`` -- and a demonstration that means to produce a usable
toolchain asks for something newer. Precedence is model defaults < inventory
role mapping < these overrides, and every name is the model's bare field name:
there is no ``go_`` prefix anywhere.

The pair is not a style choice. The upstream README says it flatly: "If changing
the version, platform, or architecture, you will also need to update this
checksum, too." The role enforces the shape (a 64-character hex digest, or
``null`` to fetch unverified) but it cannot know which digest belongs to which
release, so an override that changes one without the other fails at the download
with ``checksum mismatch`` -- which is the correct outcome for a tarball nobody
verified.

``platform`` and ``arch`` stay at ``linux``/``amd64`` rather than being read from
the host: the upstream role never consults ``ansible_architecture``, so neither
does the migration. Override them per host in the inventory mapping -- e.g.
``"roles": {"go": {"arch": "arm64", "checksum": "..."}}`` -- to install
elsewhere.

Installing and running
----------------------

The role renders nothing with a template engine -- the upstream role ships no
``templates/`` directory -- so no ``reemote[templates]`` extra is needed. Run it
with::

    uv run python examples/roles/go.py

``main`` drives the deploy three times: a ``dry=True`` preview, the apply, then a
second apply. The dry pass parks on the role's one barrier and therefore shows
only the probe: the requests after it depend on what ``go version`` answers, so
they are unknowable and printed as ``→ unknown until run``. That is the honest
preview of a probe-gated role: ``java`` and ``helm`` park the same way on their
first fact barrier.

The first apply runs two waves. Wave 0 is the probe alone (an action, so it
records no change); wave 1 holds the download, the extraction and the profile
file, and on a machine that has never had Go those three all change. The second
apply is the idempotence report: the probe now answers with the installed
release, the version gate skips the download pair entirely -- the tarball is not
fetched again -- and only the profile request remains, reporting no change
because its content already matches.

Two behaviours are worth knowing before you re-run this against a host you
already installed. Raising ``version`` *does* reinstall (deviation D6): the
upstream ``unarchive`` task has no ``creates`` gate, so idempotence lives wholly
in the probe, and a host reporting an older release is removed with
``rm -rf /usr/local/go`` and rebuilt from the new tarball. And the tarball stays
where it was staged (deviation D4): the role keeps upstream's two steps, so
``/usr/local/src/go<version>.linux-amd64.tar.gz`` is left on the host as
``go_download_dest`` says it should be, rather than being spooled to ``/tmp`` and
cleaned up.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families emit nothing at all --
the role's family guard is its body's opening ``if``, so such a host returns
before its first ``yield`` and appears in no wave. The task list itself is
family-neutral (upstream ships no ``vars/<OS>.yml`` and never reads
``ansible_os_family``), so the two target families get byte-identical streams;
Alpine is in the sample inventory and is skipped, exactly as upstream's
``meta/main.yml`` never claimed it.
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    resolve_vars,
    run_waves,
    validate_inventory,
)
from reemote.roles import GoVars, go

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# ``version`` and ``checksum`` move as one unit: the digest Google publishes for
# that exact tarball. They replace the role's upstream-faithful 2021 default, and
# leaving ``platform``, ``arch``, ``download_dest`` and ``download_url`` out shows
# that a partial override keeps the rest of ``defaults/main.yml`` intact.
# Overrides use the model's bare field names -- the same names the inventory's
# ``go`` role mapping uses.
GO_OVERRIDES = {
    "version": "1.27.4",
    "checksum": "7226736c2339719cda28fbf3a54d71aa63bcefe376e98cef00034268dab24840",
}


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's go role mappings, overlaid with the call-site overrides. A
        # rejected value raises here -- a pydantic ValidationError, which is a
        # ValueError -- not mid-run.
        vars_set = resolve_vars(GoVars, "go", inventory, overrides=GO_OVERRIDES)
        # The role's whole task list: one per-host generator. A plain (non-async)
        # factory, so it is called, not awaited.
        deploy = go(vars_set)

        # Dry preview: the version probe is the first thing the body yields, and
        # a dry pass stops at that rendezvous, so only the barrier is printed.
        # Nothing is fetched and no command is sent. run_waves owns the hosts and
        # closes them.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, parked on the probe) ==")
        print(report.tree())

        # Real run: the probe closes wave 0, then wave 1 installs the toolchain
        # over SSH -- the control-side tarball fetch and its elevated install at
        # the staging path, the ``tar -xz`` extraction, and the profile file.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())

        # Second run: the idempotence claim. The probe now names the installed
        # release, so the download pair is skipped before it is planned and the
        # only request left is the profile file, which compares its own content.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (second apply, expect no change) ==")
        print(report.tree())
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
    except (ValueError, TypeError) as exc:
        # A rejected role variable (pydantic's ValidationError is a ValueError),
        # or the role's own hard error: the staged tarball's bytes do not match
        # the pinned ``checksum``, which is raised control-side before anything
        # is written to a host. Both fail with the message that explains it.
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
