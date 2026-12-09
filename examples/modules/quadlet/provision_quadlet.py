# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install Podman and create the ``admin`` rootless-Quadlet user before the examples run.

This is a *usage* example, not part of the library. It is the shared prerequisite
step for the scripts under ``examples/modules/quadlet/``, and it carries two
independent halves so each script provisions only what it actually drives:
:func:`provision_generator` installs the container runtime whose package carries the
Quadlet generator the module locates, and :func:`provision_quadlet` creates the
``admin`` rootless principal the two rootless scripts manage --
``quadlet_directory.py`` (writes ``/home/admin/.config/containers/systemd`` owned by
``admin``) and ``quadlet_user_linger_enabled.py`` (asks
``loginctl show-user admin -p Linger``). Running this module on its own does both.

No demo host is handed over with either prerequisite. The probe of the roster finds
``dpkg -l podman`` on the Ubuntu hosts and ``rpm -q podman`` on the RedHat ones
empty on all six, with only orphan ``/usr/lib/podman`` helper directories left
behind by an earlier container-runtime teardown: ``QuadletGeneratorPath`` therefore
answers ``None`` everywhere and ``quadlet.validate`` refuses the deploy with "no
Quadlet generator found". And because the inventory logs in as another user, a
directory under ``/home/admin`` has no parent to write into and no owner to be
chowned to, while ``loginctl show-user admin`` on a nonexistent user exits
non-zero. This module installs the runtime, creates the user (with its home) and
turns on its lingering first, so the examples drive a real generator and a real
principal.

Quadlet has been vendored into Podman since the 4.4 release, so both binaries the
fact probes -- ``/usr/lib/systemd/system-generators/podman-system-generator`` and
``/usr/libexec/podman/quadlet`` -- arrive with the family's ``podman`` package.
Installing it is a real operation: :func:`install_podman_apt` and
:func:`install_podman_dnf` yield ``apt.packages``/``dnf.packages`` for
:data:`PODMAN_PACKAGES`, elevated, one ``run`` per family taken from
:data:`PROVISIONERS` so no host is contacted by a package manager it does not have.
The request is idempotent on that manager's installed-packages fact, so a host that
already carries podman plans no change and sends nothing. The install is then read
back, because *having* the package is not the same as having the generator: a
distribution that pools a pre-4.4 runtime -- Ubuntu 22.04's ``podman`` is 3.4.4 --
installs cleanly and still runs no Quadlet. :func:`provision_generator` therefore
returns the hosts that do carry a generator, and the examples that act through it
gate on that mapping instead of letting one unsupported release abort the run. It is
deliberately *not* part of :func:`provision_quadlet`: the two rootless scripts that
await that helper create a directory and read linger state, neither of which needs
the runtime, so installing it there would touch hosts for a prerequisite they never
exercise.

Provisioning is the reemote equivalent of these shell commands::

    sudo apt-get install -y podman            # Ubuntu
    sudo dnf -y install podman                # RedHat
    sudo useradd -m -s /bin/bash admin       # create the user and its home
    sudo loginctl enable-linger admin        # keep its --user manager up

... with the escalator spelled per family, because a stock Alpine image ships no
sudo at all -- only a passwordless ``doas`` -- so the sudo-only spelling that
works on Ubuntu and RedHat exits 127 there.

The user is a real operation, not a shell step: :func:`install_admin_user`
yields ``server.user(user="admin", shell="/bin/bash", create_home=True,
**privilege_kwargs(host.family))``, driven by ``run`` over the default
``Host.from_inventory`` factory,
so it creates over the real SSH transport and is idempotent on the ``Users``
fact -- a host that already carries ``admin`` plans no change and sends nothing.
``create_home=True`` builds ``/home/admin`` from the system skeleton and the
operation's default ``ensure_home`` ownership leaves it owned by ``admin``, which
is exactly the parent the directory example needs. The account is created on the
families the quadlet examples target -- the ones that boot systemd (``Ubuntu`` and
``RedHat``); ``server.user`` auto-probes its BusyBox-versus-shadow backend, so no
per-family package branch is needed even there.

Lingering has no operation counterpart -- reemote's ``quadlet`` namespace reads
linger state via the ``UserLingerEnabled`` fact but does not set it -- so it rides
an elevated ``Shell`` *action* through ``gather_action`` (:data:`LINGER_COMMAND`).
The command is self-guarding (``loginctl enable-linger`` on an already-lingering
user is a harmless no-op), and it runs on every host the user step touched.
Lingering is a ``systemd-logind`` setting, so both steps are scoped to
:data:`SYSTEMD_FAMILIES`: the ``Alpine`` demo hosts boot OpenRC and carry no
``loginctl`` binary at all, so the action would end 127 there rather than
prepare anything.
Actions act immediately and cannot run inside a deploy (prepare must never send,
and the generator is re-invoked per phase), so :func:`provision_quadlet` awaits
the user deploy to completion first and only then fans the linger step out.

