# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``solr`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.solr`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``solr`` role mapping (``version``, ``user``, ``port``, the two heap sizes,
   ``cores`` and the rest of the :class:`~reemote.roles.solr.SolrVars` field
   surface) is bound under the bare field names, the call-site
   ``SOLR_OVERRIDES`` below wins over them, and a bad value raises before any
   host is contacted.
3. Build the deploy -- the role's whole task list and its one handler, one
   per-host generator -- composed behind the Java prerequisite (see below), and
   drive it with ``run_waves``, the
   barrier-aware driver a role needs: the ``FileExists`` read that gates the
   whole install branch and the ``checkpoint("configure done")`` that selects
   the ``restart solr`` hosts sit *inside* the body, not in a separate
   gather-then-run split. ``run_waves`` owns the host connections and closes
   them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines. The release tarball is fetched *control-side* twice on a fresh host
(the download and the URL-sourced extraction -- see deviations D2/D3 on the
role page), so the apply pass transfers a few hundred megabytes before the
target's own ``install_solr_service.sh`` takes over.

Prerequisite
------------

Solr needs a Java runtime on the target: the upstream README's
``geerlingguy.java`` requirement. Rather than asking the operator to install a
JDK out of band, this example composes the shipped :func:`~reemote.roles.java.java`
role as the leading stage of the same deploy --
``yield from scoped("java", java(java_vars))(host)`` -- which reads the
distribution barrier, picks the family/major-version OpenJDK package and
installs it with apt or dnf. Both roles guard on the same two families, so the
composed stage simply emits nothing on a host the example skips (the Alpine
entry), and no ``when`` guard is needed. The default :class:`~reemote.roles.java.JavaVars`
are used as-is; ``JAVA_HOME`` is not exported, since the installer finds the JVM
through the distro package's own path.

The RedHat hosts need one more thing the role never asks for: the vendor's
``install_solr_service.sh`` installs a SysV script at ``/etc/init.d/solr``, which
systemd's sysv generator turns into ``solr.service`` -- run in the ``init_t``
domain, where the stock policy denies ``init_t`` the ``execute`` of
``su_exec_t``. The script's own ``su - solr -c ...`` line then dies with
``/usr/bin/su: Permission denied`` and the unit fails at status 126. Ubuntu
(AppArmor, no such label) is unaffected. So the example exempts the domain the
way the shipped :func:`~reemote.selinux.permissive_domain` operation documents,
ahead of both roles and gated on ``is_redhat``:

* ``dnf.packages`` installs ``policycoreutils-python-utils``, the EL8/EL9 package
  that ships ``/usr/sbin/semanage``;
* ``selinux.permissive_domain`` writes the ``semanage permissive -a init_t``
  exemption that lets the script (and every other SysV unit) run.

One caveat the run shows: the operation's ``PermissiveDomains`` read is the
unprivileged ``semanage permissive -l``, which on these hosts exits 1 with
``ValueError: SELinux policy is not managed or store cannot be accessed``, so the
request cannot see an exemption it already made and plans
``semanage permissive -a`` on every pass. The command itself is a no-op once the
domain is exempt, so the wave is idempotent in effect while reporting a change.

Installing and running
----------------------

No extra is needed beyond the library itself -- the role renders no templates;
the config file is managed by line-level transforms::

    pip install reemote

Run it with::

    uv run python examples/roles/solr.py

The call-site overrides channel
-------------------------------

``SOLR_OVERRIDES`` lowers the two heap sizes to ``128M``/``256M``, so the
demonstration leaves ``/etc/default/solr.in.sh`` visibly different from what the
install script wrote -- which is what gives the first apply a config change and a
demonstrable ``restart solr`` handler through
the checkpoint. Overrides and the inventory mapping both use the model's bare
field names -- there is no key prefix anywhere -- and the overrides win over
the inventory's ``solr`` role mapping for every host. Everything else stays
default: version ``9.11.0`` from the Apache archive, the ``solr`` user and
group created under workspace ``/root``, installed to ``/opt/solr`` with home
``/var/solr``, started and enabled on port ``8983``, core ``collection1``.

``run_waves`` is a coroutine, so ``main`` is async and driven by
``asyncio.run``. The factory itself is a plain (non-``async``) function -- the
role's barriers (the distribution and ``FileExists`` facts, the script and
probe acts, the checkpoint) are all built inside the body -- so ``solr(vars_set)``
is *called*, not awaited.

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep:
the two SELinux requests are planned (the rest of the inventory skips them
through the ``when`` guard), and then the composed ``java`` role opens the
``LinuxDistribution`` read its package table needs, so the run parks there
(``barrier: distribution -> unknown until run``) before the account wave Solr
itself leads with, and nothing is applied. Convergence is what the offline pytest
suite pins: on a rerun against
a converged host the ``FileExists`` gate reads the installer's ``bin/solr`` and
the whole download/extract/script branch is never emitted, the config
transforms are byte-identical fixes, the service is running and enabled, and
the notification set is empty so the restart handler never appears. (The core
probe and create chain ride every pass -- the same ``when:`` the Ansible loop
used -- and an ``act`` never logs a change.)

