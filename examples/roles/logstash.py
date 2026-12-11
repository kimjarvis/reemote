# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``logstash`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.logstash`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``logstash`` role mapping (``version``, ``package``, ``listen_port_beats``,
   ``elasticsearch_hosts``, ``install_plugins``, the two ``ssl_*_file`` paths
   and the rest of the :class:`~reemote.roles.logstash.LogstashVars` fields) is
   bound under the bare field names, the call-site ``LOGSTASH_OVERRIDES`` below
   wins over them, and a bad value raises before any host is contacted.
3. Build the deploy -- ``logstash(vars_set)`` is the role's whole task list and
   its handler, one per-host generator -- and drive it with ``run_waves``, the
   barrier-aware driver a role needs: the ``checkpoint("configure done")`` that
   reads the config changes and selects the ``restart logstash`` hosts, and the
   two ``logstash-plugin`` ``act`` barriers that read which plugins are
   installed, sit *inside* the body, not in a separate gather-then-run split.
   ``run_waves`` owns the host connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines. The Elasticsearch signing key is fetched *control-side* on both
families -- inside ``files.download`` on Ubuntu, as the ``RedHat`` stream's
leading ``control`` barrier on RedHat, where it closes an empty wave 0 -- and
the Elastic repository (apt on Ubuntu, ``dnf.repo`` on RedHat) brings in the
``logstash`` package, so the apply pass transfers a few hundred megabytes on a
fresh host. The two ``logstash-plugin`` commands then run on the target: the
``list`` read every pass, and one ``install`` per plugin the read does not
report. Logstash itself needs a Java runtime on the target -- the README's
``geerlingguy.java`` prerequisite; compose the shipped ``java`` role or install
a JDK before running this. The rendered output config also points at
Elasticsearch (this repo's own ``elasticsearch`` role ships it); the role only
writes the config, so the pipeline needs the output host reachable -- and an
unreachable output never drains, which matters because the packaged unit sets
``TimeoutStopSec=infinity`` and a plain ``systemctl stop`` of such a unit
waits forever (issue #118). The preflight and undo passes below bound it.

Installing and running
----------------------

The role renders the beats/syslog/output templates with Jinja2, which reemote
does not ship: install the ``reemote[templates]`` extra (or run inside this
repo, whose ``dev`` group declares jinja2). Run it with::

    uv run python examples/roles/logstash.py

The call-site overrides channel
-------------------------------

``LOGSTASH_OVERRIDES`` moves the ``beats`` input off its default ``5044`` and
points the output at two Elasticsearch nodes instead of the single
``localhost:9200``, so the demonstration writes both config files visibly
different from the role's defaults -- which is what gives the
``restart logstash`` handler something to fire on through the checkpoint.
Overrides and the inventory mapping both use the model's bare field names --
there is no key prefix anywhere -- and the overrides win over the inventory's
``logstash`` role mapping for every host. Everything else stays default: the
``7.x`` repository channel, the ``logstash`` package, the local-syslog input,
the shipped filter files, no SSL pair, the two default plugins, the
started-and-enabled-on-boot service.

``run_waves`` is a coroutine, so ``main`` is async and driven by
``asyncio.run``. The factory itself is a plain (non-``async``) function -- the
role's barriers are the checkpoint, the plugin ``act`` pair (plus the RedHat
key fetch), all built inside the body -- so ``logstash(vars_set)`` is *called*,
not awaited.

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass plans the request
wave and parks on the ``checkpoint`` barrier (``run_waves`` stops there: the
notification read needs a real apply report), so the plugin ``act`` pair, the
service task and the handler stay unplanned. (On RedHat the first barrier is
the key fetch instead, so the dry pass parks there and plans nothing at all.)
Convergence is what the offline pytest suite pins: on a rerun against a
converged host every *state* request reports no change -- the dependencies and
the package are installed, the key and the repository are in place (on Ubuntu
the repo line, so the change-gated ``apt-get update`` never runs; on RedHat the
keyring entry and the ``/etc/yum.repos.d`` file), the ``logstash`` user is in
the ``adm`` group, every config file is byte-identical with root:root ``0644``
metadata, the service is running and enabled, and the notification set is empty
so the restart handler never appears. The plugin ``list`` read still runs -- an
``act`` is not a state gate, it runs every pass like the upstream
``changed_when: false`` task -- but the reported plugins make the ``install``
half absent, so the second pass changes nothing at all.

Hosts whose family is neither ``"Ubuntu"`` nor ``"RedHat"`` emit nothing at all
-- the role's family guard is its body's opening ``if``, and the upstream role
has no Alpine branch, so such a host returns before its first ``yield`` and
appears in no wave; with this repo's own ``inventory.json``, the ``alpine``
entry is the one skipped host.

The preflight pass
------------------

Before the demo, ``main`` probes the packaged plugin manager on every
family host. ``logstash-plugin`` runs bundler in frozen deployment mode, so a
run killed mid-install leaves a ``Gemfile``/``Gemfile.lock`` desync that
aborts *every* later plugin-manager command -- the role's ``list`` read first
of all -- with ``Bundler::ProductionError``; that is exactly what issue #107's
solo re-run hit on alma10 after a timeout-killed install. ``repair_logstash``
reads the probe's tri-state marker and only on ``broken`` yields the family's
package removal, so the role's own install wave lays a fresh, consistent tree
instead of failing on the leftover. An absent (clean host) or healthy
(converged leftover) install plans nothing here.

The same pass also caps the unit's stop deadline (issue #118): the packaged
``logstash.service`` sets ``TimeoutStopSec=infinity``, so while the demo's
unreachable output keeps the pipeline from draining, a SIGTERM shutdown never
finishes and the stop job that follows blocks every later request on the unit
-- including this example's own undo pass, and the *next* run's start queued
behind it. The ``reemote-stop-timeout`` drop-in gives systemd a 30-second
deadline after which it escalates to SIGKILL, bounding every stop or restart
this demo triggers; the undo hands the file back.

The undo pass
-------------

Like the apache example's restore finally, ``main`` ends by handing the machine
back -- a plain ``run`` of the removal directions: ``systemd.service``
down-and-disables ``logstash`` with ``no_block=True``, so the request returns
once the stop job is queued, and ``server.wait_service(state="down")``
then confirms the unit actually went down before anything is removed -- the
client-side bound for the host-side cap the preflight laid (issue #118; a
killed run must not leave a queued job for the next one). ``"down"`` rather
than the strict ``"inactive"`` because the packaged unit declares no
``SuccessExitStatus`` for logstash's SIGTERM exit 143, so even a clean stop
books the unit as ``failed`` -- down, but not ``inactive``, and the stricter
predicate would poll that terminal state until the timeout. The family's
artifacts go (Ubuntu the ``/etc/apt/trusted.gpg.d/logstash.asc`` key download
and the ``deb`` line out of ``sources.list``, RedHat the ``logstash-7.x`` repo
file -- issue #107's residue of that name -- plus ``dnf.key(keyid=ELASTIC_KEY_ID)``);
the package comes out; the ``logstash`` account goes with a ``server.user``
removal (``present=False``); ``files.directory`` clears ``/etc/logstash``, the
rendered ``conf.d`` files included, since an RPM keeps modified configs as
``.rpmsave`` siblings after remove; and the ``reemote-stop-timeout`` drop-in
goes last, so the unit tree is handed back as found. After the run, one
guarded ``systemctl reset-failed`` fan-out -- the ``minio`` undo's teardown
shape (issue #135 problem 20's residue steps) -- clears the failure the stop
booked: the only verb that unpins the ``not-found`` stub the package removal
leaves in ``systemctl --failed``, start-limit tally and all. It fans out
rather than yielding the typed ``systemd.reset_failed`` op because that one
clears only a unit reading ``failed``, while a stop that books clean leaves
the tally behind unseen. The ``logstash-plugin`` gems live under the
package's ``/usr/share/logstash`` and leave with it.
Fact-gated throughout the request stream, so an untouched host or a re-run
plans nothing except the wait itself -- a wait is never idempotent, but
``"down"`` passes on its first poll for an already-stopped unit, however
the stop booked it.
"""

import asyncio
import json
import shlex
import sys
from collections.abc import Generator
from pathlib import Path, PurePosixPath
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    Shell,
    StageItem,
    act,
    apt,
    dnf,
    files,
    gather_action,
    op,
    resolve_vars,
    run,
    run_waves,
    server,
    systemd,
    validate_inventory,
)
from reemote.roles import LogstashVars, logstash
from reemote.roles.logstash import (
    CONF_DIR,
    ELASTIC_KEY_ID,
    KEY_PATH,
    REPO_URL_BASE,
    SERVICE,
    USER_NAME,
)

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# A non-default beats port and a two-node output list make both rendered config
# files differ from the role's defaults on the first apply -- which is what
# gives the checkpoint a notification and the ``restart logstash`` handler
# something to fire on. Overrides use the model's bare field names -- the same
# names the inventory's ``logstash`` role mapping uses -- and win over it for
# every host.
LOGSTASH_OVERRIDES = {
    "listen_port_beats": 5045,
    "elasticsearch_hosts": ("http://localhost:9200", "http://es2.example:9200"),
}

# The role's default channel and package -- what the demo installs against;
# ``LOGSTASH_OVERRIDES`` moves neither. The config tree the renders land in is
# the package's own ``conf.d`` parent, named for removal after the dnf side
# would otherwise leave ``.rpmsave`` litter.
VERSION = "7.x"
PACKAGE = "logstash"
CONF_DIRECTORY = str(PurePosixPath(CONF_DIR).parent)
FAMILIES = ("Ubuntu", "RedHat")

#: The stop-deadline cap the preflight lays and the undo hands back (issue
#: #118). The packaged ``logstash.service`` sets ``TimeoutStopSec=infinity``,
#: so while the demo's output is unreachable the SIGTERM shutdown never
#: finishes and the queued stop job blocks every later request on the unit.
#: This drop-in gives systemd a 30-second deadline, after which it escalates
#: to SIGKILL and the job completes.
DROPIN_FILENAME = "reemote-stop-timeout"
DROPIN_CONTENT = "[Service]\nTimeoutStopSec=30\n"

#: ``logstash_dir`` at the model default -- the unpacked installation the
#: preflight probe below inspects. The demo moves neither the channel nor the
#: installation directory, so the probe reads the same tree the role writes.
LOGSTASH_DIR = LogstashVars().logstash_dir


def plugin_manager_probe() -> str:
    """The tri-state plugin-manager probe the preflight reads (issue #107).

    The chain answers with a marker on stdout and always exits 0: ``absent``
    when the packaged binary is not there (a clean host -- the role's install
    wave lays a fresh tree), ``healthy`` when ``logstash-plugin list`` answers
    (the exact read the role makes, so a leftover the undo pass never reached
    still converges), and ``broken`` otherwise -- the frozen-bundler desync no
    later plugin-manager command survives. Like the role's own
    ``plugin_list_command`` (D6), the ``cd`` chain is wrapped in ``sh -c``
    explicitly so one ``sudo`` elevates the whole of it.
    """
    directory = shlex.quote(LOGSTASH_DIR)
    inner = (
        f"if [ ! -x {directory}/bin/logstash-plugin ]; then echo absent;"
        f" elif (cd {directory} && ./bin/logstash-plugin list >/dev/null 2>&1);"
        f" then echo healthy; else echo broken; fi"
    )
    return f"sh -c {shlex.quote(inner)}"


def repair_logstash(host: Host) -> Generator[StageItem, Any]:
    """Purge a leftover desynced install and cap the unit's stop deadline.

    The probe ``act`` is the stream's only barrier and closes wave 0; the
    stop-deadline drop-in (issue #118) and the family's package removal --
    the latter yielded only on ``broken`` -- ride wave 1. Removal is all
    the repair needs: the desync lives entirely inside the package's
    ``/usr/share/logstash`` (the purge leaves at most ``.rpmsave`` litter,
    which bundler never reads), and every artifact the role owns comes back
    through its own install wave. Off-target families emit nothing at all,
    exactly as the role's body guard does.
    """
    if host.family not in FAMILIES:
        return
    result = yield act(
        Shell,
        command=plugin_manager_probe(),
        name="Probe the leftover logstash plugin manager",
        sudo=True,
    )
    # Either way, cap the packaged unit's infinite stop deadline before the
    # demo starts the pipeline (issue #118): the drop-in rides with the unit
    # name, so the handler restart in the apply pass and the undo stop are
    # both bounded to 30 seconds plus the kill, whoever enqueued the job.
    # Fact-gated like any dropin write -- a converged host plans nothing.
    yield op(
        systemd.dropin,
        name="Cap the logstash stop deadline",
        unit=SERVICE,
        filename=DROPIN_FILENAME,
        content=DROPIN_CONTENT,
        sudo=True,
    )
    if result["exit_status"] != 0 or "broken" not in result["stdout"]:
        # ``absent`` or ``healthy``: the machine is the role's to drive. An
        # unexpected exit is treated the same way -- the demo lets the role
        # report its real failure rather than masking it with a purge.
        return
    if host.family == "Ubuntu":
        yield op(
            apt.packages,
            name="Purge the broken logstash install",
            packages=(PACKAGE,),
            present=False,
            purge=True,
            sudo=True,
        )
    else:
        yield op(
            dnf.packages,
            name="Remove the broken logstash install",
            packages=(PACKAGE,),
            present=False,
            sudo=True,
        )


async def preflight_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the preflight deploy over the families the role actually serves."""
    entries = [entry for entry in inventory if entry.get("family") in FAMILIES]
    if not entries:
        print("\n== Preflight pass: no Ubuntu/RedHat entries, nothing to probe ==")
        return
    report, _hosts = await run_waves(entries, repair_logstash)
    print("\n== Preflight pass (plugin-manager probe, stop-deadline cap) ==")
    print(report.tree())


# The residue step (issue #135 problem 20's ``minio`` undo shape, for this
# example's own stop): the stop books ``failed`` -- the packaged unit
# declares no ``SuccessExitStatus`` for logstash's SIGTERM exit 143 -- and
# the package removal leaves that state pinned as a ``not-found`` stub in
# ``systemctl --failed``, with the failure counter and start-limit tally a
# ``failed`` unit keeps, state that survives the stop/remove pair and would
# poison a later install on the same host. ``reset-failed`` is the only verb
# that clears it, fanned out after the run because the typed
# ``systemd.reset_failed`` op only acts on a unit reading ``failed`` and a
# clean stop leaves the tally behind unseen. The guarded ``sh -c`` lands
# inside one escalation, and the trailing ``true`` keeps a host missing the
# state at exit 0 -- the guard is the idempotence.
UNIT_STATE_RESET_COMMAND = (
    f"sh -c 'systemctl reset-failed {SERVICE}.service 2>/dev/null; true'"
)


def undo_logstash(host: Host) -> Generator[OperationRequest]:
    """Stop the unit, drop key/repository, remove package, user and config.

    Same shape as the elasticsearch example's undo, with the two extras the
    logstash role has: the ``logstash`` account, and the bounded stop
    (issue #118) -- the stop job is enqueued with ``no_block`` and the
    ``state="down"`` wait confirms it finished before the removals
    touch the package. Every branch reads only ``host.family`` (static
    inventory data) and every request is fact-gated except the wait,
    which passes on its first poll for a unit that is already down.
    """
    if host.family not in FAMILIES:
        return
    yield op(
        systemd.service,
        name="Stop and disable logstash",
        service=SERVICE,
        running=False,
        enabled=False,
        no_block=True,
        sudo=True,
    )
    # The preflight drop-in bounds the job host-side (SIGKILL after 30s);
    # this wait is the client-side bound: continue only once the unit
    # reads down -- ``inactive`` or ``failed``, since the packaged unit
    # books logstash's SIGTERM exit 143 as a failure -- so the package
    # purge never queues behind a still-running stop job and a killed run
    # leaves no queued job for the next one.
    yield op(
        server.wait_service,
        name="Wait for logstash to stop",
        service=SERVICE,
        state="down",
        timeout=120.0,
        interval=2.0,
    )
    if host.family == "Ubuntu":
        yield op(
            files.file,
            name=f"Remove {KEY_PATH}",
            path=KEY_PATH,
            present=False,
            sudo=True,
        )
        yield op(
            apt.repo,
            name="Remove the Elastic repository",
            src=f"deb {REPO_URL_BASE}/{VERSION}/apt stable main",
            present=False,
            sudo=True,
        )
        yield op(
            apt.packages,
            name="Remove logstash",
            packages=(PACKAGE,),
            present=False,
            purge=True,
            sudo=True,
        )
    else:
        yield op(
            dnf.repo,
            name="Remove the Logstash repository",
            src=f"logstash-{VERSION}",
            present=False,
            sudo=True,
        )
        yield op(
            dnf.key,
            name="Remove the Elasticsearch GPG key",
            keyid=ELASTIC_KEY_ID,
            present=False,
            sudo=True,
        )
        yield op(
            dnf.packages,
            name="Remove logstash",
            packages=(PACKAGE,),
            present=False,
            sudo=True,
        )
    yield op(
        server.user,
        name=f"Remove the {USER_NAME} account",
        user=USER_NAME,
        present=False,
        sudo=True,
    )
    yield op(
        files.directory,
        name=f"Remove {CONF_DIRECTORY}",
        path=CONF_DIRECTORY,
        present=False,
        sudo=True,
    )
    # Hand the unit tree back as found: the stop-deadline cap was the
    # demo's own addition, and package removal never touches it.
    yield op(
        systemd.dropin,
        name=f"Remove the {DROPIN_FILENAME} drop-in",
        unit=SERVICE,
        filename=DROPIN_FILENAME,
        content="",  # required argument, unused when present=False
        present=False,
        sudo=True,
    )


async def _run_shell(entries: list[dict[str, Any]], command: str) -> None:
    """Fan one elevated ``Shell`` command out over ``entries`` and check it.

    The P17 teardown shape: the guarded ``sh -c`` body lands inside one
    escalation, and its trailing ``true`` keeps a host missing the state it
    cleans at exit 0 -- the guard is the idempotence, so a non-zero exit
    here really is a failure and raises
    :class:`~reemote.CommandError` naming the host.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(hosts, Shell, command=command, sudo=True)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(name, command, result["exit_status"], result["stderr"])


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run(entries, undo_logstash)
    await _run_shell(entries, UNIT_STATE_RESET_COMMAND)
    print("\n== Undo pass: logstash removed, repo/key/user/config handed back ==")


async def main() -> None:
    # Armed as soon as a validated inventory exists and read by the undo
    # finally below; ``demo_ok`` makes a failed teardown honest -- apache.py.
    inventory: list[dict] | None = None
    demo_ok = False
    try:
        entries = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(entries)
        inventory = entries
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's logstash role mapping, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        vars_set = resolve_vars(
            LogstashVars, "logstash", inventory, overrides=LOGSTASH_OVERRIDES
        )
        # A timeout-killed earlier run can leave the packaged plugin manager
        # desynced from its lockfile, which aborts the role's own ``list``
        # read before any repair could run (issue #107's logstash non-pass).
        # Probe first and purge only that state; a clean or converged host
        # plans nothing here.
        await preflight_demo(inventory)
        # The role's whole task list and handler: one per-host generator,
        # barriers and all. A plain (non-async) factory, so it is called, not
        # awaited.
        deploy = logstash(vars_set)

        # Dry preview: the request wave is planned, then the run parks on the
        # checkpoint barrier -- the notification read needs a real apply report,
        # so the plugin acts, the service task and the handler stay unplanned
        # (like Ansible's --check skipping handlers). Nothing is applied.
        # run_waves owns the hosts and closes them.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, parked at the checkpoint) ==")
        print(report.tree())

        # Real run: the configure wave (dependency install, key download,
        # repository plus gated refresh, package, the adm-group user, rendered
        # config installs and their metadata companions, the shipped filter
        # files), the checkpoint, then the plugin-list act and any plugin
        # installs, the service task and the handler wave on the notified hosts
        # only -- in the role's own flush-at-play-end order.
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
        # raised by resolve_vars before any host is contacted -- the SSL pair's
        # both-or-neither rule rejects here too. An ImportError here would mean
        # the reemote[templates] extra is missing -- the render happens when
        # the first configure wave is built.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- including the
        # role's own raise when a ``logstash-plugin`` command exits non-zero.
        # Print that message -- no traceback -- and exit non-zero so the failure
        # stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass: runs whether the demo converged, raised or was cut
        # short. Same contract as the apache example's restore finally.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"\nERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
