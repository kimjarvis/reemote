# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``gitlab`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.gitlab`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory and validate it up front with ``validate_inventory``, so a
   malformed file fails with an ``InventoryError`` naming the offending entry
   before any host is contacted.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``gitlab`` role mapping (``domain``, ``version``, the optional LDAP/SMTP/
   registry/letsencrypt blocks, ``extra_settings`` ...) is bound under bare
   field names, and a bad value raises before any host is contacted.
3. Build the deploy -- ``gitlab(vars_set)`` is the role's whole task list and
   its handler, one per-host generator -- and drive it with ``run_waves``, the
   barrier-aware driver a role needs. The install probe and the certificate
   ``creates=`` read are ``fact`` barriers, the vendor-script and reconfigure
   runs are ``act`` barriers, and the ``restart gitlab`` notification read is
   a ``checkpoint``, all *inside* the body rather than in a gather-then-run
   split. ``run_waves`` owns the host connections and closes them itself.

Installing and running
----------------------

Needs ``reemote[templates]``: ``templates/gitlab.rb.j2`` renders control-side
through Jinja2, so install the extra first (``pip install "reemote[templates]"``
or, in a checkout, ``uv sync``). The install itself is *heavy* -- the omnibus
package is multiple gigabytes and the first ``gitlab-ctl reconfigure`` runs for
minutes -- and it claims port 80/443 via its bundled nginx, so stop any
existing web server first. Because of that cost the ``__main__`` entrypoint
is parked (see the bottom of this file): the script imports, and the offline
harness drains it, but a direct
``uv run python examples/roles/gitlab.py`` run says so out loud -- it prints
``== Skipped (parked entrypoint): no host contacted ==`` and exits 0, the
eligibility line the example matrix counts as a guard rather than a
verification (issue #120) -- until the commented ``asyncio.run(main())`` is
re-enabled.

The role variable channel
-------------------------

Every knob is the upstream ``gitlab_*`` default with the prefix stripped, in
the inventory entry's ``roles`` mapping -- reemote's ``host_vars`` mechanism::

    [
      {
        "host": "ubuntu",
        "family": "Ubuntu",
        "connection": {"address": "192.168.0.181",
                       "username": "supervisor",
                       "key_path": "~/.ssh/id_ed25519"},
        "roles": {
          "gitlab": {
            "domain": "gitlab.example.com",
            "version": "",
            "git_data_dir": "/srv/gitlab/data/git-data"
          }
        }
      }
    ]

This script passes no call-site ``overrides``, so the role's own defaults
apply: ``domain: gitlab`` derives ``external_url`` ``https://gitlab/``, the
certificate paths ``/etc/gitlab/ssl/gitlab.crt/.key`` and the subject CN;
``create_self_signed_cert`` is on, so the cert is generated; ``version`` is
empty, so the *candidate* installs (pin it with e.g.
``"version": "17.5.1-ce.0"``). With no variables at all the role still
installs and configures GitLab for the default ``gitlab`` host name.

``run_waves`` is a coroutine, so ``main`` is async and driven by
``asyncio.run``. The factory itself is a plain (non-``async``) function, so
``gitlab(vars_set)`` is *called*, not awaited.

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass plans the one
request that precedes the first barrier -- the dependency install -- and
parks on the ``/usr/bin/gitlab-ctl`` probe (``run_waves`` never runs a barrier
in dry mode; the probe's answer decides the rest of the stream), so nothing is
applied. A converged rerun is the honest preview: run the whole program a
second time and every request reports no change -- the probe finds the
binary, the bootstrap marker exists, the certificate is in place, and
``/etc/gitlab/gitlab.rb`` is byte-identical at root:root ``0600``, so the
checkpoint notifies nobody and the handler wave never appears.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families emit nothing at all --
the role's family guard is its body's opening ``if``, so such a host returns
before its first ``yield`` and appears in no wave. Within the two target
families the package tasks dispatch per host: ``apt.packages`` (dependencies
plus ``gnupg2``, with a gated cache refresh) on Ubuntu, a plain
``dnf.packages`` on RedHat, and the control-side vendor script is
``script.deb.sh`` or ``script.rpm.sh`` -- every other stage is shared.

Undoing the demo
----------------

``main`` ends with the same undo ``finally`` the other role examples carry, so a
reader who un-parks the entrypoint gets the teardown the live migration run had to
perform by hand: the runit supervisor ``systemctl disable --now``'d (that one unit
holds GitLab's fifteen child services, so nothing has to be stopped individually),
the spooled repository script and the rendered ``/etc/gitlab/gitlab.rb`` removed,
the ``0700`` ``/etc/gitlab/ssl`` directory the role created -- with the certificate
pair its ``openssl`` command wrote inside it -- then the ``gitlab-ce`` package
itself (``purge=True`` on apt, which is what takes ``/opt/gitlab`` and the unit
file with it) and a ``systemd.daemon_reload`` now that the unit is gone. Every
request but that reload is fact-gated -- the reload keeps the baseline's
unconditional form, and must, because ``run`` materializes the whole plan before
applying any of it -- so a host the demo never installed on sends only the reload,
and hosts outside the two families receive no requests at all.

Three things the pass refuses, in the open. It does not delete
``/var/opt/gitlab`` or ``/var/log/gitlab``: the live migration run did, but an
omnibus node's ``var`` tree holds the repositories and database of whoever's
instance is on the box, which is the elasticsearch example's rule about data
directories and the reason the removal stays an operator's decision. It does not
remove the vendor repository either: ``script.deb.sh``/``script.rpm.sh`` choose
that file's name (and import the signing key) upstream of anything this role
states, so the pass has no name to hand back that could not be wrong -- and a
leftover ``gitlab_gitlab-ce`` source is inert once the package is gone. And the
role's dependency list (``openssh-server``, ``postfix``, ``curl``, ``openssl``,
``tzdata``, plus ``gnupg2`` on Debian) stays, on the kubernetes precedent that a
demo does not unmake a shared host's stock tooling.
"""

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
    systemd,
    validate_inventory,
)
from reemote.roles import GitlabVars, gitlab
from reemote.roles.gitlab import (
    CONFIG_PATH,
    REPO_SCRIPT_SPOOL,
    SSL_DIR,
    TARGET_FAMILIES,
)

#: The unit the omnibus postinst installs and enables -- the runit supervisor
#: every GitLab service runs under, so taking it down and off boot is the whole
#: service stop. The name is not a role variable: the role only ever runs
#: ``gitlab-ctl``, which is why the docs page's live run had to reach for it.
RUNSVDIR_SERVICE = "gitlab-runsvdir"

# The variables the undo runs on: the model defaults, which are what the demo
# resolved -- no call-site overrides, and no ``gitlab`` mapping in the shipped
# inventory. Only the edition (the package name) and the certificate directory
# are read from it, both of which the pass has to name.
_UNDO_VARS = GitlabVars()


def undo_gitlab(host: Host) -> Generator[OperationRequest]:
    """Hand GitLab back: supervisor off, its files gone, package purged.

    Unit first so no service is writing while its files and its package go, the
    reload last because the unit file is package-owned and only the purge removes
    it. The branches read only ``host.family`` -- static inventory data -- so the
    pass is one barrier-free wave. Only the reload is unconditional, and
    deliberately: a ``unit=`` gate would be read against the pre-purge state,
    because ``run`` plans the whole deploy before it sends anything.
    """
    if host.family not in TARGET_FAMILIES:
        return
    yield op(
        systemd.service,
        name="Stop and disable the GitLab runit supervisor",
        service=RUNSVDIR_SERVICE,
        running=False,
        enabled=False,
        sudo=True,
    )
    yield op(
        files.file,
        name=f"Remove {REPO_SCRIPT_SPOOL}",
        path=REPO_SCRIPT_SPOOL,
        present=False,
        sudo=True,
    )
    yield op(
        files.file,
        name=f"Remove {CONFIG_PATH}",
        path=CONFIG_PATH,
        present=False,
        sudo=True,
    )
    if _UNDO_VARS.create_self_signed_cert:
        yield op(
            files.directory,
            name=f"Remove {SSL_DIR}",
            path=SSL_DIR,
            present=False,
            sudo=True,
        )
    # The bare edition, not the role's ``package_pin``: a version suffix is an
    # install spelling, and with ``version: ""`` -- what this demo resolves -- the
    # two agree anyway.
    if host.family == "Ubuntu":
        yield op(
            apt.packages,
            name="Remove the GitLab package",
            packages=(_UNDO_VARS.edition,),
            present=False,
            purge=True,
            sudo=True,
        )
    else:
        yield op(
            dnf.packages,
            name="Remove the GitLab package",
            packages=(_UNDO_VARS.edition,),
            present=False,
            sudo=True,
        )
    yield op(
        systemd.daemon_reload,
        name="Reload systemd after the runit unit goes",
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run(entries, undo_gitlab)
    print(
        "\n== Undo pass: GitLab stopped, its config and certificate removed, "
        "the package purged =="
    )


async def main() -> None:
    # Armed as soon as a validated inventory exists and read by the undo finally
    # below: while it is still ``None`` no host was contacted, so there is nothing
    # to hand back. ``demo_ok`` distinguishes the two ways the program can fail --
    # see the ``finally``.
    inventory: list[dict] | None = None
    demo_ok = False
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's gitlab role mapping over the model defaults. A rejected
        # value raises here -- a pydantic ValidationError, which is a ValueError
        # -- not mid-play, where Ansible would fail on the first template read.
        vars_set = resolve_vars(GitlabVars, "gitlab", inventory)
        # The role's whole task list and handler: one per-host generator,
        # barriers and all. A plain (non-async) factory, so it is called, not
        # awaited.
        deploy = gitlab(vars_set)

        # Dry preview: the dependency install is planned, then the run parks
        # on the install-probe barrier -- whether the repo and package tasks
        # join the stream depends on the host, so nothing past the probe is
        # planned and nothing is applied. run_waves owns the hosts and closes
        # them.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, parked at the install probe) ==")
        print(report.tree())

        # Real run: the dependency install and the probe, the vendor repo
        # (script + bash run) and the gitlab-ce package when absent, the
        # first-run reconfigure, the optional self-signed certificate, the
        # rendered gitlab.rb plus its metadata companion, the checkpoint --
        # and on a changed config, ``gitlab-ctl reconfigure`` again.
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
        # A rejected role variable: pydantic's ValidationError is a ValueError,
        # raised by resolve_vars before any host is contacted. An empty domain
        # or edition -- which feed the derived paths and the repo URL -- lands
        # here too, not in the render.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error naming
        # the host and the failing command -- which includes the repository
        # script and the openssl certificate command, whose non-zero exits the
        # role raises itself (the first-run reconfigure stays tolerated, as in
        # the role). Print that message -- no traceback -- and exit non-zero so
        # the failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between two
        # waves by Ctrl-C -- and an interrupted omnibus install is exactly the
        # half-configured instance the docs page's live run had to clean up by
        # hand. Broad ``Exception`` catching, ``demo_ok``-gated re-raise: same
        # contract as the apache example's restore finally. With the entrypoint
        # parked below, this is the teardown a reader who un-parks it gets.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"\nERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    # The live deploy is deliberately parked: the multi-gigabyte omnibus
    # install and the first ``gitlab-ctl reconfigure`` take too long to run
    # interactively (the better part of an hour on the demo host). A silent
    # exit here would read to a sweep as a verified pass on every host, so
    # the parked run names itself the way a when guard does -- a skip line,
    # not a tick (issue #120). For a deliberate manual run, uncomment:
    #     import asyncio
    #     asyncio.run(main())
    print("\n== Skipped (parked entrypoint): no host contacted ==")