Provisioning is a *root* job throughout: ``useradd`` writes the root-owned
``/etc/passwd`` and ``loginctl enable-linger`` needs root to touch another user's
manager. The directory example, by contrast, manages ``admin``'s own tree, so it
attaches the run-AS section from :func:`run_as_kwargs` (``sudo_user`` on Ubuntu
and RedHat, ``doas_user`` on Alpine -- the driver reads only the key matching the
escalator the request carries) to its entries *after* this helper returns (see
that script's ``main``); call :func:`provision_quadlet` before that attach,
never after.

The module is importable (``from provision_quadlet import provision_generator,
provision_quadlet``) and also runnable on its own to prepare the hosts for the whole
suite without running an example::

    uv run python examples/modules/quadlet/provision_quadlet.py

The basename is deliberately ``provision_quadlet`` rather than ``provision.py``:
the server example directory owns that module name, and the offline example
harness imports every example in one process, where a reused basename would
resolve ``from ... import`` against the wrong directory's cached helper.
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    QuadletGeneratorPath,
    Shell,
    apt,
    dnf,
    gather_action,
    gather_fact,
    op,
    run,
    server,
    validate_inventory,
)

# The rootless Quadlet principal the two examples manage: a dedicated ``admin``
# user, whose ``~/.config/containers/systemd`` tree the directory example writes
# and whose linger state the linger fact example reads.
QUADLET_USER = "admin"

# The login shell the account is created with -- a real shell, so its
# ``systemd --user`` manager can start under lingering.
QUADLET_SHELL = "/bin/bash"

# Enable lingering for the account in one elevated shell so its ``systemd --user``
# manager survives logout and the rootless containers stay up. Self-guarding:
# re-enabling an already-enabled user succeeds and changes nothing. Carried by an
# elevated ``sh -c`` so the test and the enable happen in one round-trip.
LINGER_COMMAND = f"sh -c 'loginctl enable-linger {QUADLET_USER}'"

# The OS families Quadlet applies to at all: the families whose init is systemd,
# which runs the generator and owns ``loginctl``. An OpenRC host (``Alpine``)
# neither reads ``/etc/containers/systemd`` nor ships ``loginctl``, so the
# provisioning helper contacts no host of another family -- exactly as the
# examples' own ``when=is_systemd_host`` guard scopes them.
SYSTEMD_FAMILIES = ("Ubuntu", "RedHat")

# The runtime whose package carries the Quadlet generator. A module-level tuple so
# the request kwargs stay hashable and identical in the prepare and apply phases.
PODMAN_PACKAGES = ("podman",)


def is_systemd_entry(entry: dict[str, Any]) -> bool:
    """Whether one inventory entry names a host that boots systemd.

    Reads the static ``family`` field only, the same data the examples' guards
    read through ``host.family``, so the helper and the deploys agree.
    """
    return entry["family"] in SYSTEMD_FAMILIES


