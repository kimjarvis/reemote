# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: extract a source tarball with files.unarchive (issues #21, #58, #73).

This is a *usage* example, not part of the library. ``files.unarchive`` is the
pyinfra ``files.unarchive`` migration that closes issue #21 -- Ansible's
``unarchive`` parity for the build-from-source path: it extracts an archive
into a remote directory, idempotently gated by ``creates``.

The geerlingguy.php-xdebug role is the canonical case. Its first task on the
default (and only) install path is::

    - name: Untar Xdebug.
      unarchive:
        src: "https://xdebug.org/files/xdebug-{{ php_xdebug_version }}.tgz"
        dest: "{{ workspace }}"
        creates: "{{ workspace }}/xdebug-{{ php_xdebug_version }}"
        copy: false

``copy: false`` means the source is a URL, not a controller-side file pushed
first; ``creates:`` skips the whole task once the extracted directory exists.
Before issue #21 that task needed a three-piece workaround -- a control-side
``urllib`` fetch, a ``files.put`` of the tarball into a ``/tmp`` spool, and a
``tar`` ``Shell`` action *outside* the deploys whose ``creates:`` idempotence
was reconstructed control-side from a ``FileExists`` snapshot. Here the whole
task collapses to ONE in-deploy request, restoring Ansible's one-task shape.

How it works:

* **URL or remote path.** ``src`` is auto-detected: an ``http(s)`` URL is
  fetched *control-side* as binary bytes (the ``_fetch_url_bytes`` seam
  ``files.fetch_url`` rides, without its text-only decode -- a ``.tgz`` body
  never raises), spooled to a URL-derived ``/tmp`` name over unprivileged scp,
  extracted, and the spool removed. Any other ``src`` is a remote path already
  on the target, extracted in place and left alone (pyinfra's
  ``remote_src=True``). The control-side fetch works when only the control
  machine has internet egress; the host needs ``tar`` (or ``unzip`` for a
  ``.zip``), never ``curl``/``wget``.
* **The creates gate.** ``creates`` is Ansible's idempotence, resolved
  in-operation through the ``FileExists`` fact (``test -e``, so it sees the
  extracted *directory* Ansible names). A converged host reports
  ``changed=False`` with zero commands and skips the fetch entirely. Without
  ``creates`` the operation is stateless like pyinfra's: extraction always
  yields.
