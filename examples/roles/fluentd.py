# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``fluentd`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.fluentd`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``fluentd`` role mapping (``version``, ``package_state``, ``service_name``,
   ``service_state``, ``service_enabled``, ``plugins`` and the three
   ``conf_*`` blocks -- the fields of
   :class:`~reemote.roles.fluentd.FluentdVars`) is bound under the bare field
   names, the call-site ``FLUENTD_OVERRIDES`` below wins over them, and a bad
   value raises before any host is contacted.
3. Build the deploy -- ``fluentd(vars_set)`` is the role's whole task list and
   its handler, one per-host generator -- and drive it with ``run_waves``, the
   barrier-aware driver a role needs. The role yields a leading family barrier
   (the Ubuntu ``fact(LinuxDistribution)`` codename read, the RedHat
   ``control(files.fetch_url)`` key fetch), a ``fact(files.FileExists,
   fluent-gem)`` gate after the package, and the ``checkpoint("configure done")``
   that selects the ``restart td-agent`` hosts -- all *inside* the body, not in a
   gather-then-run split. ``run_waves`` owns the host connections and closes them
   itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines. The td-agent signing key is fetched *control-side* (the controller
needs egress to ``packages.treasuredata.com``; on Ubuntu the fetch happens inside
``apt.sources_file``'s URL ``signed_by``, on RedHat through the leading
``control(files.fetch_url)``), and the Treasure Data repository brings in the
``td-agent`` package, so the apply pass transfers a package tree on a fresh host.

Installing and running
----------------------

The role renders ``td-agent.conf.j2`` with Jinja2, which reemote does not ship:
install the ``reemote[templates]`` extra (or run inside this repo, whose ``dev``
group declares jinja2). Run it with::

    uv run python examples/roles/fluentd.py

The call-site ``overrides`` channel
-----------------------------------

``FLUENTD_OVERRIDES`` pins the default ``fluent-plugin-elasticsearch`` gem to a
version and adds a second plugin, so the demonstration exercises the whole
``gem.packages`` loop behind the ``fluent-gem`` gate -- not just the package
install and the rendered config. The rendered ``td-agent.conf`` differs from the
packaged default anyway (the role writes the full block set from
``defaults/main.yml``), so the first apply demonstrably writes the file and
demonstrably restarts the service through the checkpoint -> handler wave.
Overrides and the inventory mapping both use the model's bare field names --
there is no key prefix anywhere. Precedence is model defaults < inventory role
mapping < these overrides. Apart from ``version`` below, everything else stays
at upstream's ``defaults/main.yml``: the td-agent package and service, started
and enabled at boot.

``version`` is overridden to ``5`` for one practical reason: Treasure Data only
publishes an Ubuntu 24.04 (noble) apt channel for td-agent v5 -- the v3 and v4
channels upstream defaults to 404 on ``dists/noble/Release``, so the default
role fails ``apt-get update`` (exit 100) on a 24.04 host exactly as the Ansible
role would. The role keeps upstream's default verbatim; the example overrides
the exposed variable, the same way the haproxy example pins
``backend_httpchk``.

The stream and the ``fluent-gem`` gate
--------------------------------------

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.
The factory itself is a plain (non-``async``) function, so ``fluentd(vars_set)``
is *called*, not awaited.

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep,
and on this role the family's *leading* barrier is that first wave: Ubuntu stops
at ``barrier: LinuxDistribution -> unknown until run``, RedHat at
``barrier: fetch_url -> unknown until run``. Because the repository URL (Ubuntu)
and the ``dnf.key`` stream (RedHat) are built from that read, the setup wave the
barrier feeds is deliberately not faked -- nothing is applied and nothing beyond
the barrier is planned.

The real apply runs four waves on either family: the family's read closes wave
0; the dependency/key/repository and the ``td-agent`` package run in wave 1,
which the ``fact(files.FileExists, fluent-gem)`` barrier closes; the rendered
config, its metadata companion, the per-plugin ``gem.packages`` requests and the
started/enabled service run in wave 2 up to ``checkpoint("configure done")``; and
the ``restart td-agent`` handler is wave 3 on the notified hosts. That barrier is
the role's live-safety gate: a ``dry``/plan pass materializes *every* request of
a wave -- running each ``gem.packages`` ``fluent-gem list`` probe -- before
applying any of them, so without it the probe would hit ``command not found`` on
a host that does not yet have td-agent installed. td-agent ships the binary, so a
healthy first install reads ``yes`` and the config/plugin/service tail runs in the
same invocation; if a prior invocation's package install has not landed yet, the
tail simply defers to the next run rather than crashing (the ``ruby`` role's
``GEM_BIN`` barrier, the live double-run converges).

