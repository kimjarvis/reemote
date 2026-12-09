# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``minio`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.minio`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``minio`` role mapping (``cluster_mode``, ``package_path``, ``buckets``,
   ``users``, ``sync`` and the rest of the
   :class:`~reemote.roles.minio.MinioVars` fields) is bound under the bare
   field names, the call-site ``MINIO_OVERRIDES`` below win over them, and a
   bad value raises before any host is contacted.
3. Build the deploy -- the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs: the ``install done`` checkpoint, the handler it
   notifies and every ``mc`` command are barriers *inside* the body, not
   separate ``run()`` calls. ``run_waves`` owns the host connections and
   closes them itself.

   The one thing the example adds ahead of the role is the release bundle
   itself, fetched from the URL below -- see the package source section.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.

The package source and the call-site ``overrides`` channel
---------------------------------------------------------

The Ansible role shipped a 44 MB ``files/minio.tar.gz``; a library role cannot
(exactly one of ``package_url``/``package_path`` must name the tarball):

* ``package_url`` -- any HTTP(S) URL of a ``.tar.gz``/``.tgz``/``.zip`` release
  bundle holding the ``minio`` and ``mc`` binaries (a mirror of the upstream
  Linux ``minio.tar.gz``). ``files.unarchive`` fetches it control-side.
* ``package_path`` -- a controller-side path to the same bundle; the bytes are
  read once and spooled to ``/tmp/minio.tar.gz`` on each host before the
  extraction.

``MINIO_OVERRIDES`` below supplies ``package_url`` -- the upstream Ansible role's
own ``files/minio.tar.gz``, read by ``files.unarchive`` control-side -- so a plain
run needs no operator preparation::

    uv run python examples/roles/minio.py

Set ``REEMOTE_MINIO_PACKAGE`` to a controller-side bundle and the example swaps to
``package_path`` instead (exactly one of the two keys may be set), which is the
offline/mirror case::

    REEMOTE_MINIO_PACKAGE=/path/to/minio.tar.gz uv run python examples/roles/minio.py

Either way the bundle arrives in the deploy's own first wave, ahead of the
extraction. The overrides also set ``cluster_mode`` off (each host
runs standalone against its own ``data_dir``, the role's non-cluster env
branch) and name one bucket, one admin user and one ``mc mirror`` sync pair
-- the three features the role keeps behind ``tags: never``, which are
ordinary variables here (D2). ``sync`` points its target back at this same
host (``127.0.0.1``), so the example needs no second endpoint to show the
mirror unit. Precedence is model defaults < inventory role mapping < these
overrides.

Installing and running
----------------------

The role renders ``/etc/default/minio``, the systemd unit and the sync units
control-side with Jinja2, so it needs the template extra::

    pip install "reemote[templates]"

Run it with::

    uv run python examples/roles/minio.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep
-- ``run_waves`` plans the install and configure requests, parks on the
``install done`` checkpoint (``barrier: install done -> unknown until run``)
and stops, gathering facts over SSH but applying nothing. The ``Unpack
minio.tar.gz`` line of that preview reads ``src /tmp/minio.tar.gz absent at
plan time; extraction planned once it is staged`` -- the archive is spooled by
the request before it, which a preview never applies, so the operation plans
the extraction instead of raising on the absent file (issue #73). A converged
rerun is the honest preview: run the whole program a second time and every
request reports no change -- the binaries are unpacked, the rendered files are
byte-identical, the unit is running -- so the restart handler does not fire.
The ``mc`` shells still re-run: their results are data, not state (D9).

Hosts outside the role's ``TARGET_FAMILIES`` (`"Ubuntu"`, `"RedHat"` -- the two
systemd-bearing inventory families) emit nothing at all -- the role's family
guard is its body's opening ``if``, so such a host (Alpine's OpenRC) returns
before its first ``yield`` and appears in no wave.

Undoing the demo
----------------

