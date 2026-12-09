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
or, in a checkout, ``uv sync``). The install itself is *heavy* -- the
omnibus package is over a gigabyte and the first ``gitlab-ctl reconfigure``
runs for minutes -- and it claims port 80/443 via its bundled nginx, so
stop any existing web server first. A live
``uv run python examples/roles/gitlab.py`` costs the better part of an hour
on a lane host, which is what the release gate below is scoped to.

The release lane
----------------

The role's ``version`` default is empty: install the *candidate*. On a current
host that is GitLab 19.x, and its omnibus refuses the configuration the
bundled upstream template renders -- task 13's ``git_data_dirs`` line was
deprecated in 17.8 and removed in 18.0 -- so ``gitlab-ctl reconfigure``
aborts with ``Removed configurations found in gitlab.rb. Aborting
reconfigure.`` The role tolerates that failure (its first-run reconfigure is
``failed_when: false``, as upstream's is) and its handler reports it without
failing, so an unpinned run prints a complete wave tree, exits 0 and has
configured nothing: a matrix tick that verifies nothing, which is why the
entrypoint was parked in the first place (issue #120).

Un-parking it therefore comes with a gate rather than a caveat.
:func:`select_pinned_lanes` reads each target host's release first and
installs the last 17.x release that vendor repository publishes --
:data:`GITLAB_LANES`, measured against ``packages.gitlab.com``, and installed by
the live pass recorded on the docs page. Each lane names the build the
way its own package manager does (``17.11.7-ce.0`` for apt,
``17.11.7-ce.0.el9`` for dnf). A release with no 17.x (Ubuntu 26.04
``resolute``, Enterprise Linux 10) is dropped from the run
with a skip line instead of being installed unpinned, and the inventory the
undo ``finally`` reads is armed from the gate's output, so a dropped host is
contacted by neither pass. Every host that does run is one whose install the
role's own template can reconfigure.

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
``create_self_signed_cert`` is on, so the cert is generated. The one value
it does set is ``version``, and it sets it *per host* -- rewriting each
entry's ``gitlab`` role mapping, the channel ``resolve_vars`` binds from
and call-site ``overrides`` would shadow. A ``version`` an entry already
states is kept rather than overwritten, so a reader's own pin still reaches
the install; only an empty one takes the lane's. With no variables at all
the role still installs and configures GitLab for the default ``gitlab``
host name.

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

``main`` ends with the same undo ``finally`` the other role examples carry, so
the live run gets the teardown the live migration run had to
perform by hand: the runit supervisor ``systemctl disable --now``'d (that one unit
holds GitLab's fifteen child services, so nothing has to be stopped individually),
the spooled repository script and the rendered ``/etc/gitlab/gitlab.rb`` removed,
the ``0700`` ``/etc/gitlab/ssl`` directory the role created -- with the certificate
pair its ``openssl`` command wrote inside it -- then the ``gitlab-ce`` package
itself (``purge=True`` on apt, which removes what the package owns and none
of the state the omnibus generated around it) and a ``systemd.daemon_reload``
once the removals are done. A purge is the floor of this teardown, not a
factory reset: after the live pass both hosts still held the generated
``/etc/gitlab`` files (``gitlab-secrets.json``, ``initial_root_password``,
``trusted-certs``), an ``/opt/gitlab`` cookbook tree, the ``gitlab-runsvdir``
unit file and the five omnibus accounts -- none of them package-owned -- and
those were cleared by hand afterwards. Every request but that reload is
fact-gated -- the reload keeps the baseline's unconditional form, and must,
because ``run`` materializes the whole plan before applying any of it -- so a
host the demo never installed on sends only the reload, and hosts outside the
two families receive no requests at all.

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
    gather_fact,
    op,
    resolve_vars,
    run,
    run_waves,
    server,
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

# The variables the undo runs on: the model defaults. The demo sets no
# call-site overrides and the shipped inventory carries no ``gitlab``
# mapping, so the one role variable the release gate moves is ``version``
# -- and the undo reads just the edition (the package name) and the
# certificate directory, neither of which a pin changes.
_UNDO_VARS = GitlabVars()


#: The GitLab release this example installs, keyed by the target release it
#: is installed on, measured against the ``packages.gitlab.com`` indexes in
#: December 2026: ``ubuntu/dists/jammy`` and ``ubuntu/dists/noble`` both end
#: their 17.x run on ``17.11.7-ce.0``, the ``el/9`` index ends on the same
#: release, and neither ``ubuntu/dists/resolute`` (its oldest build is
#: 19.3.0-ce.0) nor ``el/10`` (18.6.0-ce.0.el10) publishes a 17.x at all.
#: 17.11.7 is the newest release whose omnibus still accepts ``git_data_dirs``,
#: the line the bundled upstream template renders, so it is the version
#: :func:`select_pinned_lanes` pins and the one the 2026-12-09 live pass
#: installed on both of its lane hosts.
#:
#: Each value is spelled the way its own family names the build, since the pin
#: rides the role's ``package_pin`` straight into that family's package
#: operation. apt pins the deb version, ``gitlab-ce=17.11.7-ce.0``. dnf has no
#: ``=`` form, so ``dnf.packages`` renders the NEVRA spec
#: ``gitlab-ce-17.11.7-ce.0`` -- and the vendor ships the el9 build with the
#: dist tag in its release field, so that spec matches nothing and dnf answers
#: ``Unable to find a match``. The RedHat lane therefore names the full
#: ``17.11.7-ce.0.el9``, which is also what the ``DnfPackages`` fact reports
#: for an installed omnibus (rpm's ``VERSION-RELEASE``), so a rerun converges
#: instead of reinstalling.
GITLAB_LANES: dict[tuple[str, str], str] = {
    ("Ubuntu", "jammy"): "17.11.7-ce.0",
    ("Ubuntu", "noble"): "17.11.7-ce.0",
    ("RedHat", "9"): "17.11.7-ce.0.el9",
}


def release_key(family: str, info: dict[str, Any]) -> str | None:
    """The :data:`GITLAB_LANES` key for one host's distribution read."""
    if family == "Ubuntu":
        release_meta = info.get("release_meta") or {}
        return (release_meta.get("VERSION_CODENAME") or "").strip() or None
    try:
        return str(int(info.get("major")))
    except (TypeError, ValueError):
        return None


async def select_pinned_lanes(
    entries: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[tuple[str, str, str]], list[tuple[str, str]]]:
    """Inventory copies with a per-host pin, plus what runs and what does not.

    Returns ``(armed, pinned, skipped)``. ``armed`` holds a copy of every
    entry the deploy may contact: an Ubuntu or RedHat host whose release
    :data:`GITLAB_LANES` has a pin for arrives with that version written
    into its ``gitlab`` role mapping -- the per-host channel ``resolve_vars``
    binds from, which call-site ``overrides`` would shadow -- unless the entry
    already states a ``version``, which is kept. A target-family host with no
    lane (a release that publishes only 18.x and 19.x, or a release the read
    could not name) is *dropped*, and named in ``skipped`` with the release
    label ``main`` prints, so the unpinned install that cannot be
    reconfigured never happens and the undo pass is never handed a host the
    gate refused. Entries of another family pass through untouched -- the
    role's family guard ignores them. ``pinned`` triples each armed
    target-family host's name with its release label and effective version.
    The hosts this read builds are closed here: the deploy runs its own
    passes afterwards, and a pre-run fact read must not leave an idle SSH
    session behind."""
    target = [entry for entry in entries if entry.get("family") in TARGET_FAMILIES]
    hosts = [Host.from_inventory(entry) for entry in target]
    try:
        distros = await gather_fact(hosts, server.LinuxDistribution)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    armed: list[dict[str, Any]] = []
    pinned: list[tuple[str, str, str]] = []
    skipped: list[tuple[str, str]] = []
    for entry in entries:
        family = entry.get("family")
        if family not in TARGET_FAMILIES:
            armed.append(entry)
            continue
        info = distros.get(entry["host"]) or {}
        key = release_key(family, info)
        name = info.get("name") or family
        major = info.get("major")
        label = f"{name} {major}" if major else name
        version = GITLAB_LANES.get((family, key)) if key else None
        if version is None:
            skipped.append((entry["host"], label))
            continue
        roles = dict(entry.get("roles") or {})
        mapping = dict(roles.get("gitlab") or {})
        mapping["version"] = mapping.get("version") or version
        roles["gitlab"] = mapping
        armed.append({**entry, "roles": roles})
        pinned.append((entry["host"], label, mapping["version"]))
    return armed, pinned, skipped


def undo_gitlab(host: Host) -> Generator[OperationRequest]:
    """Hand GitLab back: supervisor off, its files gone, package purged.

    Unit first so no service is writing while its files and its package go, the
    reload last so it is the one request that runs after every removal it might
    have to notice. The branches read only ``host.family`` -- static inventory
    data -- so the pass is one barrier-free wave. Only the reload is
    unconditional, and deliberately: a ``unit=`` gate would be read against the
    pre-purge state, because ``run`` plans the whole deploy before it sends
    anything.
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
    # install spelling, and both package operations match on the name
    # whatever version the lane pinned.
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
        entries = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(entries)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in entries))

        # The release gate (issue #120): every host is pinned to the last
        # GitLab 17.x release its vendor repository publishes, and a release
        # with no 17.x is dropped here rather than installed unpinned.
        # ``inventory`` is armed from the gate's output, and only once the
        # run is committed to, so the undo finally below is never handed a
        # host the gate refused.
        armed, pinned, skipped = await select_pinned_lanes(entries)
        if skipped:
            print("\n== Skipped: no GitLab 17.x release for this host ==")
            for host_name, release in skipped:
                print(f"{host_name}: {release}")
        if not pinned:
            print("\n== Skipped (no pin lane): no host contacted ==")
            return
        inventory = armed
        print("\n== Pin lane: the last GitLab 17.x release per host ==")
        for host_name, release, version in pinned:
            print(f"{host_name}: {release} -> {version}")

        # Resolve the role's variables before any host is contacted: the
        # inventory's gitlab role mapping -- annotated with each host's pin
        # by the gate above -- over the model defaults. A rejected value
        # raises here -- a pydantic ValidationError, which is a ValueError --
        # not mid-play, where Ansible would fail on the first template read.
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
        # contract as the apache example's restore finally. The release gate
        # armed ``inventory`` above, so this runs over exactly the hosts the
        # deploy was allowed to install -- and over none of the ones it dropped.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"\nERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    # Live, and scoped by the release gate rather than parked: a host whose
    # release publishes no GitLab 17.x is skipped before anything is
    # contacted, so what runs is one omnibus install per lane host (issue #120).
    asyncio.run(main())