Convergence is what the offline pytest suite pins: on a rerun against a converged
host every request reports no change -- the dependencies and package are
installed, the key and repository line are in place (so the change-gated
``apt-get update`` never re-runs), the config is byte-identical with root:root
``0644`` metadata, each gem is present at its requested version, the service is
running and enabled -- the notification set is empty, the handler wave never
appears, and the stream is three waves rather than four.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families emit nothing at all --
the role's family guard is its body's opening ``if``, so such a host (there is no
Alpine branch in the Ansible role) returns before its first ``yield`` and appears
in no wave.

Sharing the demo host
---------------------

The ``ubuntu`` demo host has Fluentd's forward input listening on TCP ``24224``
once ``td-agent`` starts; nothing else on the host uses that port, so a live run
leaves the service running and enabled. After a real run ``td-agent`` is
installed, ``/etc/td-agent/td-agent.conf`` holds the rendered file, and the
plugin gems live under td-agent's bundled ``fluent-gem``. To undo a real run::

    ssh <user>@<ubuntu-host> 'sudo systemctl disable --now td-agent'
    ssh <user>@<ubuntu-host> 'sudo apt-get purge --auto-remove -y td-agent'
    ssh <user>@<ubuntu-host> 'sudo rm -f /etc/apt/sources.list.d/td-agent.sources /etc/apt/keyrings/td-agent.asc /etc/td-agent/td-agent.conf'

The RedHat hosts take the same steps under ``dnf``, minus the purge -- the
package's own files stay unless ``dnf remove`` is run -- and the key lives in the
rpm keyring rather than a keyring file::

    ssh <user>@<redhat-host> 'sudo systemctl disable --now td-agent'
    ssh <user>@<redhat-host> 'sudo dnf remove -y td-agent'
    ssh <user>@<redhat-host> 'sudo rm -f /etc/yum.repos.d/treasuredata.repo /etc/td-agent/td-agent.conf'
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
from reemote.roles import FluentdVars, fluentd

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# They use the model's bare field names (``plugins``) -- the same names the
# inventory's ``fluentd`` role mapping uses -- and win over it for every host.
# Pinning the default plugin and adding a second one drives two ``gem.packages``
# requests through the ``fluent-gem`` gate (one with a version pin, which
# ``gem.packages`` spells ``fluent-plugin-systemd:<version>``), so the
# demonstration covers the plugin loop and not just the package/config install.
# ``version=5`` because only the v5 channel publishes an Ubuntu 24.04 (noble)
# Release file -- upstream's default v3 (and v4) fail ``apt-get update`` on a
# noble host, exactly as the Ansible role does; the role keeps the verbatim
# default, the example overrides the variable. ``resolve_vars`` validates each
# mapping into a frozen ``Plugin``, so the tuple stays hashable through the
# deploy body.
FLUENTD_OVERRIDES = {
    "version": 5,
    "plugins": [
        {"name": "fluent-plugin-elasticsearch", "version": "5.4.3"},
        {"name": "fluent-plugin-systemd"},
    ],
}


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's fluentd role mapping, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        vars_set = resolve_vars(
            FluentdVars, "fluentd", inventory, overrides=FLUENTD_OVERRIDES
        )
        # The role's whole task list and handler: one per-host generator,
        # barriers and all. A plain (non-async) factory, so it is called, not
        # awaited.
        deploy = fluentd(vars_set)

        # Dry preview: one wave deep. The family's leading barrier is that wave,
        # so the run parks on it -- LinuxDistribution on Ubuntu, the key fetch on
        # RedHat -- reading nothing and applying nothing. The setup/config waves
        # it feeds are deliberately not faked. run_waves owns the hosts it
        # materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, parked at the leading barrier) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts over
        # SSH -- the family read, then dependencies/key/repo/package gated by the
        # fluent-gem existence barrier, then the config/plugins/service tail up to
        # the checkpoint, then the restart handler on the hosts whose config
        # actually changed.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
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
        # A rejected role variable (pydantic's ValidationError, or a
        # RoleVarsError for an unknown key in the fluentd mapping, is a
        # ValueError), or the body's own hard error: an Ubuntu host whose facts
        # carry no distribution id or release codename raises before the
        # repository request is built. An ImportError here would mean the
        # reemote[templates] extra is missing -- the config render happens when
        # the first wave is built.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- a refused
        # ``apt-get install td-agent``, a failed ``fluent-gem install`` of a
        # plugin, or a key/rpm operation that could not run. Print that message
        # -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
