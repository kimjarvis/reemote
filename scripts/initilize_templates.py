# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Build the Proxmox templates the demo fleet is cloned from.

Each template is one cloud image imported into a guest of its own, seeded with
cloud-init and converted into a template with ``qm template``. The work is the
reemote spelling of the shell recipe that does the same with ``wget``/``mkdir``,
``qm create``/``qm set``/``qm cloudinit update``/``qm template``: images are
fetched with [`files.download`][reemote.modules.files.files.download], the
directory with [`files.directory`][reemote.modules.files.files.directory], and
everything that touches a guest with the ``qm`` namespace -- no shell command is
sent to the node directly.

The inventory is hard-coded: one host, the node itself, logged in as ``root``.
It is not read from ``inventory.json`` -- the node is the tool this script
drives, and the *guests* the templates produce are what that file describes
(``scripts/reinitilize_hosts.py`` rebuilds them from these templates).

The seven templates are the three OS families the fleet spans, and the three
recipes in the source shell script are almost the same sequence. So there is one
builder, and the family table carries the only difference -- the cloud-init
user-data each image wants (``ciuser``/``ciupgrade``). That is the "much
commonality, optimize it" the recipe asks for.

A missing cloud image is fetched *control-side* (that is what ``files.download``
does: the body is read here and installed over the connection), and the fetch
happens while the request is built, so it runs twice per apply -- once to plan,
once to apply. The whole roster is therefore gated on
[`files.FileExists`][reemote.modules.files.files.FileExists] first and only the
images the node does not already hold are requested, which is the ``wget -nc``
half of the recipe: staging the images by hand beforehand leaves the script with
nothing but ``qm`` work to do. For the same reason a preview lists the pending
downloads instead of planning them -- planning one would fetch it.

The images in the table are the recipe's, with one correction: it fetches
``aws_alpine-3.19.9-x86_64-bios-cloudinit-r0.vhd`` for ``alpine322`` while its
own table names ``alpine-3.22.8-x86_64-bios-cloudinit-r0.qcow2``. The table
wins -- it is the image template 1007 was imported from, and the one the Alpine
guest clones.

The build spans one ``run()`` per phase rather than one deploy, because ``run()``
materializes every request against the facts as they were *before* it: an import,
a config change or a conversion issued in the same deploy as the create that
precedes them would each read a guest that is not there yet, and raise. A
``dry=True`` preview is planning, which reports those as plan lines instead, so
the default run shows the entire intent as one flow before anything is sent.

A template whose VMID the node already holds is left alone, and the run says so.
That is not only caution: ``pool`` is a ``qm create``-only argument (pool
membership lives in ``/etc/pve/pools.cfg``, no guest config records it), so it
cannot be re-applied to an existing guest -- rebuilding one has to start from a
destroy, which is what ``--rebuild`` does.

The guest is named ``alma10`` and renamed ``alma10-Template`` immediately before
it is converted, as the recipe does: a build that dies midway is then plainly
unfinished rather than indistinguishable from a template. Everything else is
named the way the recipe spells it, including ``--memory 8196``.

Every template carries ``searchdomain: example.com``, so its clones inherit an
FQDN hostname until ``scripts/reinitilize_hosts.py`` deletes that key on the
clone -- the two scripts are meant to be read together: this one bakes the seed,
that one sharpens the hostname.

``--template NAME`` (repeatable) narrows the run to the named templates, and
nothing is sent unless ``--apply`` is given. Run it with::

    uv run python scripts/initilize_templates.py
    uv run python scripts/initilize_templates.py --apply
    uv run python scripts/initilize_templates.py --apply --template alma10
    uv run python scripts/initilize_templates.py --apply --rebuild --template alpine322

