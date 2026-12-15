# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install, upgrade and remove RubyGems packages with ``gem.packages``.

This is a *usage* example, not part of the library. It shows how an application
drives reemote's two-phase execution model end to end over a **real SSH
transport** (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) -- an inventory is just a list of dictionaries, each
   holding a host's name plus its SSH ``connection`` information -- and
   validate it up front with ``validate_inventory``, so a malformed file fails
   with an ``InventoryError`` naming the offending entry before any host is
   materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest`` objects,
   none of them guarded by a ``when`` predicate, so every host in the inventory
   runs the same request sequence.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan and sends no mutating command).

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example uses
the *default* factory (``Host.from_inventory``). Each plain ``Host`` lazily opens
an asyncssh connection from its ``connection`` data, gathers facts and runs
commands for real, and ``run`` closes those connections when it finishes.

``gem.packages`` is reemote's port of the baseline's ``gem.packages``, extended
to the surface the Ansible ``gem`` module needs (issue #57): it installs, updates
or removes RubyGems packages given as bare names or ``<pkg>=<version>`` pins,
system-wide (the default), into the invoking user's gem directory
(``user_install=True``), or into a store relocated with ``gem_home``/``gem_path``.
The operation is idempotent on the ``GemPackages`` fact (``gem list --local``):
a pinned request is present when one of its installed versions satisfies the pin
-- verbatim for a literal one, or by ``fnmatch`` for a wildcard such as
``rainbow=3.1.*`` (issue #81) -- and an unpinned one when the name is installed
at any version, so re-running is a no-op. With ``latest=True``, every unpinned
request instead reads ``GemRemoteVersions`` and converges on the newest *exact*
remote version: missing gems install that version directly, outdated gems join a
later exact-pinned install batch, and an already-newest gem is a no-op even when
older versions remain installed. Pinned and wildcard-pinned requests are never
upgrade candidates.

The script exercises the operation across several scopes and controls, each
request built by the same deploy:

* **System store, pinned and unpinned** -- installs ``rainbow=3.1.1`` and
  ``paint`` twice, then removes them twice. The pin is reemote's one user-facing
  spelling, shared with apt, dnf, apk and npm, and rides through to the install
  shell translated into gem's own grammar as ``rainbow:3.1.1``; ``paint`` is
  unpinned. Removal is version-aware: the pinned removal renders ``--version
  3.1.1`` (gem uninstall has no ``name:version`` token) and the bare-name
  ``paint`` goes with ``-a`` -- both non-interactive with ``-x`` and ``-I``.
* **Wildcard convergence** -- a ``rainbow=3.1.*`` request follows the install.
  In the prepare phase it sees the gem absent and plans an install; apply
  re-evaluates against the fresh listing after the first request landed 3.1.1
  and reports no change, showing the ``fnmatch`` presence gate without feeding a
  glob requirement to gem's CLI.
* **``latest=True``** -- an unpinned ``rainbow`` installs the newest exact remote
  version (3.1.1) and its repeat is a no-op; then ``rainbow=3.1.0`` is installed
  deliberately and a further ``latest=True`` request upgrades it by installing
  the exact newest version. The bare-name removal clears every installed
  version.
* **Install controls** -- ``paint=2.3.0`` is installed with ``repository``,
  ``include_dependencies=False``, ``force=True``, ``norc=False``,
  ``pre_release=True``, ``include_doc=True``, ``env_shebang=True`` and
  ``build_flags`` set, so every non-source installation flag is rendered in the
  real command; the repeat is a no-op.
* **User scope** -- ``rainbow=3.1.1`` is installed into the invoking user's gem
  directory with ``user_install=True`` (unprivileged), repeated as a no-op, and
  removed with the same scope. A second pair installs and removes
  ``paint=2.3.0`` with ``override_platform_install_dir=True``, which resolves
  ``GemUserInstallDir`` and passes it as an explicit ``--install-dir`` with
  ``<dir>/bin`` as the default bindir.
* **Relocated store** -- ``rainbow=3.1.1`` is installed into
  ``/tmp/reemote-gem-example-store`` with ``gem_home``, ``gem_path`` and an
  explicit ``bindir`` under that tree, repeated as a no-op, then removed again.
  The removal names only ``gem_home``: RubyGems 3.2 on CentOS Stream 9 builds a
  ``Gem::RDoc`` unconditionally in ``gem uninstall``, so a ``GEM_PATH`` pinned
  solely to the relocated store hides the distro's ``rdoc`` gem and aborts the
  uninstall with ``uninitialized constant Gem::RDoc``; leaving the default
  lookup path keeps the same relocated ``GEM_HOME`` target. The cleanup deploy
  deletes the whole store directory.

``gem_source`` is not exercised live: it requires a local ``.gem`` artifact and
is deliberately stateless, so every present request reports a change. The pytest
suite covers it. Removal's store gate -- skipping ``default:`` gems and gems
outside the writable home -- is likewise covered by the module tests; this
script's removals target gems it installed into a writable store.

Every system-store request is elevated, because gem's root-owned ``GEM_HOME``
writes need root: ``sudo`` on Ubuntu and RedHat, and passwordless ``doas -n`` on
the Alpine host, which has no ``sudo`` installed at all. The user-scope and
relocated-store requests write under the connecting user's own directories and
carry no escalation. The deploy reads the Alpine split from the host's static
``family``, so both execution phases make the same decision. A cleanup deploy
runs in a ``finally`` after the apply run: it removes any residual system or
user copies of ``rainbow`` and ``paint`` and deletes the relocated store, so
even a failed run leaves the shared hosts clean; a cleanup failure never
replaces the deploy's own error, but exits non-zero when the deploy succeeded.
``--check`` stops after the dry plan and never runs that cleanup or creates the
store.

Every request is unguarded: the deploy runs on every host the supplied inventory
holds, because gem is pure-Ruby tooling that all three families ship and the
install/removal sequence works the same way on each. It assumes RubyGems is
already provisioned on every host: run the standalone ``provision_gem.py
--inventory inventory.json --present True`` first. The baseline's
``requires_command`` gating is deliberately dropped, so on a host with no gem
the fact read exits 127 and raises ``CommandNotFoundError`` before a single
change is planned. This example does not provision RubyGems itself.

Run it with::

    uv run python examples/modules/gem/gem_packages.py --inventory inventory.json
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
    gem,
    op,
    run,
    validate_inventory,
)

# The gem provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_gem`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_gem import inventory_parser

# A pinned gem and an unpinned gem for the system-store cycle. Module-level
# tuples, so the request kwargs stay hashable and identical in both phases.
PACKAGES = ("rainbow=3.1.1", "paint")
WILDCARD_PACKAGES = ("rainbow=3.1.*",)
LATEST_PACKAGES = ("rainbow",)
OLD_PACKAGES = ("rainbow=3.1.0",)

# The install controls pair. ``paint=2.3.0`` is the newest published paint.
FLAGS_PACKAGES = ("paint=2.3.0",)
FLAG_REPOSITORY = "https://rubygems.org"
FLAG_BUILD_FLAGS = "--with-cflags=-O2"

# The user-scope pair: ordinary ``--user-install`` then the Fedora-style
# explicit ``--install-dir`` override.
USER_PACKAGES = ("rainbow=3.1.1",)
OVERRIDE_PACKAGES = ("paint=2.3.0",)

# The relocated store, its explicit bindir, and the gem installed there.
RELOCATED_STORE = "/tmp/reemote-gem-example-store"
RELOCATED_BINDIR = "/tmp/reemote-gem-example-store/bin"
RELOCATED_PACKAGES = ("rainbow=3.1.1",)

# Names the cleanup deploy removes if a failure left them behind.
CLEANUP_NAMES = ("rainbow", "paint")


def is_alpine(host: Host) -> bool:
    """Whether the host escalates with ``doas`` rather than ``sudo``.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, so both deploy phases
    reach the same decision and the determinism guard holds. It is *not* a
    ``when`` guard -- no request is skipped on any host -- but the escalator
    choice: the Alpine demo host ships no ``sudo`` binary at all, while the
    Ubuntu and RedHat hosts elevate through ``sudo``.
    """
    return host.family == "Alpine"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Exercise the system, user and relocated scopes of ``gem.packages``.

    Branch-free apart from the static family escalation, so the request
    sequence is identical in the prepare and apply phases. Prepare plans
    against the pre-deployment facts; apply re-evaluates each request against
    the fresh per-step fact cache, so repeats converge to no-ops and each pair
    installs then removes its own gems.
    """
    doas = is_alpine(host)
    sudo = not doas

    # System store: pinned + unpinned install twice, wildcard convergence, then
    # removal twice (pinned --version and bare -a).
    yield op(
        gem.packages,
        name="Install rainbow and paint system-wide",
        packages=PACKAGES,
        sudo=sudo,
        doas=doas,
    )
    yield op(
        gem.packages,
        name="Re-run install (no-op)",
        packages=PACKAGES,
        sudo=sudo,
        doas=doas,
    )
    yield op(
        gem.packages,
        name="Converge rainbow through a wildcard pin",
        packages=WILDCARD_PACKAGES,
        sudo=sudo,
        doas=doas,
    )
    yield op(
        gem.packages,
        name="Remove them again",
        packages=PACKAGES,
        present=False,
        sudo=sudo,
        doas=doas,
    )
    yield op(
        gem.packages,
        name="Re-run removal (no-op)",
        packages=PACKAGES,
        present=False,
        sudo=sudo,
        doas=doas,
    )

    # latest=True: a missing gem installs the newest exact remote version, its
    # repeat is a no-op; then an older pinned version is upgraded in place.
    yield op(
        gem.packages,
        name="Install unpinned rainbow at latest",
        packages=LATEST_PACKAGES,
        latest=True,
        sudo=sudo,
        doas=doas,
    )
    yield op(
        gem.packages,
        name="Re-run latest install (no-op)",
        packages=LATEST_PACKAGES,
        latest=True,
        sudo=sudo,
        doas=doas,
    )
    yield op(
        gem.packages,
        name="Remove rainbow again",
        packages=LATEST_PACKAGES,
        present=False,
        sudo=sudo,
        doas=doas,
    )
    yield op(
        gem.packages,
        name="Install rainbow 3.1.0 to set up an upgrade",
        packages=OLD_PACKAGES,
        sudo=sudo,
        doas=doas,
    )
    yield op(
        gem.packages,
        name="Upgrade installed rainbow to latest",
        packages=LATEST_PACKAGES,
        latest=True,
        sudo=sudo,
        doas=doas,
    )
    yield op(
        gem.packages,
        name="Remove all rainbow versions",
        packages=LATEST_PACKAGES,
        present=False,
        sudo=sudo,
        doas=doas,
    )

    # Install controls: repository, include_dependencies, force, norc,
    # pre_release, include_doc, env_shebang and build_flags.
    yield op(
        gem.packages,
        name="Install paint with every install control set",
        packages=FLAGS_PACKAGES,
        repository=FLAG_REPOSITORY,
        include_dependencies=False,
        force=True,
        norc=False,
        pre_release=True,
        include_doc=True,
        env_shebang=True,
        build_flags=FLAG_BUILD_FLAGS,
        sudo=sudo,
        doas=doas,
    )
    yield op(
        gem.packages,
        name="Re-run controlled install (no-op)",
        packages=FLAGS_PACKAGES,
        repository=FLAG_REPOSITORY,
        include_dependencies=False,
        force=True,
        norc=False,
        pre_release=True,
        include_doc=True,
        env_shebang=True,
        build_flags=FLAG_BUILD_FLAGS,
        sudo=sudo,
        doas=doas,
    )
    yield op(
        gem.packages,
        name="Remove paint again",
        packages=("paint",),
        present=False,
        sudo=sudo,
        doas=doas,
    )

    # User scope: ordinary --user-install, unprivileged.
    yield op(
        gem.packages,
        name="Install rainbow into the user gem directory",
        packages=USER_PACKAGES,
        user_install=True,
    )
    yield op(
        gem.packages,
        name="Re-run user install (no-op)",
        packages=USER_PACKAGES,
        user_install=True,
    )
    yield op(
        gem.packages,
        name="Remove rainbow from the user gem directory",
        packages=USER_PACKAGES,
        present=False,
        user_install=True,
    )

    # Override platform install dir: resolve GemUserInstallDir and pass it as
    # an explicit --install-dir, with <dir>/bin as the default bindir.
    yield op(
        gem.packages,
        name="Install paint with override_platform_install_dir",
        packages=OVERRIDE_PACKAGES,
        user_install=True,
        override_platform_install_dir=True,
    )
    yield op(
        gem.packages,
        name="Remove paint with override_platform_install_dir",
        packages=OVERRIDE_PACKAGES,
        present=False,
        user_install=True,
        override_platform_install_dir=True,
    )

    # Relocated store under /tmp: gem_home, gem_path and explicit bindir.
    yield op(
        gem.packages,
        name="Install rainbow into a relocated gem store",
        packages=RELOCATED_PACKAGES,
        gem_home=RELOCATED_STORE,
        gem_path=RELOCATED_STORE,
        bindir=RELOCATED_BINDIR,
    )
    yield op(
        gem.packages,
        name="Re-run relocated install (no-op)",
        packages=RELOCATED_PACKAGES,
        gem_home=RELOCATED_STORE,
        gem_path=RELOCATED_STORE,
        bindir=RELOCATED_BINDIR,
    )
    # The removal names only gem_home: RubyGems 3.2 on CentOS Stream 9 builds a
    # Gem::RDoc unconditionally in ``gem uninstall``, so a GEM_PATH pinned
    # solely to the relocated store hides the distro's rdoc gem and aborts the
    # uninstall with ``uninitialized constant Gem::RDoc``. Leaving GEM_PATH at
    # its default keeps the same relocated GEM_HOME target. The cleanup deploy
    # still deletes the whole store directory.
    yield op(
        gem.packages,
        name="Remove rainbow from the relocated store",
        packages=RELOCATED_PACKAGES,
        present=False,
        gem_home=RELOCATED_STORE,
        bindir=RELOCATED_BINDIR,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove any residual example gems and the relocated store.

    Idempotent on the fresh ``GemPackages`` facts (absent gems and an absent
    directory plan no change), so the shared hosts are left as found even when
    the deploy failed mid-sequence or a prior run was interrupted.
    """
    doas = is_alpine(host)
    sudo = not doas
    yield op(
        gem.packages,
        name="Ensure system example gems are removed",
        packages=CLEANUP_NAMES,
        present=False,
        sudo=sudo,
        doas=doas,
    )
    yield op(
        gem.packages,
        name="Ensure user example gems are removed",
        packages=CLEANUP_NAMES,
        present=False,
        user_install=True,
    )
    yield op(
        files.directory,
        name="Remove the relocated gem store",
        path=RELOCATED_STORE,
        present=False,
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

        # --dry: prepare phase only. Facts are still gathered over SSH (the
        # ``gem list`` reads are read-only) so the plan reflects each host's
        # real pre-deployment state; no mutating command is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts over SSH.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Remove any residue whatever happened above -- the shared hosts
            # must come back as the sweep found them (see cleanup()). A
            # cleanup failure must not replace the deploy's own error: print it
            # and exit non-zero only when the deploy itself succeeded.
            print("\n== Cleaning up the example artifacts ==")
            try:
                await run(inventory, cleanup)
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, and it fails
        # before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command (a missing gem
        # binary surfaces as CommandNotFoundError, a CommandError subclass).
        # Print that message -- no traceback -- and exit non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