Hosts whose family is neither ``"Ubuntu"`` nor ``"RedHat"`` emit nothing at all
-- the role's family guard is its body's opening ``if``, so such a host returns
before its first ``yield`` and appears in no wave; with this repo's own
``inventory.json``, the ``alpine`` entry is the one skipped host. The upstream
role's ``meta/main.yml`` ships no Alpine support either, so that silence is the
migration's family parity, not a scope cut.

Sharing the demo host
---------------------

The ``ubuntu`` demo host also runs the other role examples. Besides the JDK
package the composed prerequisite installs, this role leaves a
``solr`` user, ``/opt/solr``, ``/var/solr``, ``/etc/default/solr.in.sh`` and a
running ``solr.service`` behind, which no other role reads. On the RedHat hosts
the example also leaves ``init_t`` in ``semanage permissive -l``'s customized
list. To undo a real run::

    ssh <user>@<ubuntu-host> 'sudo systemctl disable --now solr; sudo rm -rf /opt/solr /var/solr /etc/default/solr.in.sh /root/solr-*; sudo userdel -r solr; sudo groupdel solr'
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    op,
    resolve_vars,
    run_waves,
    scoped,
    validate_inventory,
)
from reemote.modules import dnf, selinux
from reemote.roles import JavaVars, SolrVars, java, solr

#: The EL8/EL9 package that ships ``/usr/sbin/semanage``, which the exemption
#: below needs. EL6/EL7 called it ``policycoreutils-python``.
SEMANAGE_PACKAGE = "policycoreutils-python-utils"

#: The domain systemd runs the generated ``solr.service`` in: the SysV script's
#: ``su - solr -c ...`` is what the stock policy refuses there.
SYSV_DOMAIN = "init_t"


def is_redhat(host: Host) -> bool:
    """Whether the host belongs to the ``"RedHat"`` family.

    Reads only the static inventory entry (``host.family``), never a fact, so the
    two prerequisite requests take the same branch in the plan and the apply
    phase. SELinux is what makes the SysV service unit fail, and only these hosts
    run it.
    """
    return host.family == "RedHat"


# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# They use the model's bare field names (``xmx``) -- the same names the
# inventory's ``solr`` role mapping uses -- and win over it for every host.
# Lowering the two heaps keeps the demo light on the shared host, and is what
# makes the first apply a visible config change on a host whose ``SOLR_JAVA_MEM``
# line still carries the installer's own defaults -- which gives the checkpoint a
# notified host and the handler a restart to run.
SOLR_OVERRIDES: dict[str, object] = {
    "xms": "128M",
    "xmx": "256M",
}


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's solr role mapping, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        vars_set = resolve_vars(SolrVars, "solr", inventory, overrides=SOLR_OVERRIDES)
        # The prerequisite role's variables: the distribution's default OpenJDK,
        # no JAVA_HOME profile. Nothing needs overriding -- Solr only needs a
        # JVM on the target.
        java_vars = resolve_vars(JavaVars, "java", inventory)

        # One per-host generator that embeds both role factories behind the two
        # SELinux prerequisite requests: the Java runtime first (both roles guard
        # on the same two families, so a host neither supports emits nothing),
        # then the role's whole task list and handler, barriers and all. The scope
        # labels put the role in front of each line of the wave tree. A plain
        # (non-async) factory per role, so each is called, not awaited.
        def deploy(host: Host):
            yield op(
                dnf.packages,
                name="Install the SELinux policy administration tool",
                packages=(SEMANAGE_PACKAGE,),
                sudo=True,
                when=is_redhat,
            )
            yield op(
                selinux.permissive_domain,
                name="Let the SysV solr service script run",
                domain=SYSV_DOMAIN,
                sudo=True,
                when=is_redhat,
            )
            yield from scoped("java", java(java_vars))(host)
            yield from scoped("solr", solr(vars_set))(host)

        # Dry preview: one wave deep. The two SELinux requests are planned on the
        # RedHat hosts and skipped on the others, then the composed java role
        # opens with the fact(LinuxDistribution) read its JDK package table
        # dispatches on, so the run parks there -- before Solr's own account
        # requests -- and applies nothing. run_waves owns the hosts
        # it materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH -- the semanage package and the init_t exemption, then the JDK
        # package wave, then accounts, the package wave its
        # FileExists gate decides, the fetch/script wave (fresh hosts only), the
        # service and configure wave, the checkpoint-fed restart, the core loop,
        # and the trim tail.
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
        # A rejected role variable (pydantic's ValidationError is a ValueError)
        # or a typoed role-mapping key (RoleVarsError): a non-dotted version, a
        # major below 5, a port out of range. Both are raised while the
        # inventory is resolved, so no host was contacted.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- including the
        # errors the role raises from its own barrier results: a failing
        # install script, an unreachable core probe, a failed create chain.
        # Print that message -- no traceback -- and exit non-zero so the
        # failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