``--rebuild`` destroys each selected VMID (``qm destroy --purge``, which frees
the name too) before rebuilding it, which is the only route to a template the
node already has. It is destructive -- every in-guest change is erased -- which
is why the default run is a preview and nothing is sent without ``--apply``.
"""

import argparse
import asyncio
import functools
import sys
from collections.abc import Callable, Generator, Iterable
from dataclasses import dataclass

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
    gather_fact,
    op,
    qm,
    run,
    validate_inventory,
)

#: The one host this script drives. The node runs Debian with Proxmox VE, which
#: is the apt family in this inventory schema; ``root`` is the only login that
#: owns the ``/var/run/qemu-server`` sockets ``qm`` talks to.
NODE: dict = {
    "host": "proxmox",
    "family": "Ubuntu",
    "connection": {
        "address": "192.168.0.20",
        "username": "root",
        "known_hosts": None,
        "key_path": "~/.ssh/id_ed25519",
    },
}

INVENTORY = [NODE]

# ``qm``, ``pvesh`` and every install below need root on the node, and the login
# above is root, so nothing is elevated. An unprivileged login must set
# ``SUDO = True``: the module's own documentation drives every fact and
# operation that way.
SUDO = False
SU = False
DOAS = False

#: The NFS-backed directory the cloud images live in -- the recipe's
#: ``IMAGES_PATH``. It is what ``import-from`` reads from, so it has to be the
#: node's own view of the mount, not a path on this machine.
IMAGES_PATH = "/mnt/pve/nfs-data/images"

#: Storage the imported disk and the cloud-init drive are created on
#: (``local-lvm`` in the recipe).
STORAGE = "local-lvm"
BRIDGE = "vmbr0"
DRIVE = "scsi0"
CLOUD_INIT_DRIVE = "ide2"
DISK_TYPE = "l26"
SCSI_CONTROLLER = "virtio-scsi-single"

CPU_MODEL = "host"
CPU_SOCKETS = 1
CPU_CORES = 2
# 8196 rather than the obvious 8192: the recipe's own figure, kept verbatim so a
# rebuilt template matches the one the fleet was cloned from.
MEMORY_MIB = 8196
RESOURCE_POOL = "reemote"

CLOUD_INIT_SSHKEY = "/root/id_ed25519.pub"
CLOUD_INIT_IP = "dhcp"
CLOUD_INIT_NAMESERVER = "1.1.1.1"
CLOUD_INIT_SEARCHDOMAIN = "example.com"


@dataclass(frozen=True)
class Template:
    """One template: the image it is imported from and how it is built.

    Attributes:
        vmid: The VMID the template is created at, pinned rather than asked of
            the node (``QemuNextVmId`` is a prediction, and a table that could
            not name the same VMID twice could not rebuild it).
        name: The guest name; the template itself is named ``<name>-Template``.
        family: The OS family, which selects the cloud-init user-data below.
        url: The cloud image to fetch.
        image: The image's basename under ``IMAGES_PATH``.
    """

    vmid: int
    name: str
    family: str
    url: str
    image: str

    @property
    def path(self) -> str:
        """Where the image lives on the node."""
        return f"{IMAGES_PATH}/{self.image}"

    @property
    def template_name(self) -> str:
        """The name the guest carries once it has been converted."""
        return f"{self.name}-Template"


TEMPLATES: tuple[Template, ...] = (
    Template(
        1001,
        "alma10",
        "RedHat",
        "https://repo.almalinux.org/almalinux/10/cloud/x86_64_v2/images/"
        "AlmaLinux-10-GenericCloud-latest.x86_64_v2.qcow2",
        "AlmaLinux-10-GenericCloud-latest.x86_64_v2.qcow2",
    ),
    Template(
        1002,
        "centos9",
        "RedHat",
        "https://cloud.centos.org/centos/9-stream/x86_64/images/"
        "CentOS-Stream-GenericCloud-9-latest.x86_64.qcow2",
        "CentOS-Stream-GenericCloud-9-latest.x86_64.qcow2",
    ),
    Template(
        1003,
        "ubuntu26",
        "Ubuntu",
        "https://cloud-images.ubuntu.com/releases/26.04/release/"
        "ubuntu-26.04-server-cloudimg-amd64.img",
        "ubuntu-26.04-server-cloudimg-amd64.img",
    ),
    Template(
        1004,
        "ubuntu24",
        "Ubuntu",
        "https://cloud-images.ubuntu.com/noble/current/"
        "noble-server-cloudimg-amd64.img",
        "noble-server-cloudimg-amd64.img",
    ),
    Template(
        1005,
        "ubuntu22",
        "Ubuntu",
        "https://cloud-images.ubuntu.com/jammy/current/"
        "jammy-server-cloudimg-amd64.img",
        "jammy-server-cloudimg-amd64.img",
    ),
    Template(
        1006,
        "alpine325",
        "Alpine",
        "https://dl-cdn.alpinelinux.org/alpine/v3.25/releases/cloud/"
        "alpine-3.25.0-x86_64-cloudinit-r0.qcow2",
        "alpine-3.25.0-x86_64-cloudinit-r0.qcow2",
    ),
    Template(
        1007,
        "alpine322",
        "Alpine",
        "https://dl-cdn.alpinelinux.org/alpine/v3.22/releases/cloud/"
        "alpine-3.22.8-x86_64-bios-cloudinit-r0.qcow2",
        "alpine-3.22.8-x86_64-bios-cloudinit-r0.qcow2",
    ),
)

#: Where the three recipes differ, and only where they differ: the cloud-init
#: user-data options each image wants. The Ubuntu recipe names no ``ciupgrade``
#: at all, so PVE keeps its own default and an Ubuntu clone upgrades packages on
#: its first boot; both EL images say ``--ciupgrade 0``, and the Alpine recipe
#: says it too but names no ``ciuser``, because that image's cloud-init already
#: creates the ``alpine`` login. Everything else -- the hardware, the network,
#: the nameserver and search domain, the SSH key -- is common to all three.
CLOUD_INIT_USER_DATA: dict[str, tuple[str, ...]] = {
    "Ubuntu": ("ciuser=supervisor",),
    "RedHat": ("ciupgrade=0", "ciuser=supervisor"),
    "Alpine": ("ciupgrade=0",),
}


def _join(values: Iterable[int]) -> str:
    """VMIDs as a phase title can carry them: ``1001, 1002``."""
    return ", ".join(str(value) for value in values)


def selected_templates(names: list[str] | None) -> tuple[Template, ...]:
    """The templates this run touches -- the whole roster unless names are given.

    ``argparse`` has already rejected an unknown name against ``choices``, so
    every name here maps to exactly one entry of the table.
    """
    if not names:
        return TEMPLATES
    by_name = {template.name: template for template in TEMPLATES}
    return tuple(by_name[name] for name in names)


# --- Phases ------------------------------------------------------------------


def destroy_templates(
    host: Host, *, templates: tuple[Template, ...]
) -> Generator[OperationRequest]:
    """Destroy the selected templates at the VMIDs the table pins.

    ``present=False`` is ``qm destroy --purge``, and the operation yields the
    ``qm stop`` it needs first because ``qm destroy`` refuses a running guest.
    Clearing the VMID is what lets the create phase build the guest again
    instead of skipping it, and it erases every in-guest change on it -- which
    is why only ``--rebuild`` reaches this phase.
    """
    for template in templates:
        yield op(
            qm.vm,
            name=f"Destroy VM {template.vmid} ({template.name})",
            vmid=template.vmid,
            present=False,
            purge=True,
            sudo=SUDO,
            su=SU,
            doas=DOAS,
        )


def stage_images(
    host: Host, *, templates: tuple[Template, ...]
) -> Generator[OperationRequest]:
    """Create the images directory and fetch the images the node lacks.

    Only the templates whose image is missing reach this phase -- the caller
    gates on ``files.FileExists`` -- because ``files.download`` reads its body
    control-side while the request is built. The directory is requested in the
    same phase because a request is materialized against the pre-deploy facts:
    asking for it here, ahead of the downloads in request order, is the
    recipe's ``mkdir -p`` before the first ``wget``.
    """
    yield op(
        files.directory,
        name=f"Create {IMAGES_PATH}",
        path=IMAGES_PATH,
        sudo=SUDO,
        su=SU,
        doas=DOAS,
    )
    for template in templates:
        yield op(
            files.download,
            name=f"Download {template.image}",
            url=template.url,
            dest=template.path,
            mode="0644",
            sudo=SUDO,
            su=SU,
            doas=DOAS,
        )


def create_guests(
    host: Host, *, templates: tuple[Template, ...]
) -> Generator[OperationRequest]:
    """Create one stopped guest per template at its pinned VMID.

    The hardware is the recipe's ``qm create`` line: the node's own CPU model,
    one socket and two cores, the resource pool, the VirtIO-SCSI single
    controller and the agent flag, on ``vmbr0``. ``pool`` rides this request
    because Proxmox takes pool membership only at create time; the module
    ignores it on the reconcile path for the same reason.
    """
    for template in templates:
        yield op(
            qm.vm,
            name=f"Create VM {template.vmid} ({template.name})",
            vmid=template.vmid,
            options=(
                f"name={template.name}",
                f"cpu={CPU_MODEL}",
                f"sockets={CPU_SOCKETS}",
                f"cores={CPU_CORES}",
                f"memory={MEMORY_MIB}",
                "numa=1",
                f"net0=virtio,bridge={BRIDGE}",
                f"ostype={DISK_TYPE}",
                "agent=1",
                f"pool={RESOURCE_POOL}",
                f"scsihw={SCSI_CONTROLLER}",
            ),
            sudo=SUDO,
            su=SU,
            doas=DOAS,
        )


def import_disks(
    host: Host, *, templates: tuple[Template, ...]
) -> Generator[OperationRequest]:
    """Import each cloud image onto the guest's boot drive.

    ``local-lvm:0,import-from=<image>`` is the recipe's ``qm set --scsi0``: the
    ``0`` asks the storage to size the volume from the image, and Proxmox
    converts the imported qcow2 into an LVM volume. It is expressed as
    ``qm.disk`` rather than a ``qm.config`` option because an import is a
    one-time bootstrap, not a property: the node reads the drive back as
    ``local-lvm:vm-<vmid>-disk-0``, so only "the drive is absent" makes it fire
    once.
    """
    for template in templates:
        yield op(
            qm.disk,
            name=f"Import {template.image} into VM {template.vmid}",
            vmid=template.vmid,
            drive=DRIVE,
            volume=f"{STORAGE}:0,import-from={template.path}",
            sudo=SUDO,
            su=SU,
            doas=DOAS,
        )


def attach_cloud_init_drives(
    host: Host, *, templates: tuple[Template, ...]
) -> Generator[OperationRequest]:
    """Attach the cloud-init CD-ROM drive, which is what carries the seed.

    ``local-lvm:cloudinit`` makes Proxmox allocate the guest's own seed volume
    when the guest is created or started. Same reasoning as the import: the
    drive reads back as ``local-lvm:vm-<vmid>-cloudinit``, so it is requested
    through ``qm.disk``, which fires only while the drive is absent.
    """
    for template in templates:
        yield op(
            qm.disk,
            name=f"Attach the cloud-init drive to VM {template.vmid}",
            vmid=template.vmid,
            drive=CLOUD_INIT_DRIVE,
            volume=f"{STORAGE}:cloudinit",
            sudo=SUDO,
            su=SU,
            doas=DOAS,
        )


def seed_guests(
    host: Host, *, templates: tuple[Template, ...]
) -> Generator[OperationRequest]:
    """Set the boot order, the network data and the user-data in one command.

    ``boot=order=scsi0`` is the recipe's ``--boot order=scsi0`` (the option's
    value is itself a property string), and the rest is the shared cloud-init
    block plus the family's own options. The keys are compared against
    ``qm config``, so a repeat run over the same guest reports no change.
    """
    for template in templates:
        yield op(
            qm.config,
            name=f"Seed {template.name} with cloud-init",
            vmid=template.vmid,
            options=(
                f"boot=order={DRIVE}",
                f"ipconfig0=ip={CLOUD_INIT_IP}",
                f"nameserver={CLOUD_INIT_NAMESERVER}",
                f"searchdomain={CLOUD_INIT_SEARCHDOMAIN}",
                f"sshkeys={CLOUD_INIT_SSHKEY}",
                *CLOUD_INIT_USER_DATA[template.family],
            ),
            sudo=SUDO,
            su=SU,
            doas=DOAS,
        )


def regenerate_seeds(
    host: Host, *, templates: tuple[Template, ...]
) -> Generator[OperationRequest]:
    """Write the cloud-init values out to each guest's seed image.

    The recipe's ``qm cloudinit update``: a template never boots, so the seed
    would otherwise stay as it was generated when the drive was attached, with
    none of the user-data above in it. The operation is the module's one
    request rather than a reconciliation -- Proxmox keeps the values the image
    was built from in a ``[special:cloudinit]`` section ``qm config`` does not
    print -- which is another reason a built template is skipped rather than
    re-seeded.
    """
    for template in templates:
        yield op(
            qm.cloudinit,
            name=f"Regenerate the cloud-init image of {template.name}",
            vmid=template.vmid,
            sudo=SUDO,
            su=SU,
            doas=DOAS,
        )


def convert_templates(
    host: Host, *, templates: tuple[Template, ...]
) -> Generator[OperationRequest]:
    """Rename each guest and convert it into a template.

    The rename comes first so a build that stops between the two is obviously
    unfinished, and ``qm.template`` is the API's ``{vmid}/template`` endpoint --
    not ``qm set --template 1`` -- because it also turns the guest's volumes
    into base images, which is what a template is. The guest must be stopped,
    and it is: nothing in this flow ever starts one.
    """
    for template in templates:
        yield op(
            qm.config,
            name=f"Rename {template.name} to {template.template_name}",
            vmid=template.vmid,
            options=(f"name={template.template_name}",),
            sudo=SUDO,
            su=SU,
            doas=DOAS,
        )
        yield op(
            qm.template,
            name=f"Convert VM {template.vmid} to a template",
            vmid=template.vmid,
            sudo=SUDO,
            su=SU,
            doas=DOAS,
        )


#: What ``run()`` wants from a phase: a callable taking the host.
Phase = Callable[[Host], Generator[OperationRequest]]


def phases(
    todo: tuple[Template, ...],
    download: tuple[Template, ...],
    *,
    rebuild: bool,
) -> tuple[tuple[str, Phase], ...]:
    """The run as ordered phases, each applied in its own ``run()``.

    Every phase is bound to the templates it must touch, so ``--template``
    narrows all of them at once. ``--rebuild`` puts the destroy ahead of the
    create; the image download comes before the import that reads the image,
    and the import, the cloud-init work and the conversion each follow the
    phase that created the guest they name.
    """
    built: list[tuple[str, Phase]] = []
    if rebuild:
        built.append(
            (
                f"Destroying VMs {_join(template.vmid for template in todo)}",
                _bound(destroy_templates, todo),
            )
        )
    if download:
        built.append(
            (
                f"Staging {len(download)} cloud image(s)",
                _bound(stage_images, download),
            )
        )
    built.extend(
        (
            ("Creating the guests", _bound(create_guests, todo)),
            ("Importing the cloud images", _bound(import_disks, todo)),
            ("Attaching the cloud-init drives", _bound(attach_cloud_init_drives, todo)),
            ("Seeding cloud-init", _bound(seed_guests, todo)),
            ("Regenerating the cloud-init images", _bound(regenerate_seeds, todo)),
            ("Converting the guests into templates", _bound(convert_templates, todo)),
        )
    )
    return tuple(built)


def _bound(
    phase: Callable[..., Generator[OperationRequest]], templates: tuple[Template, ...]
) -> Phase:
    """Bind ``templates`` to a phase so it is a ``host``-only deploy function."""
    return functools.partial(phase, templates=templates)


def whole_flow(todo: tuple[Template, ...], *, rebuild: bool) -> Phase:
    """Every phase the apply runs as one deploy -- the shape a preview shows.

    The apply does not run this: it runs each phase in its own ``run()``, so a
    phase reads facts its predecessor already changed. A preview sends nothing,
    so the whole flow can be planned at once, and the requests that need a
    guest an earlier request creates report a plan line saying so.

    The image download is deliberately *not* here. ``files.download`` reads its
    body control-side while the request is built, so planning one would fetch
    the whole multi-gigabyte image -- a preview has to list the downloads
    instead of planning them, which is what ``main`` does.
    """

    def flow(host: Host) -> Generator[OperationRequest]:
        for _, phase in phases(todo, (), rebuild=rebuild):
            yield from phase(host)

    return flow


# --- The node, read before anything is planned -------------------------------


async def survey() -> tuple[dict[int, qm.QemuVm], tuple[Template, ...]]:
    """Read the cluster's guest list and which cloud images are already staged.

    Both reads happen on one connection, outside any deploy, and before a single
    request is materialized: the two decisions they feed -- skip a VMID the
    cluster already holds a guest at, which is where ``qm create`` would abort,
    and skip a download for an image that is already there -- have to be made
    then, because ``files.download`` fetches its body while the request is being
    built, so a post-hoc "no change" would still pay for the transfer.
    """
    templates = TEMPLATES
    host = Host.from_inventory(NODE)
    try:
        gathered = await gather_fact([host], qm.QemuVms, sudo=SUDO, su=SU, doas=DOAS)
        missing: list[Template] = []
        for template in templates:
            staged = await gather_fact([host], files.FileExists, template.path)
            if not staged[host.name]:
                missing.append(template)
    finally:
        await host.aclose()
    return gathered[host.name], tuple(missing)


def show_templates(templates: tuple[Template, ...]) -> None:
    """Print the roster this table builds: VMID, name, family and image."""
    print("== Templates ==")
    for template in templates:
        print(
            f"  {template.vmid:>6} {template.name:<10} {template.family:<7} "
            f"{template.image}"
        )


def show_guests(vms: dict[int, qm.QemuVm], label: str) -> None:
    """Print the cluster's guest inventory as read-only context."""
    print(f"\n== {label}: cluster guest inventory ==")
    if not vms:
        print("  the cluster holds no guests")
        return
    for vmid in sorted(vms):
        entry = vms[vmid]
        print(
            f"  {vmid:>6} {entry['name']:<24} {entry['status']:<10}"
            f"  {entry['node']:<12}"
            f"  mem={entry['mem_mib']:>7.1f}MiB"
            f"  bootdisk={entry['bootdisk_gib']:>6.2f}GiB"
        )


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(description="Build the demo templates on the node.")
    cli.add_argument("--apply", action="store_true", help="change the node")
    cli.add_argument(
        "--rebuild",
        action="store_true",
        help="destroy each selected VMID before rebuilding it",
    )
    cli.add_argument(
        "--template",
        dest="templates",
        action="append",
        choices=[template.name for template in TEMPLATES],
        metavar="NAME",
        help="build only this template (repeatable; default: every template)",
    )
    return cli


