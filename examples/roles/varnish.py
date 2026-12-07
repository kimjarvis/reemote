# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``varnish`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.varnish`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``varnish`` role mapping (``version``, ``listen_port``, ``backends``,
   ``vhosts``, ``secret`` and the rest of the
   :class:`~reemote.roles.varnish.VarnishVars` fields) is bound under the bare
   field names, the call-site ``VARNISH_OVERRIDES`` below wins over them, and a
   bad value raises before any host is contacted.
3. Build the deploy -- ``varnish(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs: its ``fact`` barrier (the ``LinuxDistribution`` release
   read that feeds the repository URL -- the deb822 ``Suites`` on Ubuntu, the
   ``el/<major>`` baseurl on RedHat), its checkpoint -- a second one on RedHat,
   because that family's cache refresh is gated on the repository task's own
   ``changed`` flag -- and the ``restart varnish``
   handler sit *inside* the body, not in separate
   ``run()`` calls. ``run_waves`` owns the host connections and closes them
   itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.
The factory itself is a plain (non-``async``) function -- the release read is a
``fact`` barrier and the signing key is fetched by ``apt.sources_file`` itself, or
named in the RedHat ``dnf.repo`` file's ``gpgkey=`` line -- so ``varnish(vars_set)``
is *called*, not awaited.

What the overrides demonstrate
------------------------------

``VARNISH_OVERRIDES`` is handed to ``resolve_vars`` and wins over the inventory's
``varnish`` role mapping for every host. Two of its entries are practical
necessities on a current Ubuntu release, not decoration:

* ``version="7.6"`` -- the role's default is upstream's ``6.6``, and the vendor's
  packagecloud repository publishes ``varnish66`` for ``focal`` only. The repo
  name is derived from the version (``varnish66``, ``varnish76``, ...), so a
  modern release needs a version it ships; the run fails with an apt error on a
  404 repository otherwise. The same derivation names RedHat's
  ``varnishcache_varnish76`` section, whose baseurl takes ``el/<major>`` from the
  read major version instead of a codename -- a lane the vendor fills on EL9 and
  leaves empty on EL10, as the note below the overrides records.
* ``listen_port=6081`` -- upstream binds the front end to ``80``, which a host
  already running a web server has taken. ``6081`` is Varnish's own convention,
  so the accelerator sits in front of the server on ``default_backend_port``.

The remaining entries (``backends``/``vhosts``) make the optional loops of
``default.vcl`` render, so the demonstration covers the whole config set: the
sysvinit fragment, the systemd unit override, the VCL and the admin secret --
plus the ``varnish.params`` environment file on the releases that get it, and
therefore the ``restart varnish`` handler that carries upstream's ``reload
systemd`` folded into it. Overrides and the inventory mapping both use the model's
bare field names -- there is no key prefix anywhere. Precedence is model defaults <
inventory role mapping < these overrides.

Installing and running
----------------------

The role renders four Jinja2 templates, so it needs the optional extra:
``pip install "reemote[templates]"`` (``uv sync --extra templates``, or plain
``uv run`` in this repo). Run it with::

    uv run python examples/roles/varnish.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep --
``run_waves`` parks on the ``LinuxDistribution`` fact barrier and stops
(``barrier: LinuxDistribution -> unknown until run``), reading no further state
and applying nothing, because without the read release neither the repository URL
nor its family's segment -- the deb822 ``Suites`` on Ubuntu, ``el/<major>`` on
RedHat -- can be built. A converged rerun is the honest
preview: run the whole program a second time and it reports no change and queues
no restart, because the repository, keyring and package are in place, all four
rendered files are byte-identical with their ``root:root 0644`` metadata, and the
unit is running and enabled -- so the single checkpoint notifies nobody and the
handler wave disappears. On RedHat the same claim covers one more wave: the
``checkpoint("repository setup done")`` reports no change to the ``.repo`` file,
so the gated ``dnf.makecache`` is not even issued and the converged stream is
three waves, not four.

One real-host note: the repository is packagecloud's, so the first pass downloads
the Varnish packages from it. On RedHat that alone is not enough: the vendor
``varnish`` RPM needs ``libjemalloc.so.2``, which EPEL provides, so this script
composes the shipped :func:`~reemote.roles.repo_epel.repo_epel` role ahead of
``varnish`` on RedHat hosts (the ``elasticsearch_curator`` example's pattern)
and the package resolves. If your network cannot reach
``packagecloud.io``, set ``apt_use_packagecloud=False`` in the inventory's
``varnish`` mapping and the role installs the distribution's own ``varnish``
package instead, leaving the vendor repository unmanaged -- that switch is
upstream's Debian-side ``when:``, so the RedHat repository is managed
unconditionally, as ``setup-RedHat.yml`` has it.

One measured caveat on that vendor pin: it holds on Ubuntu and on EL9, not on
EL10. Packagecloud answers ``200`` for ``varnishcache_varnish76/el/10`` -- which
is why nothing fails there -- but the lane publishes no packages at all, while
``el/9`` carries ``varnish`` from ``7.6.0`` up to ``7.6.5`` (measured December
2026). The RedHat repository is written unconditionally and an empty but
reachable lane is a valid one, so on an EL10 host the ``.repo`` file lands, the
gated ``dnf makecache`` succeeds against nothing, and the role's unscoped
``dnf.packages`` request silently resolves the distribution's own ``varnish``
from AppStream (``7.6.1-5.el10``, a single-package transaction) instead of the
vendor build. No request needs changing for it -- the config, the service and
the handler are the same whichever RPM is installed -- but ``version="7.6"``
picks a *vendor* release only on the two lanes the vendor actually populates.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families emit nothing at all --
the role's family guard is its body's opening ``if``, so such a host (there is
no Alpine ``vars``/``setup`` file upstream) returns before its first
``yield`` and appears in no wave.

Undoing the demo
----------------

The program does not leave Varnish on the hosts: like the apache example's
restore pass, ``main`` ends with an undo pass in a ``finally``, so a failed or
interrupted run tears the demo down too. The pass is a plain ``run`` over the
same inventory, not the role -- the role only converges toward the present
direction, so handing the machine back needs the removal direction of the very
operations it used: ``systemd.service`` down-and-disables ``varnish``; the
vendor repository goes back (Ubuntu one ``apt.sources_file`` with
``present=False``, which takes the ``varnishcache_varnish76`` sources file
*and* the keyring its URL ``signed_by`` installed, RedHat one ``dnf.repo``
whose section is the same file stem); the ``varnish`` package is removed with
the family's own manager (``purge=True`` on apt, so the conffiles go too);
and three ``files`` requests name what no package owns -- the rendered unit
override under ``/etc/systemd/system``, the family's sysvinit fragment, and
the whole ``/etc/varnish`` config tree (params, VCL and secret inside it).
A final ``systemd.daemon_reload`` drops the override the daemon still has
loaded. The distribution-side dependency pairs (``apt-transport-https`` /
``gnupg2``, ``yum-utils``) and the composed EPEL repository stay: stock tools
the host may well have had before the demo, like the fluentd example's undo
leaves its dependency pair. Every request but the unconditional ``daemon_reload``
gates itself on host state, so an unsupported family emits nothing at all, and an
already-clean host or a re-run emits only that reload.
"""

import asyncio
import json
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
    apt,
    dnf,
    files,
    op,
    resolve_vars,
    run,
    run_waves,
    scoped,
    systemd,
    validate_inventory,
)
from reemote.roles import (
    EpelVars,
    VarnishVars,
    repo_epel,
    varnish,
)
from reemote.roles.varnish import (
    PACKAGECLOUD_BASE_URL,
    SYSVINIT_PATHS,
    UNIT_PATH,
    packagecloud_repo,
)

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# The version selects a packagecloud repository the target release actually
# publishes, and the port keeps the front end off a web server's 80; the backend
# and vhost entries turn on the optional ``default.vcl`` loops and so the whole
# four-file configure stage with the handler it notifies. Overrides use the
# model's bare field names -- the same names the inventory's ``varnish`` role
# mapping uses -- and win over it for every host.
VARNISH_OVERRIDES = {
    "version": "7.6",
    "listen_port": 6081,
    "default_backend_host": "127.0.0.1",
    "default_backend_port": 80,
    "backends": {"app": {"host": "127.0.0.1", "port": 8080}},
    "vhosts": {"www.example.com": {"backend": "app"}},
}

# The two families the role acts on; the undo pass filters on the same
# inventory key the role's own family guard reads.
FAMILIES = ("Ubuntu", "RedHat")

# The vendor repository artifacts, derived exactly as the role derives them
# from the overridden version: ``packagecloud_repo`` names the repository
# (``7.6`` -> ``varnish76``), the sources-file stem prefixes it with
# ``varnishcache_``, and the gpg URL sits under the repository on
# packagecloud. Undoing the ``apt.sources_file`` and ``dnf.repo`` requests
# needs the same two identifiers the install requests used.
REPO_NAME = packagecloud_repo(VARNISH_OVERRIDES["version"])
SOURCES_FILENAME = f"varnishcache_{REPO_NAME}"
GPG_KEY_URL = f"{PACKAGECLOUD_BASE_URL}/{REPO_NAME}/gpgkey"

# ``VarnishVars.config_path``'s default: the tree the role renders
# ``varnish.params``, ``default.vcl`` and ``secret`` into.
CONFIG_PATH = "/etc/varnish"


def undo_varnish(host: Host) -> Generator[OperationRequest]:
    """Hand everything the role installed back, in removal order.

    Service down before anything on disk goes (the unit must exist for
    ``systemctl disable --now``), the vendor repository next so no later
    transaction re-reads a dead channel, then the package and the files no
    package owns, and a final ``daemon_reload`` once the rendered unit
    override is gone. The branches read only ``host.family`` -- static
    inventory data -- so the deploy is as deterministic as the role's own
    body. Each operation gates itself on host state except the final
    ``daemon_reload``, so a host the demo never touched sends only that reload.
    """
    if host.family not in FAMILIES:
        return
    yield op(
        systemd.service,
        name="Stop and disable varnish",
        service="varnish",
        running=False,
        enabled=False,
        sudo=True,
    )
    if host.family == "Ubuntu":
        # present=False on a URL-signed sources_file removes the .sources
        # file and the keyring the URL installed beside it.
        yield op(
            apt.sources_file,
            name="Remove the packagecloud Varnish repository",
            filename=SOURCES_FILENAME,
            signed_by=GPG_KEY_URL,
            present=False,
            sudo=True,
        )
        yield op(
            apt.packages,
            name="Remove varnish",
            packages=("varnish",),
            present=False,
            purge=True,
            sudo=True,
        )
    else:
        # The RedHat repo task ran with gpgcheck off and never imported the
        # key, so removing the .repo file is the whole undo.
        yield op(
            dnf.repo,
            name="Remove the packagecloud Varnish repository",
            src=SOURCES_FILENAME,
            present=False,
            sudo=True,
        )
        yield op(
            dnf.packages,
            name="Remove varnish",
            packages=("varnish",),
            present=False,
            sudo=True,
        )
    # The rendered files the package manager never owns: the unit override,
    # the family's sysvinit fragment (its name is the one constant both
    # families share, the directory is not) and the whole config tree.
    yield op(
        files.file,
        name=f"Remove {UNIT_PATH}",
        path=UNIT_PATH,
        present=False,
        sudo=True,
    )
    yield op(
        files.file,
        name=f"Remove {SYSVINIT_PATHS[host.family]}",
        path=SYSVINIT_PATHS[host.family],
        present=False,
        sudo=True,
    )
    yield op(
        files.directory,
        name=f"Remove {CONFIG_PATH}",
        path=CONFIG_PATH,
        present=False,
        sudo=True,
    )
    yield op(
        systemd.daemon_reload,
        name="Reload systemd after removing the unit override",
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run(entries, undo_varnish)
    print(
        "\n== Undo pass: varnish, repository, unit override, fragment and "
        "config tree removed =="
    )


def is_redhat(host: Host) -> bool:
    """Whether the host belongs to the ``"RedHat"`` family.

    Reads only the static inventory entry (``host.family``), never a fact, so
    the composed prerequisite and the ``when`` guards on its requests take the
    same branch in the prepare and apply phases.
    """
    return host.family == "RedHat"


async def main() -> None:
    # Armed as soon as a validated inventory exists and read by the undo
    # finally below: while it is still ``None`` no host was contacted, so there
    # is nothing to hand back. ``demo_ok`` distinguishes the two ways the
    # program can fail -- see the ``finally``.
    inventory: list[dict] | None = None
    demo_ok = False
    try:
        entries = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(entries)
        inventory = entries
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's varnish role mapping, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        vars_set = resolve_vars(VarnishVars, "varnish", inventory, overrides=VARNISH_OVERRIDES)
        # The prerequisite role's variables: the stock ``/etc/yum.repos.d/
        # epel.repo``, no repo_disable, the version-derived URL and key. Nothing
        # needs overriding -- the RedHat jemalloc dependency only needs the repo.
        epel_vars = resolve_vars(EpelVars, "epel", inventory)

        # One per-host generator embedding both role factories: EPEL first and
        # only on RedHat-family hosts (repo_epel raises elsewhere), so the
        # vendor varnish RPM finds its jemalloc dependency; then the varnish
        # role itself. The scope labels put each role in front of its lines in
        # the wave tree.
        def deploy(host: Host):
            if is_redhat(host):
                yield from scoped("epel", repo_epel(epel_vars))(host)
            yield from scoped("varnish", varnish(vars_set))(host)

        # Dry preview: one wave deep. The run parks on the LinuxDistribution
        # fact barrier (the first item the body yields) and stops, reading no
        # further state and applying nothing. run_waves owns the hosts and
        # closes them.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH -- the release read, the vendor repository and packages (on
        # RedHat followed by the change-gated cache refresh), the rendered
        # sysvinit fragment, unit override, VCL and secret with their
        # metadata, the enabled services, then the checkpoint and the
        # daemon-reload + restart handler it notifies.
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
        # A rejected role variable (pydantic's ValidationError is a ValueError)
        # or the role body's own hard error: the gathered distribution carries no
        # VERSION_CODENAME (Ubuntu) or no numeric major version (RedHat), so the
        # packagecloud repository URL would be built from an empty segment. It is
        # raised at the distribution barrier, before any request is built, so
        # nothing is half-applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- a refused
        # ``apt install varnish``, a failed packagecloud fetch, or a
        # template render or systemctl call that could not run. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C -- and an interrupted pass is exactly when the
        # host is parked mid-install with a dead packagecloud channel that
        # poisons every later apt transaction. Broad ``Exception`` catching,
        # ``demo_ok``-gated re-raise: same contract as the apache example's
        # restore finally -- a stranded install on an otherwise clean run must
        # fail the program, a teardown hiccup on a failed run must not mask it.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"\nERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