* **dest created when absent.** The workspace directory is created with its
  parents when missing (the issue's requirement -- pyinfra raises instead).
* **Two privilege levels.** The extraction, mkdir, spool cleanup, ownership
  and mode steps are shell text, so the family escalation tool elevates
  them for a root-owned workspace; the scp spool transfer stays unprivileged
  regardless.
* **An archive this same deploy stages (issue #73).** A remote ``src`` that is
  absent raises -- except in a materialization that can never send, where the
  request reports a plan line instead. That is what makes the Ansible
  controller-asset ``unarchive`` (``copy: yes``, a file from the role's ``files/``
  directory) expressible as one deploy: ``files.install(content=<bytes>)``
  spools the archive, ``files.unarchive`` extracts it, and ``--dry`` previews
  both. The fourth deploy below shows that pair. The *preview* is the issue
  #73 payoff; a real run prepares before it applies, so its extraction reads
  host state the same run's install half has not staged yet -- the script
  therefore runs an install-only staging pass first, and in the pair run that
  follows the install reports no change while the extraction applies against
  a file prepare could already see.
* **Ownership and mode.** ``user``/``group`` chown ``dest`` recursively after
  the extraction, and ``mode`` (issue #58, Ansible's ``unarchive`` ``mode:``)
  chmods it recursively after the chown -- a chown clears setuid/setgid bits,
  so the mode lands last. Both cover everything under ``dest``, so extract
  into a dedicated directory rather than a shared one such as ``/tmp``.

The body runs once per phase (prepare, then apply), so the URL is fetched
twice per host. Pass ``checksum="sha256:<hexdigest>"`` (the
``files.download_url`` contract) to pin the bytes -- both phases then verify the
same digest and stage byte-identical content. This example omits it so it
stays runnable against the live xdebug.org URL; add it in production from the
vendor's published value.

The script extracts the tarball, then runs the very same deploy a second
time: the first run extracts, the second reports no change on every host (the
``creates`` directory now exists, so the gate short-circuits before any
fetch). A third deploy shows the issue #58 addition -- the same extraction
with Ansible's ``mode: 0755``, which the geerlingguy.helm role asks for. A
fourth stages the archive itself with ``files.install`` and previews the pair
``--dry`` (issue #73), then runs it for real behind an install-only staging
pass. A cleanup pass then removes the three dedicated extraction directories
so the shared host is left as found; the shared ``/usr/local/src`` workspace
itself is left alone.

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
first, which installs ``curl`` on the Ubuntu and Alpine hosts (RedHat ships it
with ``rpm``; the target needs ``tar``, or ``unzip`` for a ``.zip``, and
``tar`` ships in every supported family's base image). It uses
``files.unarchive``, ``files.install`` and
``files.directory`` and does not provision anything itself. The inventory path
is given by ``--inventory`` (e.g. ``inventory.json``); edit that file to target
your machines. ``--check`` stops
after the initial dry plan; a real run executes all four deploys and then
removes the dedicated extraction directories in a cleanup pass.

Run it with::

    uv run python examples/modules/files/files_unarchive.py --inventory inventory.json
"""

import asyncio
import io
import json
import sys
import tarfile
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

# The php-xdebug source tarball: the role's build-from-source first step. The
# URL, workspace and creates path are plain hashable strs, equal across phases.
XDEBUG_VERSION = "3.3.2"
TARBALL_URL = f"https://xdebug.org/files/xdebug-{XDEBUG_VERSION}.tgz"
WORKSPACE = "/usr/local/src"
SRC_DIR = f"{WORKSPACE}/xdebug-{XDEBUG_VERSION}"

# Issue #58's motivating case: geerlingguy.helm extracts the vendor tarball and
# spells ``mode: 0755`` on it. The dedicated ``dest`` matters -- the recursive
# chmod covers everything under it, not only the archive's members.
HELM_VERSION = "v3.2.1"
HELM_URL = f"https://get.helm.sh/helm-{HELM_VERSION}-linux-amd64.tar.gz"
HELM_DIR = f"{WORKSPACE}/helm"
HELM_EXTRACTED = f"{HELM_DIR}/linux-amd64"

# Issue #73's shape: the archive is not a URL but a file the *same deploy*
# stages, the Ansible controller asset a role keeps in ``files/``. The bytes
# are a tiny generated tarball (one ``payload`` member, built once at import
# by ``_make_staged_archive``); the extraction below is what reads them.
STAGE_DIR = f"{WORKSPACE}/reemote-example"
STAGED_ARCHIVE = f"{STAGE_DIR}/payload.tar.gz"


def _make_staged_archive() -> bytes:
    """The ``payload.tar.gz`` bytes: one ``payload`` file member.

    Computed once at import, so the ``files.install`` request hashes the same
    bytes in both phases. ``tar -xz`` (the operation's extraction) needs a
    real tar inside the gzip, not a bare compressed text.
    """
    buf = io.BytesIO()
    payload = b"payload placeholder\n"
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo("payload")
        info.size = len(payload)
        tar.addfile(info, io.BytesIO(payload))
    return buf.getvalue()


STAGED_CONTENT = _make_staged_archive()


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
    """Untar Xdebug into the workspace, gated by the extracted source directory.

    One request replaces the role-migration workaround's fetch helper, spool
    deploy and out-of-deploy ``tar`` action. The become spread elevates the
    extraction (and the workspace mkdir / spool cleanup) for the root-owned
    ``/usr/local/src``; the scp spool transfer always rides as the login user,
    and the fetch happens control-side before either. ``creates=SRC_DIR`` is
    Ansible's ``creates:`` -- once the extracted directory exists the request
    is a no-op and the tarball is never fetched. Add
    ``checksum="sha256:<hex>"`` to pin the tarball in production.
    """
    become = privilege_kwargs(host.family)
    yield op(
        files.unarchive,
        name="Untar Xdebug",
        src=TARBALL_URL,
        dest=WORKSPACE,
        creates=SRC_DIR,
        **become,
    )


def extract_with_mode(host: Host) -> Generator[OperationRequest]:
    """The same extraction with Ansible's ``unarchive`` ``mode:`` (issue #58).

    ``mode="0755"`` is a real parameter, normalised like every other files
    metadata mode (``755``, ``"755"``, ``"0755"``, ``"0o755"`` and a symbolic
    mode all spell the request) and applied with ``chmod -R`` on ``dest``
    *after* the extraction and any ownership step. Convergence stays
    ``creates``-gated: once the tree is extracted the request is a no-op, so a
    mode-only drift is not re-applied -- manage an already-extracted tree's
    metadata with ``files.directory(recursive=True)`` instead.
    """
    become = privilege_kwargs(host.family)
    yield op(
        files.unarchive,
        name="Unpack the helm tarball",
        src=HELM_URL,
        dest=HELM_DIR,
        creates=HELM_EXTRACTED,
        mode="0755",
        **become,
    )


def spool_then_extract(host: Host) -> Generator[OperationRequest]:
    """Stage the archive in the same deploy, then extract it (issue #73).

    Ansible's ``unarchive`` with ``copy: yes`` ships a controller-side file and
    unpacks it; reemote has no controller path, so the role's asset becomes
    ``files.install(content=<bytes>)`` followed by ``files.unarchive`` on that
    remote path. Before issue #73 the pair could not share one deploy: the dry
    preview read the ``File`` fact for an archive only the apply would spool and
    raised ``src ... does not exist``. Now the preview plans it, while a real
    apply still raises if the archive is genuinely missing -- which is why
    ``main`` stages it with ``stage_archive`` before the pair's real run.
    """
    become = privilege_kwargs(host.family)
    yield op(
        files.install,
        name="Spool the payload archive",
        content=STAGED_CONTENT,
        dest=STAGED_ARCHIVE,
        mode="0644",
        **become,
    )
    yield op(
        files.unarchive,
        name="Extract the payload archive",
        src=STAGED_ARCHIVE,
        dest=STAGE_DIR,
        creates=f"{STAGE_DIR}/payload",
        **become,
    )


def stage_archive(host: Host) -> Generator[OperationRequest]:
    """The install half on its own: stage the archive a clean host lacks.

    A real run prepares before it applies, so the pair's extraction can only
    see an archive an earlier run already staged. This one-request deploy puts
    it there; the pair run that follows then converges (no-change install,
    real extraction).
    """
    become = privilege_kwargs(host.family)
    yield op(
        files.install,
        name="Spool the payload archive",
        content=STAGED_CONTENT,
        dest=STAGED_ARCHIVE,
        mode="0644",
        **become,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the dedicated extraction directories, not the shared workspace."""
    become = privilege_kwargs(host.family)
    yield op(
        files.directory,
        name="Remove Xdebug source dir (cleanup)",
        path=SRC_DIR,
        present=False,
        **become,
    )
    yield op(
        files.directory,
        name="Remove helm dir (cleanup)",
        path=HELM_DIR,
        present=False,
        **become,
    )
    yield op(
        files.directory,
        name="Remove staged payload dir (cleanup)",
        path=STAGE_DIR,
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
        print("== Plan: untar Xdebug (--dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # First real run: fetch control-side, spool + extract on every host
            # whose creates path is absent.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Log: untar Xdebug (first run) ==")
            assert report is not None
            print(format_log(report))

            # Second run of the SAME deploy: the creates directory now exists, so
            # the FileExists gate short-circuits -- no fetch, no commands, every
            # request reports no change.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Log: untar Xdebug (second run, no-op) ==")
            assert report is not None
            print(format_log(report))

            # Third deploy: the issue #58 form. --dry shows the trailing
            # ``chmod -R 755`` in the plan, then the real run applies it to the
            # whole extracted tree.
            plans, _, _hosts = await run(inventory, extract_with_mode, dry=True)
            print("\n== Plan: extract with mode 0755 (--dry) ==")
            print(format_plan(plans))

            plans, report, _hosts = await run(inventory, extract_with_mode)
            print("\n== Log: extract with mode 0755 ==")
            assert report is not None
            print(format_log(report))

            # Fourth deploy (issue #73): the archive is staged by the request before
            # it. --dry reads host state the apply has not created yet, so the
            # extraction plans itself ("absent at plan time; extraction planned once
            # it is staged") instead of aborting the preview.
            plans, _, _hosts = await run(inventory, spool_then_extract, dry=True)
            print("\n== Plan: spool then extract (--dry) ==")
            print(format_plan(plans))

            # A real run prepares before it applies, so the pair's extraction
            # reads host state the same run's install half has not staged yet --
            # the plan line only covers a preview that sends nothing. Stage the
            # archive with an install-only run first.
            plans, report, _hosts = await run(inventory, stage_archive)
            print("\n== Log: stage the payload archive (install-only run) ==")
            assert report is not None
            print(format_log(report))

            # The pair for real: the install is the no-op it converges to, and
            # the extraction applies against an archive prepare could already see.
            plans, report, _hosts = await run(inventory, spool_then_extract)
            print("\n== Log: spool then extract ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            print("\n== Cleaning up the extraction directories ==")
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