The role installs no package -- it unpacks a release bundle into the
``install_dir`` under ``basedir`` and configures a service account around it --
so the undo pass runs that list backwards from a ``finally``, as plain ``run``
directions: both units down and off boot (``minio`` and the one bucket-sync unit
the demo's single ``sync`` item renders), then the files it wrote -- the unit,
``/etc/default/minio``, the two ``/tmp`` spools -- then ``systemd.daemon_reload``
so the removed units stop being listed, then the five directories
:data:`~reemote.roles.minio.resolve_dirs` derives, then the account with its home.

The whole ``/data/minio`` tree goes with it -- the five directories
:data:`~reemote.roles.minio.resolve_dirs` derives and then their ``basedir``
parent -- which is the one place this pass departs from the elasticsearch rule
about data directories: here the role created every directory in the tree from
nothing, and the demo's single bucket holds no
objects, whereas an elasticsearch node's ``/var/lib`` belongs to a package and
may hold an operator's indexes. The ``mc`` alias, policy and user the
``objects`` and ``accounts`` waves created live in that tree and in
``~minio/.mc``, so removing the tree and the home takes all three with it; no
``mc`` command is re-run in the reverse direction, which would only work while
the server is still up.
"""

import asyncio
import json
import os
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    files,
    op,
    resolve_vars,
    run,
    run_waves,
    server,
    systemd,
    validate_inventory,
)
from reemote.roles import MinioVars, minio
from reemote.roles.minio import (
    BUNDLED_POLICY_FILE,
    ENV_PATH,
    PACKAGE_SPOOL,
    POLICY_SPOOL_DIR,
    SERVICE,
    TARGET_FAMILIES,
    UNIT_PATH,
    resolve_dirs,
)

#: The release bundle the upstream Ansible role ships in its ``files/`` -- the
#: ``minio`` and ``mc`` binaries at one top level, which is the shape
#: :func:`~reemote.modules.files.unarchive` extracts. Pointing ``package_url`` at
#: it is what makes the example self-sufficient: the fetch is control-side, so no
#: operator step precedes the run.
MINIO_PACKAGE_URL = (
    "https://raw.githubusercontent.com/wezhai/ansible-minio/master/files/minio.tar.gz"
)

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# They use the model's bare field names (``cluster_mode``, ``buckets``) -- the
# same names the inventory's ``minio`` role mapping uses -- and win over it for
# every host. A bucket/user/sync item is the same mapping shape the inventory's
# ``roles.minio`` carries; ``resolve_vars`` validates each into its frozen
# model, so the tuples stay hashable.
MINIO_OVERRIDES: dict[str, object] = {
    "cluster_mode": False,
    # D5: the release bundle holding minio + mc, fetched control-side.
    "package_url": MINIO_PACKAGE_URL,
    "buckets": ({"name": "bucket01", "expire_days": 365},),
    "users": ({"username": "miniouser", "password": "miniouser1"},),
    "sync": (
        {
            "upload_limit": "10MiB",
            "source": {"area_label": "sh"},
            "target": {
                "area_label": "wx",
                "host": "127.0.0.1",
                "port": 9000,
                "access_key": "minioadmin",
                "secret_key": "minioadmin",
            },
            "bucket_mapping": ({"local": "bucket01", "remote": "bucket02"},),
        },
    ),
}

# The controller-side bundle replaces the control-side *fetch* -- and the role
# accepts exactly one of the two sources, so the fetch key goes away with it.
LOCAL_PACKAGE = os.environ.get("REEMOTE_MINIO_PACKAGE")
if LOCAL_PACKAGE:
    MINIO_OVERRIDES.pop("package_url")
    MINIO_OVERRIDES["package_path"] = LOCAL_PACKAGE


# The variables the undo runs on: the model under the demo's own call-site
# overrides, which move the package source, ``cluster_mode`` and the
# bucket/user/sync lists but none of the directories. ``resolve_dirs`` is a pure
# derivation and renders no template, so the five paths the role created are
# named here without a fact -- or without the ``reemote[templates]`` extra the
# role's own renders need.
_UNDO_VARS = MinioVars(**MINIO_OVERRIDES)
UNDO_DIRS = resolve_dirs(_UNDO_VARS) + (_UNDO_VARS.basedir,)

# The bucket-sync unit ``MINIO_OVERRIDES`` renders: the role names it
# ``minio_<from>_<local>_to_<to>_<remote>.service``, so one ``sync`` item with
# one bucket mapping is one unit, and one literal here.
SYNC_UNITS = ("minio_sh_bucket01_to_wx_bucket02.service",)


def undo_minio(host: Host) -> Generator[OperationRequest]:
    """Take the whole MinIO install back out, in reverse order.

    Services first, then the files they run from, then ``daemon_reload``, then
    the tree, then the account: the mirror daemon has to stop before its unit
    file goes, the unpacked binaries stay until nothing is started from them, and
    the user goes last because ``server.user`` cannot remove an account whose
    group is still referenced. Only ``host.family`` is read, so the pass is one
    barrier-free wave. Only the ``daemon_reload`` is unconditional -- the
    baseline form, which is what a plan built before any apply needs in order
    to reload at all; every other request gates itself on host state.
    """
    if host.family not in TARGET_FAMILIES:
        return
    yield op(
        systemd.service,
        name="Stop and disable minio",
        service=SERVICE,
        running=False,
        enabled=False,
        sudo=True,
    )
    for unit in SYNC_UNITS:
        yield op(
            systemd.service,
            name=f"Stop and disable {unit}",
            service=unit,
            running=False,
            enabled=False,
            sudo=True,
        )
    yield op(
        files.file,
        name=f"Remove {UNIT_PATH}",
        path=UNIT_PATH,
        present=False,
        sudo=True,
    )
    for unit in SYNC_UNITS:
        yield op(
            files.file,
            name=f"Remove /etc/systemd/system/{unit}",
            path=f"/etc/systemd/system/{unit}",
            present=False,
            sudo=True,
        )
    yield op(
        files.file,
        name=f"Remove {ENV_PATH}",
        path=ENV_PATH,
        present=False,
        sudo=True,
    )
    yield op(
        files.file,
        name="Remove the spooled policy file",
        path=f"{POLICY_SPOOL_DIR}/{BUNDLED_POLICY_FILE}",
        present=False,
        sudo=True,
    )
    yield op(
        files.file,
        name=f"Remove {PACKAGE_SPOOL}",
        path=PACKAGE_SPOOL,
        present=False,
        sudo=True,
    )
    yield op(
        systemd.daemon_reload,
        name="Reload systemd after the minio units go",
        sudo=True,
    )
    for directory in UNDO_DIRS:
        yield op(
            files.directory,
            name=f"Remove {directory}",
            path=directory,
            present=False,
            sudo=True,
        )
    yield op(
        server.user,
        name="Remove the minio service user",
        user=_UNDO_VARS.sys_user,
        present=False,
        remove_home=True,
        sudo=True,
    )
    yield op(
        server.group,
        name="Remove the minio service group",
        group=_UNDO_VARS.sys_group,
        present=False,
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the target-family hosts the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not entries:
        print("\n== Undo pass: no target-family entries, nothing to hand back ==")
        return
    await run(entries, undo_minio)
    print(
        "\n== Undo pass: minio stopped, its files, tree and service account removed =="
    )


async def main() -> None:
    # Armed as soon as a validated inventory exists and read by the undo finally
    # below: while it is still ``None`` no host was contacted, so there is
    # nothing to hand back. ``demo_ok`` distinguishes the two ways the program
    # can fail -- see the ``finally``.
    inventory: list[dict] | None = None
    demo_ok = False
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's minio role mappings, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError
        # or the missing package source, both ValueErrors -- not mid-run.
        vars_set = resolve_vars(
            MinioVars, "minio", inventory, overrides=MINIO_OVERRIDES
        )
        # The role's whole task list: one per-host generator, barriers and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = minio(vars_set)

        # Dry preview: one wave deep. Facts are still gathered over SSH
        # (read-only) so the plan reflects each host's real pre-deployment
        # state, but the run parks on the ``install done`` checkpoint and
        # applies nothing. run_waves owns the hosts it materializes and closes
        # them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH -- install, configure, the checkpoint and its handler, then
        # one wave per ``mc`` command.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
        demo_ok = True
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
        # A rejected role variable, the missing package source (exactly one of
        # package_url/package_path must be set), a package file the controller
        # cannot read, or an ``mc`` command that failed -- the alias-set
        # non-zero exit is the role body's own hard error. Each is raised
        # before the next wave is built, so nothing is half-applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded ``Restart=always`` unit keeps respawning a server whose
        # binaries the pass has deleted.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