# The escalation tool per OS family: provisioning needs root, but a stock Alpine
# image ships no sudo at all, only a passwordless doas, so the sudo-only
# spelling that works on Ubuntu and RedHat cannot elevate there.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# The inventory ``privilege`` key naming the run-as target for each tool: the
# driver reads ``sudo_user`` only for a sudo request and ``doas_user`` only for a
# doas one, so the key must track the escalator the request carries.
RUN_AS_KEYS = {"sudo": "sudo_user", "su": "su_user", "doas": "doas_user"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """The escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


def run_as_kwargs(family: str, user: str) -> dict[str, str]:
    """The inventory ``privilege`` section pairing with this family's tool.

    A run-AS target is honored only under the matching escalator, so an Alpine
    entry needs ``doas_user`` where an Ubuntu or RedHat entry needs
    ``sudo_user``; handing Alpine a ``sudo_user`` alongside a ``doas`` request
    would silently run the command as root instead of as ``user``.
    """
    return {RUN_AS_KEYS[BECOME_METHODS.get(family, "sudo")]: user}


def elevated(command: str, family: str) -> str:
    """``command`` as the driver will render it, for an error message.

    doas is passwordless, so its rendering carries ``-n``; sudo does not. Naming
    the real prefix keeps a reported failure readable as what actually ran.
    """
    tool = BECOME_METHODS.get(family, "sudo")
    return f"doas -n {command}" if tool == "doas" else f"sudo {command}"


def install_podman_apt(host: Host) -> Generator[OperationRequest]:
    """Install Podman -- and with it the Quadlet generator -- via ``apt.packages``.

    The Ubuntu half of the runtime step. Branch-free, so the request sequence is
    identical in both phases, and idempotent on the ``AptPackages`` fact: a host
    that already has the deb plans no change. The package ships
    ``/lib/systemd/system-generators/podman-system-generator`` and
    ``/usr/libexec/podman/quadlet``, two of the paths ``QuadletGeneratorPath``
    probes. Installing writes the root-owned dpkg database, hence the elevated
    request -- spelled with the family's own escalator like every other request in
    this helper.
    """
    yield op(
        apt.packages,
        name="Install podman",
        packages=PODMAN_PACKAGES,
        **privilege_kwargs(host.family),
    )


def install_podman_dnf(host: Host) -> Generator[OperationRequest]:
    """Install Podman on the RedHat half with ``dnf.packages``.

    The RPM carries the same generator pair under ``/usr/lib/systemd`` and
    ``/usr/libexec/podman``. Idempotent on the installed-packages fact; the
    transaction writes the root-owned rpm database, hence the elevated request.
    """
    yield op(
        dnf.packages,
        name="Install podman",
        packages=PODMAN_PACKAGES,
        **privilege_kwargs(host.family),
    )


# Each supported family's runtime install deploy -- its package manager and
# escalator frozen into one request. ``Alpine`` is absent from the table: the
# quadlet examples are scoped to the systemd families, so an OpenRC host is neither
# provisioned nor contacted.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_podman_apt,
    "RedHat": install_podman_dnf,
}


async def install_container_runtime(entries: list[dict[str, Any]]) -> None:
    """Install ``podman`` over ``entries``, one ``run`` per family.

    Grouped by the static ``family`` field so no host is contacted by a package
    manager it does not have, and a family with no entry is skipped. Await this
    before any deploy that acts through the generator: it only exists once the
    package is on disk. A failed install raises ``CommandError`` naming the host
    and the package command.
    """
    for family, deploy in PROVISIONERS.items():
        family_entries = [entry for entry in entries if entry["family"] == family]
        if family_entries:
            await run(family_entries, deploy)


async def provision_generator(inventory: list[dict[str, Any]]) -> dict[str, str]:
    """Install the runtime that carries the Quadlet generator, and locate it.

    The half of provisioning that the generator-reading examples need: the
    per-family ``podman`` install, then one ``QuadletGeneratorPath`` read back over
    the provisioned entries. That read is what turns "podman is installed" into
    "Quadlet exists here": the generator was only vendored into Podman at the 4.4
    release, so a distribution pooling an older runtime -- Ubuntu 22.04 ships
    3.4.4 -- installs cleanly and still has nothing to run. A family label cannot
    express that, so the located generators come back as a ``{host: path}`` mapping
    and the examples gate their requests on it, leaving a host with no generator
    planned as skipped instead of raising on the first command. Those hosts are
    reported here, since every caller reports the same line.

    The ``admin`` principal and its linger are rootless concerns, only reached by
    :func:`provision_quadlet`, so the fact scripts that read the system-level
    generator and ``quadlet.validate`` do not create a user account they never
    touch. Like :func:`provision_quadlet`, this skips every family that does not
    boot systemd and raises the same typed errors.
    """
    entries = [entry for entry in inventory if is_systemd_entry(entry)]
    if not entries:
        return {}
    await install_container_runtime(entries)
    paths = await _generator_paths(entries)
    generators = {name: paths[name] for name in sorted(paths) if paths[name]}
    missing = sorted(name for name in paths if not paths[name])
    if missing:
        print(
            "== Skipped (the distribution's podman carries no Quadlet generator): "
            + ", ".join(missing)
            + " =="
        )
    return generators


async def _generator_paths(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Read the located Quadlet generator back on each provisioned host.

    Verification for :func:`provision_generator`: ``gather_fact`` re-connects (each
    deploy closed its hosts), so fresh ``Host`` objects are built here and closed
    again in ``finally``. The answer is the proof that the install delivered the
    binary the examples need -- and, on a distribution whose podman predates the
    4.4 vendoring, that it did not.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        return await gather_fact(hosts, QuadletGeneratorPath)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


def install_admin_user(host: Host) -> Generator[OperationRequest]:
    """Create the ``admin`` user with its home via ``server.user``.

    Branch-free, so the request sequence is identical in both phases. The
    request is idempotent on the ``Users`` fact: a host that already has the
    account plans no change. ``create_home=True`` gives it a ``/home/admin``
    skeleton and the operation's home-ownership step leaves it ``admin``-owned,
    which is the parent the directory example needs. Creating an account writes
    the root-owned passwd database, hence the elevated request.
    """
    yield op(
        server.user,
        name="Ensure the quadlet admin user",
        user=QUADLET_USER,
        shell=QUADLET_SHELL,
        create_home=True,
        **privilege_kwargs(host.family),
    )


async def _run_shell(entries: list[dict[str, Any]], command: str) -> None:
    """Fan one elevated ``Shell`` command out over ``entries`` and check it.

    ``gather_action`` re-connects (each deploy closed its hosts) and closes them
    again when it finishes, so fresh ``Host`` objects are built here -- one batch
    per OS family, because the escalator comes from the static family and a
    sudo-less Alpine cannot honor the ``sudo`` the other families use. An
    action's exit status is data, so a non-zero result is raised as a
    ``CommandError`` naming the host and the command as that family's tool
    renders it.
    """
    by_family: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        by_family.setdefault(entry["family"], []).append(entry)
    for family, group in by_family.items():
        hosts = [Host.from_inventory(entry) for entry in group]
        results = await gather_action(
            hosts, Shell, command=command, **privilege_kwargs(family)
        )
        for name, result in results.items():
            if result["exit_status"] != 0:
                raise CommandError(
                    name,
                    elevated(command, family),
                    result["exit_status"],
                    result["stderr"],
                )


async def provision_quadlet(inventory: list[dict[str, Any]]) -> None:
    """Create the ``admin`` user and enable its lingering.

    The shared prerequisite the two rootless-quadlet examples await before their
    own logic: the user is created through :func:`install_admin_user` (one
    ``run`` over the systemd entries, which all ship ``useradd``), then
    linger is turned on with the elevated :data:`LINGER_COMMAND` action once the
    account exists. Both steps skip a family that does not boot systemd, so an
    all-OpenRC inventory returns without contacting a host. An unreachable host or
    a rejected escalation raises ``HostConnectionError`` / ``PrivilegeError``; a
    failed user add or a non-zero linger step raises ``CommandError`` naming the
    host and the command. Returns nothing and prints nothing; the caller owns the
    output.

    Await this *before* the example runs its own deploy or gather: the whole point is to
    make the ``admin`` principal and its ``/home/admin`` exist. Examples that need the
    Quadlet generator rather than the rootless account await :func:`provision_generator`
    instead.
    """
    entries = [entry for entry in inventory if is_systemd_entry(entry)]
    if not entries:
        return
    await run(entries, install_admin_user)
    await _run_shell(entries, LINGER_COMMAND)


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Inventory loaded from inventory.json ==")
    print(", ".join(entry["host"] for entry in inventory))

    if not inventory:
        print("\n== No host in the inventory; nothing to provision ==")
        return

    skipped = [entry["host"] for entry in inventory if not is_systemd_entry(entry)]
    if skipped:
        print("== Skipped (not a systemd family): " + ", ".join(skipped) + " ==")
    if all(not is_systemd_entry(entry) for entry in inventory):
        print("\n== No systemd host in the inventory; nothing to provision ==")
        return

    print(
        "== Provisioning podman and the "
        f"'{QUADLET_USER}' quadlet user (provision_quadlet.py) =="
    )
    entries = [entry for entry in inventory if is_systemd_entry(entry)]
    try:
        generators = await provision_generator(inventory)
        await provision_quadlet(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("\n== Quadlet generator located ==")
    for name, path in generators.items():
        print(f"{name}: {path}")

    # A host whose podman predates the 4.4 vendoring is provisioned as far as its
    # distribution can take it: the runtime is installed and the user is ready, and
    # the examples that act through the generator plan that host as skipped. That is
    # a fact about the release rather than a failed step, so it is reported here and
    # the run still exits zero -- see the ``Skipped`` line the helper prints above.
    missing = sorted(
        entry["host"] for entry in entries if entry["host"] not in generators
    )
    if missing:
        print(
            "\n== Installed, but no Quadlet generator to run (examples skip these "
            "hosts): " + ", ".join(missing) + " =="
        )

    print(
        f"\n== podman installed, '{QUADLET_USER}' ready "
        "(home exists, linger enabled) =="
    )


if __name__ == "__main__":
    asyncio.run(main())