async def main() -> None:
    args = parser().parse_args()
    templates = selected_templates(args.templates)
    try:
        validate_inventory(INVENTORY)
        show_templates(templates)

        vms, missing = await survey()
        show_guests(vms, "Before")
        print(
            f"\nImages still to fetch: "
            f"{', '.join(t.name for t in missing) if missing else 'none'}"
        )

        # A VMID the node already holds is left alone: ``pool`` can only be
        # given at create time, so reconciling an existing guest would neither
        # finish the build nor leave the pool as the table asks.
        always = args.rebuild
        todo = (
            templates
            if always
            else tuple(t for t in templates if t.vmid not in vms)
        )
        built = tuple(t for t in templates if t.vmid in vms and not always)
        if built:
            print(
                "\nAlready built (pass --rebuild to redo): "
                + ", ".join(template.name for template in built)
            )
        download = tuple(template for template in todo if template in missing)
        if not todo:
            print("\nNothing to build.")
            return

        if not args.apply:
            if download:
                print(
                    f"\n== Images --apply would fetch ({len(download)}) ==\n"
                    + "\n".join(
                        f"  {template.image}\n    from {template.url}"
                        for template in download
                    )
                )
            plans, _, _ = await run(
                INVENTORY, whole_flow(todo, rebuild=args.rebuild), dry=True
            )
            print("\n== Preview (dry=True; nothing is sent) ==")
            print(format_plan(plans))
            print(
                "\nPreview only; pass --apply to build the listed templates. The "
                "import, cloud-init and conversion lines read 'once it exists' "
                "because a preview plans the whole flow against one snapshot of "
                "the node; the apply runs each phase on its own. Planned images "
                "are listed rather than planned, because planning a download "
                "would fetch it."
            )
            return

        for title, phase in phases(todo, download, rebuild=args.rebuild):
            print(f"\n== {title} ==")
            _, report, _ = await run(INVENTORY, phase)
            assert report is not None
            print(format_log(report))

        vms, _ = await survey()
        show_guests(vms, "After")
    except (OSError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The node is unreachable, ``qm`` or ``pvesh`` refused a command, root
        # was not available for it, or a download failed. Print the typed
        # message rather than a traceback: a half-built roster is exactly when
        # the operator needs to read what stopped the run.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
