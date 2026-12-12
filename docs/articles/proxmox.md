# Manage Proxmox with Python

`qm` is Proxmox VE's virtual-machine command. It lists a node's guests and drives every stage of a guest's life: `qm create` for the empty shell, `qm set` to import a cloud image onto the boot drive and to seed cloud-init, `qm clone` to copy a finished guest, `qm resize` to grow a drive, `qm start`/`qm stop`/`qm destroy` for power and existence, `qm snapshot`/`qm rollback` for state, and `qm template` to turn a guest into the base image every clone starts from. It runs on the Proxmox node itself, because it talks to that node's `qemu-server` sockets and needs root to do so. Three questions it cannot answer alone belong to `pvesh`, the node's REST client: which guests the whole *cluster* holds, which node the answer came from, and which VMID is free.

Reemote is a pure-Python configuration-management library: you write an ordinary Python generator that yields operations against a host, gather typed facts from the target, and await a two-phase [run](https://reemote.org/drivers/) that previews the whole plan before it changes anything. It needs no agent and no interpreter on the managed machine — only an SSH connection and a POSIX shell, or a Docker or Podman connector for throwaway containers. The examples below build an OS test lab on one real Proxmox node in the order an operator builds it. The [`qm` module](https://reemote.org/modules/qm/) is described first; `scripts/initilize_templates.py` then turns seven cloud images into seven templates; `scripts/reinitilize_hosts.py` clones them into a fleet of guests; and two read-only programs, `scripts/qm_inventory.py` and `scripts/qm_guest_report.py`, report what the node holds without changing a thing. Every mutating script previews by default and changes the node only with `--apply`, every fact is read before the plan is made, and the template build converges, so a second run over a converged node sends no commands.

## Try the canonical example first

Install Python 3.13 or newer and Docker or Podman. The connector requires you to name the CLI explicitly; there is no default.

```bash
uv venv .venv
source .venv/bin/activate
uv pip install reemote
```

Save this as `hello.py`. It is the canonical example configured for Podman. The offline pytest suite simulates the connector, and the example was also verified live with Podman. Change both `docker_cmd` values to `"docker"` if that is your local CLI.

```python
# hello.py
import asyncio

from reemote import files, format_log, format_plan, op, run

INVENTORY = [
    {
        "host": "demo0",
        "family": "Alpine",
        "connection": {
            "connector": "docker",
            "identifier": "alpine:3.20",
            "docker_cmd": "podman",
        },
    },
    {
        "host": "demo1",
        "family": "Alpine",
        "connection": {
            "connector": "docker",
            "identifier": "alpine:3.20",
            "docker_cmd": "podman",
        },
    },
]


def deploy(host):
    yield op(
        files.install,
        name="Write a greeting",
        content="Hello from reemote!\n",
        dest="/tmp/reemote-hello.txt",
        mode="0644",
    )
    yield op(
        files.install,
        name="Record the host name",
        content=f"written on {host.name}\n",
        dest="/tmp/reemote-host.txt",
        mode="0644",
    )


async def main():
    plans, report, _ = await run(INVENTORY, deploy, dry=True)
    print("== Dry run ==")
    print(format_plan(plans))
    assert report is None

    _, report, _ = await run(INVENTORY, deploy)
    print("\n== Applied ==")
    assert report is not None
    print(format_log(report))


asyncio.run(main())
```

Run it with `python hello.py`. The dry run connects to both containers and reads real state, but sends no mutating deploy commands inside them. The connector may still create, commit, and remove its temporary containers. The apply then advances through the two operations in lockstep: both hosts finish writing the greeting before either starts recording its name.

Verified output from Podman is shown below. The dry-run plan is host-major, while the apply log is step-major: both `Write a greeting` entries appear before either `Record the host name` entry.

```text
== Dry run ==
demo0: Write a greeting         [changed: content /tmp/reemote-hello.txt is absent, will install]
demo0: Record the host name     [changed: content /tmp/reemote-host.txt is absent, will install]
demo1: Write a greeting         [changed: content /tmp/reemote-hello.txt is absent, will install]
demo1: Record the host name     [changed: content /tmp/reemote-host.txt is absent, will install]

== Applied ==
demo0: Write a greeting         [changed: content /tmp/reemote-hello.txt is absent, will install]
    $ scp <files install> -> /tmp/reemote-install-2e52d4f8373a608a/content
    $ sh -c 'mkdir -p /tmp && cp /tmp/reemote-install-2e52d4f8373a608a/content /tmp/reemote-hello.txt && chmod 644 /tmp/reemote-hello.txt && rm -rf /tmp/reemote-install-2e52d4f8373a608a'
demo1: Write a greeting         [changed: content /tmp/reemote-hello.txt is absent, will install]
    $ scp <files install> -> /tmp/reemote-install-2e52d4f8373a608a/content
    $ sh -c 'mkdir -p /tmp && cp /tmp/reemote-install-2e52d4f8373a608a/content /tmp/reemote-hello.txt && chmod 644 /tmp/reemote-hello.txt && rm -rf /tmp/reemote-install-2e52d4f8373a608a'
demo0: Record the host name     [changed: content /tmp/reemote-host.txt is absent, will install]
    $ scp <files install> -> /tmp/reemote-install-8c7265455d37e471/content
    $ sh -c 'mkdir -p /tmp && cp /tmp/reemote-install-8c7265455d37e471/content /tmp/reemote-host.txt && chmod 644 /tmp/reemote-host.txt && rm -rf /tmp/reemote-install-8c7265455d37e471'
demo1: Record the host name     [changed: content /tmp/reemote-host.txt is absent, will install]
    $ scp <files install> -> /tmp/reemote-install-8c7265455d37e471/content
    $ sh -c 'mkdir -p /tmp && cp /tmp/reemote-install-8c7265455d37e471/content /tmp/reemote-host.txt && chmod 644 /tmp/reemote-host.txt && rm -rf /tmp/reemote-install-8c7265455d37e471'
```

An image identifier creates a throwaway container for each host. On close, Reemote commits it to a new image and removes the container. That makes every run start fresh; idempotence is demonstrated later against an **existing** container instead.

Unlike the throwaway-container quickstart, every example below drives one persistent Proxmox node over SSH, so a repeated run demonstrates convergence against the node's own state rather than against a container that is discarded afterwards. It also needs more privilege than a container: `qm` and `pvesh` write the node's guest table, so the login is `root` or is able to elevate to it.

## What qm does on a Proxmox node

A guest is worth thinking of as two things: a configuration file under `/etc/pve/qemu-server/` named after its VMID, and the volumes that configuration points at. `qm create` writes the first and nothing else; every property afterwards is a `qm set` key. That split explains most of what follows — a pool can only be given at create time (nothing in the configuration file records pool membership), an imported image is a one-shot import rather than a property, and converting a guest into a template rewrites the *volumes* underneath it.

The command-line recipe this article automates, run on the node itself, is short enough to follow end to end:

```bash
# 1. Create the empty guest at a pinned VMID
qm create 1001 --name alma10 --cpu host --sockets 1 --cores 2 --memory 8196 \
  --net0 virtio,bridge=vmbr0 --ostype l26 --agent 1 --pool reemote \
  --scsihw virtio-scsi-single
# 2. Import the cloud image onto the boot drive
qm set 1001 --scsi0 local-lvm:0,import-from=/mnt/pve/nfs-data/images/AlmaLinux-10-GenericCloud-latest.x86_64_v2.qcow2
# 3. Attach the cloud-init drive and seed it
qm set 1001 --ide2 local-lvm:cloudinit --boot order=scsi0 --ipconfig0 ip=dhcp \
  --nameserver 1.1.1.1 --searchdomain example.com --sshkeys /root/id_ed25519.pub \
  --ciupgrade 0 --ciuser supervisor
qm cloudinit update 1001
# 4. Convert it into a template
qm template 1001
# 5. Clone a guest from the template, grow it and start it
qm clone 1001 111 --full
qm set 111 --name alma10 --net0 virtio=BC:24:11:00:01:11,bridge=vmbr0 --delete searchdomain
qm resize 111 scsi0 32G
qm start 111
```

Five properties of that recipe decide how an automation tool has to treat it.

- **VMIDs are cluster-unique, so they must be chosen, not guessed.** `pvesh get /cluster/nextid` answers with the lowest free number, which is not the number a *script* can address twice: it changes as soon as the guest exists. Every table below pins its VMID instead.
- **The import is not a property.** After `--scsi0 local-lvm:0,import-from=…` the node records the drive as `local-lvm:vm-1001-disk-0`, so only "the drive key is absent" makes an import fire once. Re-running it would import a second volume.
- **cloud-init is a second drive plus user-data.** `ide2` with the `cloudinit` backing store is the seed; `ipconfig0`, `nameserver`, `sshkeys`, `ciuser` and the rest are the user-data written into it, and `qm cloudinit update` rewrites the seed from the configuration. Proxmox regenerates it on `qm start` too, whenever the configuration is newer than the attached image.
- **A template is a stopped guest whose volumes are base images.** `qm template` is the API endpoint that does that; `qm set --template 1` sets the flag without converting the volumes, which is what a linked clone needs.
- **A clone inherits its template's MAC.** Each template here keeps its own `BC:24:11:00:01:NN` address, so every clone is re-pointed at the MAC the router binds to the address the guest is *meant* to have. It is also why the name is set on the clone rather than on `qm clone`: the old guest still holds the name until it is destroyed.

The [qm manual page](https://pve.proxmox.com/pve-docs/qm.1.html), the [pvesh API viewer](https://pve.proxmox.com/pve-docs/api-viewer/) and the [cloud-init documentation](https://cloudinit.readthedocs.io/) cover the grammar in more detail; a step-by-step walk through the same lifecycle from a terminal is in the [Proxmox fundamentals](https://www.stephane-robert.info/en/docs/proxmox/fundamentals/) notes.

## The Reemote qm module

The [`qm` module](https://reemote.org/modules/qm/) exposes that lifecycle as seven facts and twelve operations, and it is written to the same rules as every other namespace module: facts read state, operations reconcile it, and nothing reaches the node except through the request a deploy yields.

The facts split into the cluster and one guest. `QemuVms` is the cluster's whole guest list — one `QemuVm` record per VMID carrying the node that runs it, its coarse `running`/`stopped` status, its allocated memory and its boot disk — read from `pvesh get /cluster/resources --type vm` rather than `qm list`, which answers for the local node alone. `QemuLocalNode` is the node this host is, the entry `pvesh get /cluster/status` marks `local: 1`, and it is the name a record's `node` must match for a `qm` command run here to reach the guest. `QemuNextVmId` is the cluster's next free VMID, the one allocation `qm` cannot answer locally. Then, per guest: `QemuVmStatus` reads the single `status: <qmpstatus>` line of `qm status`, a finer vocabulary than the inventory column; `QemuVmConfig` reads `qm config` into the property strings exactly as printed, drive sizes and all; `QemuVmLock` projects that same config's one `lock` key, which is how Proxmox records a backup, migration, snapshot or clone holding the guest; and `QemuVmSnapshots` reads the `qm listsnapshot` tree with its pseudo `current` leaf dropped.

The operations are `vm` (create, or destroy with `present=False`), `clone`, `state`, `config`, `disk`, `snapshot`, `rollback`, `template` and `cloudinit`, plus `suspend`, `wait` and `unlock` for the interruptions a long-running node produces. Each one reads the facts it needs and emits a command only for real drift, so a second run is silent. Four behaviours are worth knowing before you write a deploy with them.

- **A remote guest is refused, not guessed.** `qm status` and `qm config` answer nothing both for a guest that does not exist and for one on another member, so every operation asks `QemuVms` first and raises naming the node that holds the guest.
- **`run()` materializes the whole deploy against the facts as they were before it.** A `qm.config` that follows a `qm.vm` in the same deploy reads a guest that is not there yet and raises; such a flow spans two runs, or one run per phase. Only a `dry=True` preview tolerates it, reporting a plan line that names the missing input — which is why the scripts below preview the entire flow at once and then apply it phase by phase.
- **`pool` is create-only.** It is honoured by `qm.vm` on creation and ignored by the reconcile path, because no configuration key records it and `qm set` does not accept it.
- **`qm.disk` grows, never shrinks, and unlinks with `--force 1`.** Without the force, `qm disk unlink` merely drops the drive key and parks the volume as `unusedN`, freeing nothing.

## Inventory for a real Proxmox node

Every example in this article drives one real node — a standalone Proxmox VE 9 host called `reemote` at `192.168.0.20`. It runs Debian, which is the `Ubuntu` family in this inventory schema (the apt family), and every script logs in as `root`, because that is the account that owns the `/var/run/qemu-server` sockets `qm` talks to. Save an equivalent inventory as `node.json` if you want one you can edit; the scripts carry it hard-coded:

```json
[
  {
    "host": "proxmox",
    "family": "Ubuntu",
    "connection": {
      "address": "192.168.0.20",
      "username": "root",
      "known_hosts": null,
      "key_path": "~/.ssh/id_ed25519"
    }
  }
]
```

That is the *node's* inventory, and it is the same dict in all five scripts. It is deliberately not `inventory.json`: that file describes hosts reemote configures, and the node is the tool this article drives. The guests the fleet script clones get their own inventory, derived from the guest table, and it is what a deploy under test would be given.

Two cautions. The `"known_hosts": null` entry disables host-key checking and exists only because the lab node was provisioned ad hoc; on a real network, obtain the fingerprint through a trusted console, populate `~/.ssh/known_hosts` and delete the key instead. And an unprivileged login is possible but must be told to elevate: set `SUDO = True` at the top of each script, which drives every fact read and every operation through `sudo`. `qm` and `pvesh` reach the local PGD socket as the invoking user, so nothing works without one of the two.

## Runnable example index

Clone [the Reemote repository](https://github.com/kimjarvis/reemote), install its dependencies, and run the commands below from its root. Python runs on the controller, not on the Proxmox node.

```bash
git clone https://github.com/kimjarvis/reemote.git
cd reemote
uv sync --group dev
```

The five programs all live in [`scripts/`](https://github.com/kimjarvis/reemote/tree/main/scripts). Two of them change the node and preview first; the other two only read.

| Example | Changes the node | What it demonstrates |
| --- | --- | --- |
| `scripts/initilize_templates.py` | With `--apply` | `qm.vm`, `qm.disk` import, the cloud-init seed, `qm.template` |
| `scripts/reinitilize_hosts.py` | With `--apply` | `qm.clone`, `qm.config`, `qm.disk` resize, `qm.state` |
| `scripts/reinitilize_dev_hosts.py` | With `--apply` | The same rebuild for three dev guests, plus `--print-inventory` |
| `scripts/qm_inventory.py` | Never | `QemuVms`, `QemuLocalNode`, `QemuNextVmId` |
| `scripts/qm_guest_report.py` | Never | `QemuVmStatus`, `QemuVmConfig`, `QemuVmLock`, `QemuVmSnapshots` |

Run the read-only pair first: they cost nothing and they tell you what the node already holds, which is what decides whether the two build scripts have anything to do.

## Build the templates from the cloud images

A cloud image is a disk, not an installer: it boots, runs cloud-init against the seed drive Proxmox attaches, and configures itself from it. So building a template is a fixed sequence — create an empty guest, import the image as its boot drive, attach the seed, write the user-data, regenerate the seed, convert the guest — and the only thing that varies per distribution is the image URL and the handful of cloud-init options the image's own cloud-init understands.

`scripts/initilize_templates.py` builds seven of them, 1001-1007, spanning the three families the rest of the examples target: AlmaLinux 10 and CentOS Stream 9 for `RedHat`, Ubuntu 26.04, 24.04 and 22.04 for `Ubuntu`, and Alpine 3.25 and 3.22 for `Alpine`. The build constants are the recipe's own numbers:

```python
# initilize_templates.py: build-constants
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
```

The create phase yields the recipe's `qm create` line as one `qm.vm` request — `cpu`, `sockets`, `cores`, `memory`, `numa`, `net0`, `ostype`, `agent`, `scsihw`, and `pool=reemote`, which rides this request because it is accepted nowhere else.

The import is a `qm.disk` request rather than a configuration key, because an import bootstraps a volume once:

```python
# initilize_templates.py: import_disks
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
```

The `0` in `local-lvm:0,import-from=…` asks the storage to size the new volume from the image, and Proxmox converts the qcow2 into an LVM volume on the way. The node then reads the drive back as `local-lvm:vm-1001-disk-0`, so the request fires only while the `scsi0` key is absent and reports no change afterwards.

The seed drive is attached the same way, for the same reason:

```python
# initilize_templates.py: attach_cloud_init_drives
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
```

`ide2` with the `cloudinit` backing store is the volume Proxmox fills with the user-data and meta-data the guest reads on boot. It is a second `qm.disk` request and not a `qm.config` key because it is allocated by the storage, exactly like the imported disk.

The user-data itself is one `qm.config` request per template, and it is where the family differences live:

```python
# initilize_templates.py: seed_guests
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
```

`boot=order=scsi0` is the recipe's `--boot`, whose value is itself a property string. Everything shared — the DHCP addressing, the nameserver, the search domain and the SSH key — is spelled identically for all three families; only `CLOUD_INIT_USER_DATA` differs. The Ubuntu image is given `ciuser=supervisor` and nothing else, so it keeps PVE's default and upgrades packages on first boot; both Enterprise Linux images say `ciupgrade=0`, and the Alpine image says it too but names no `ciuser`, because its cloud-init already creates the `alpine` login. Because these are configuration keys, a repeat run compares them against `qm config` and reports no change.

`qm cloudinit update` follows, in a phase of its own, and it is the one *request* in the module rather than a reconciliation: Proxmox records the values a seed was generated from in a `[special:cloudinit]` section that `qm config` does not print, so no fact can say the seed is stale.

The last phase renames the guest and converts it:

```python
# initilize_templates.py: convert_templates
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
```

The rename comes first so a build interrupted between the two steps is obviously unfinished, and `qm.template` is used rather than `qm set --template 1` because only the endpoint turns the guest's volumes into base images. The guest must be stopped, and it is: nothing in this flow ever starts a template.

Preview the whole build, then apply it phase by phase:

```bash
uv run python scripts/initilize_templates.py
uv run python scripts/initilize_templates.py --apply
```

The preview sends nothing and lists the images it would fetch, because `files.download` reads its body while the request is built — planning a download would fetch it. The apply runs each phase in its own `run()`, so the import, the seeding and the conversion each read the guest the previous phase created. `--template NAME` narrows the run to one entry of the table, and `--rebuild` destroys the selected VMIDs first. A template the node already holds is skipped rather than reconciled, since `pool` cannot be re-applied; a second apply prints that every template is already built and sends nothing.

## Clone the templates into a fleet

A template exists so that a guest can be made from it in seconds, and that is what turns a template build into a test environment. `scripts/reinitilize_hosts.py` builds seven guests, 111-117, one per template, with the VMID equal to the last octet of the address the guest answers on: `alma10` is VMID 111 on `192.168.0.111`, `alpine322` is VMID 117 on `192.168.0.117`. Each entry of the table carries the template it clones, the MAC the router binds to its address, and the family its inventory entry will declare.

The inventory for those guests is derived from the same table, so the file and the VMs cannot disagree:

```python
# reinitilize_hosts.py: guest_inventory
def guest_inventory() -> list[dict]:
    """The ``inventory.json`` roster this table implies, validated on the way out.

    Everything a host entry needs comes from the guest it describes -- the name
    and family directly, the address from its MAC, the login user from the
    family -- so the file and the VMs cannot disagree.
    """
    inventory = [
        {
            "host": guest.name,
            "family": guest.family,
            "connection": {
                "address": f"{NETWORK}.{octet(guest.mac)}",
                "username": USERS[guest.family],
                "known_hosts": None,
                "key_path": KEY_PATH,
            },
        }
        for guest in GUESTS
    ]
    validate_inventory(inventory)
    return inventory
```

The address comes from the MAC's last two octets, and the login from the family — `supervisor` on the RedHat and Ubuntu images, `alpine` on the Alpine ones. `--print-inventory` prints exactly that document and exits, without connecting at all, so it can be redirected into the file a deploy under test will read.

Each guest is a full clone of its template at the pinned VMID:

```python
# reinitilize_hosts.py: clone_templates
def clone_templates(
    host: Host, *, guests: tuple[Guest, ...]
) -> Generator[OperationRequest]:
    """Clone each template to the guest's pinned VMID.

    The name stays out of the clone on purpose: ``qm.clone`` refuses a name
    another guest on the node holds, and the facts this phase reads were taken
    before the destroy phase ran. ``configure_guests`` names each clone once the
    guest it replaces is gone, from the same table. A VMID the node still holds
    reports no change rather than re-cloning over it.
    """
    for guest in guests:
        yield op(
            qm.clone,
            name=f"Clone VM {guest.template} as {guest.name}",
            vmid=guest.vmid,
            template=guest.template,
            full=True,
            sudo=SUDO,
            su=SU,
            doas=DOAS,
        )
```

`full=True` copies the base image instead of sharing it, which is what a lab wants: a guest can be broken and rebuilt without touching the template or its siblings. The name is deliberately left to the next phase, because `qm clone` refuses a name another guest on the node holds and, until the destroy phase has run, the guest being replaced still holds it. A VMID the node already holds reports no change rather than re-cloning over the guest.

Then each clone is named, wired and grown, with the two loops ordered so every guest is configured before any is resized:

```python
# reinitilize_hosts.py: configure_guests
def configure_guests(
    host: Host, *, guests: tuple[Guest, ...]
) -> Generator[OperationRequest]:
    """Name each clone, bind its MAC, drop its search domain, grow its disk.

    Two loops rather than one guest at a time, because a phase applies its
    requests in order: every guest is configured and resized while it is still
    stopped, and ``start_guests`` brings them up afterwards, which is the order
    the recipe uses and the one ``qm set`` is happiest with. ``net0`` is spelled
    exactly as ``qm config`` prints it, so the second run of this script finds no
    drift -- and ``searchdomain`` is deleted in the same command, since it is what
    turns the guest's cloud-init hostname into an FQDN.
    """
    for guest in guests:
        yield op(
            qm.config,
            name=f"Name and wire {guest.name}",
            vmid=guest.vmid,
            options=(
                f"name={guest.name}",
                f"net0=virtio={guest.mac},bridge={BRIDGE}",
            ),
            delete_keys=DROP_KEYS,
            sudo=SUDO,
            su=SU,
            doas=DOAS,
        )
    for guest in guests:
        yield op(
            qm.disk,
            name=f"Grow {guest.name} to {DISK_SIZE}",
            vmid=guest.vmid,
            drive=DRIVE,
            size=DISK_SIZE,
            sudo=SUDO,
            su=SU,
            doas=DOAS,
        )
```

`net0` is spelled exactly as `qm config` prints it so a second run finds no drift, and re-pointing it is what gives the clone the address the router binds. `delete_keys=("searchdomain",)` removes the search domain the template was seeded with, which is what turns the guest's cloud-init hostname into a short name instead of an FQDN; on Enterprise Linux, whose cloud-init prefers the FQDN, that matters — without it `alma10` answers as `alma10.example.com`. The resize requests the absolute total, and the operation sends the difference, so a 10G base image becomes 32G once and then reports no change.

Two phases have no snippet worth its lines: the destroy phase yields `qm.vm` with `present=False, purge=True` for every selected VMID — `qm destroy --purge`, which also frees each name — and the start phase yields `qm.state` with `running=True`. The destroy phase is what makes the run a rebuild rather than a check: it erases every in-guest change on the selected guests, which is exactly what a test lab wants and the reason the default run is a preview.

```bash
uv run python scripts/reinitilize_hosts.py
uv run python scripts/reinitilize_hosts.py --apply
uv run python scripts/reinitilize_hosts.py --apply --guest alma10
```

`--guest NAME` (repeatable) narrows every phase at once, so a single guest is redone without touching the other six. `--reseed` adds a stop phase ahead of the start, which is the only way to force a running guest to rebuild its cloud-init seed. Once the guests are up they answer SSH a few seconds after `qm start` returns, because cloud-init finishes their network configuration on boot.

`scripts/reinitilize_dev_hosts.py` is the same program for a smaller fleet: three guests, 119-121, one per family, cloned from templates 1006, 1003 and 1001. It is the roster `dev_inventory.json` describes, and it is what the last section of this article uses.

## Read the cluster before you touch it

Both build scripts start by asking the node what it already holds, because that answer decides what they do: an existing guest is skipped, a missing image is downloaded, a VMID that is taken is not cloned over. The two read-only programs below ask the same questions and stop there — no operations, no `--apply`, nothing written.

`scripts/qm_inventory.py` gathers the three cluster-wide facts and prints them:

```python
# qm_inventory.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read a Proxmox cluster's guest inventory, changing nothing on the node.

This is the read-only companion to ``scripts/initilize_templates.py`` and
``scripts/reinitilize_hosts.py``, which build and rebuild guests. Nothing here
is an operation: the program gathers three facts, prints them and exits, so it
is safe to run against a node somebody else is using.

The three facts answer the questions a ``qm`` operator asks before changing
anything.

``QemuVms`` is the cluster's whole guest list: one record per VMID carrying the
node that runs the guest, the coarse ``running``/``stopped`` status, the
allocated memory (the listing's ``maxmem``) and the boot disk (``maxdisk``).
It comes from ``pvesh get /cluster/resources --type vm`` rather than ``qm
list``, which answers for the local node alone -- so on a cluster whose guests
all live elsewhere the ``qm list`` reading would be an empty one.

``QemuLocalNode`` is the node this host is: ``pvesh get /cluster/status`` marks
the node whose ``pveshd`` answered with ``local: 1``, and that name is what a
record's ``node`` has to match for a ``qm status``/``qm config`` run here to
reach the guest. A standalone node answers with its own single, local entry, so
the rule holds with no cluster at all.

``QemuNextVmId`` is the only allocation ``qm`` cannot answer locally, so it also
comes from ``pvesh`` (``get /cluster/nextid``). It is a *prediction*, not a
reservation: the template and fleet scripts pin their VMIDs instead, because a
guest a script could not name twice could never be rebuilt.

The two halves of the inventory are what the other scripts gate on. A VMID the
cluster already holds is skipped by the template build, since ``qm create``
collides cluster-wide and ``pool`` can only be given at create time; a guest on
another node is refused by every operation, because each ``qm`` command acts on
the node it runs on. This program prints both, so the reason a build skipped or
refused something is visible before anything is sent.

The inventory is hard-coded: one host, the node itself, logged in as ``root``.
It is the same inventory the three operational scripts carry -- edit the
address, user and key path for your own node. ``qm`` and ``pvesh`` reach the
local PGD socket as the invoking user, and ``root`` is the login that owns the
``/var/run/qemu-server`` sockets, so nothing is elevated here; an unprivileged
login must set ``SUDO = True``.

Run it with::

    uv run python scripts/qm_inventory.py
    uv run python scripts/qm_inventory.py --json
"""

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    gather_fact,
    qm,
    validate_inventory,
)

#: The one host this script reads. The node runs Debian with Proxmox VE, which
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

# ``qm`` and ``pvesh`` need root on a PVE node, and the login above is root, so
# nothing is elevated. An unprivileged login must set ``SUDO = True``: the
# module's own documentation drives every fact and operation that way.
SUDO = False
SU = False
DOAS = False


@dataclass(frozen=True)
class Cluster:
    """The three cluster-wide facts, gathered once.

    Attributes:
        node: The local node's name, as ``pvesh get /cluster/status`` marks it.
        next_vmid: The VMID the cluster would hand out next.
        vms: Every QEMU guest in the cluster, keyed by VMID.
    """

    node: str
    next_vmid: int
    vms: dict[int, qm.QemuVm]

    @property
    def local(self) -> dict[int, qm.QemuVm]:
        """The guests a ``qm`` command on this host can reach."""
        return {
            vmid: vm for vmid, vm in self.vms.items() if vm["node"] == self.node
        }

    @property
    def remote(self) -> dict[int, qm.QemuVm]:
        """The guests the cluster lists and every operation here refuses."""
        return {
            vmid: vm for vmid, vm in self.vms.items() if vm["node"] != self.node
        }


async def collect(host: Host) -> Cluster:
    """Gather the three facts on one connection.

    ``gather_fact`` is the library's own fan-out -- one fact across many hosts,
    keyed by host name -- and with a single host it is the same read a driver
    memoizes. Every keyword is forwarded to the fact's ``process``, which is
    where the escalation spelling has to match. The caller owns the connection:
    nothing here opens or closes it.
    """
    vms = (
        await gather_fact([host], qm.QemuVms, sudo=SUDO, su=SU, doas=DOAS)
    )[host.name]
    node = (
        await gather_fact([host], qm.QemuLocalNode, sudo=SUDO, su=SU, doas=DOAS)
    )[host.name]
    next_vmid = (
        await gather_fact([host], qm.QemuNextVmId, sudo=SUDO, su=SU, doas=DOAS)
    )[host.name]
    return Cluster(node=node, next_vmid=next_vmid, vms=vms)


def as_document(cluster: Cluster) -> list[dict]:
    """Every guest as a JSON-ready row, in VMID order."""
    return [
        {
            "vmid": vmid,
            "node": vm["node"],
            "name": vm["name"],
            "status": vm["status"],
            "mem_mib": round(vm["mem_mib"], 1),
            "bootdisk_gib": round(vm["bootdisk_gib"], 2),
        }
        for vmid, vm in sorted(cluster.vms.items())
    ]


def render(cluster: Cluster) -> str:
    """The cluster as a table, framed by the local node and the next free VMID."""
    local, remote = len(cluster.local), len(cluster.remote)
    lines = [
        f"== node {cluster.node}: {local} local guest(s), {remote} on another node =="
    ]
    if not cluster.vms:
        lines.append("  the cluster holds no guests")
    for vmid, vm in sorted(cluster.vms.items()):
        lines.append(
            f"  {vmid:>6} {vm['name']:<24} {vm['status']:<10}"
            f"  {vm['node']:<12}"
            f"  mem={vm['mem_mib']:>7.1f}MiB"
            f"  bootdisk={vm['bootdisk_gib']:>6.2f}GiB"
        )
    if cluster.vms:
        memory = sum(vm["mem_mib"] for vm in cluster.vms.values())
        disk = sum(vm["bootdisk_gib"] for vm in cluster.vms.values())
        lines.append(f"  total: {memory:.1f}MiB memory, {disk:.2f}GiB boot disk")
    lines.append(f"  next free VMID: {cluster.next_vmid}")
    return "\n".join(lines)


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(description="Read the Proxmox cluster inventory.")
    cli.add_argument(
        "--json", action="store_true", help="print the guest rows as JSON"
    )
    return cli


async def main() -> None:
    args = parser().parse_args()
    try:
        validate_inventory(INVENTORY)
        host = Host.from_inventory(NODE)
        try:
            cluster = await collect(host)
        finally:
            await host.aclose()
    except (OSError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError, ValueError) as exc:
        # The node is unreachable, ``qm`` or ``pvesh`` refused a command, or the
        # tool answered something no fact could parse. Print the typed message
        # rather than a traceback: this is a read, so nothing is half-done.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.json:
        print(json.dumps(as_document(cluster), indent=2))
    else:
        print(render(cluster))


if __name__ == "__main__":
    asyncio.run(main())
```

Run it against the node:

```bash
uv run python scripts/qm_inventory.py
```

On the lab node at the time of writing it printed this:

```text
== node reemote: 12 local guest(s), 0 on another node ==
     111 Copy-of-VM-alma10-Template stopped     reemote       mem= 8196.0MiB  bootdisk= 10.00GiB
     112 Copy-of-VM-centos9-Template stopped     reemote       mem= 8196.0MiB  bootdisk=  0.00GiB
     119 dev-alpine325            running     reemote       mem= 8196.0MiB  bootdisk= 32.00GiB
     120 dev-ubuntu26             running     reemote       mem= 8196.0MiB  bootdisk= 32.00GiB
     121 dev-alma10               running     reemote       mem= 8196.0MiB  bootdisk= 32.00GiB
    1001 alma10-Template          stopped     reemote       mem= 8196.0MiB  bootdisk= 10.00GiB
    1002 centos9-Template         stopped     reemote       mem= 8196.0MiB  bootdisk= 10.00GiB
    1003 ubuntu26-Template        stopped     reemote       mem= 8196.0MiB  bootdisk=  3.50GiB
    1004 ubuntu24-Template        stopped     reemote       mem= 8196.0MiB  bootdisk=  3.50GiB
    1005 ubuntu22-Template        stopped     reemote       mem= 8196.0MiB  bootdisk=  2.20GiB
    1006 alpine325-Template       stopped     reemote       mem= 8196.0MiB  bootdisk=  0.44GiB
    1007 alpine322-Template       stopped     reemote       mem= 8196.0MiB  bootdisk=  0.35GiB
  total: 98352.0MiB memory, 135.99GiB boot disk
  next free VMID: 100
```

Three things in that transcript are worth reading. Every guest reports the memory and boot disk it is *configured* with, even the stopped templates — `maxmem` and `maxdisk` come from the cluster listing, where `qm list` would print `0` for memory until a guest runs. The two guests at 111 and 112 are not part of the roster this article builds: their `Copy-of-VM-…` names read like a manual clone test, and seeing them before a build decides what to skip is exactly what this read is for. And the next free VMID is `100`, not `113`: `pvesh get /cluster/nextid` answers with the lowest free number, which is the reason every table in this article pins its VMIDs instead of asking.

`--json` prints the same rows as a document, which is what a script that wanted to consume them would parse.

The two properties that make the program safe are worth naming, because they are what the build scripts rely on. `QemuVms` is the *cluster's* list, not the node's, so a guest on another member is visible and not silently absent; and `QemuLocalNode` is compared against each record's `node`, so "visible" and "reachable from here" are never confused. On a standalone node the two always agree, which is why the count above reads `0 on another node`.

## Check that the test fleet is up

`scripts/qm_guest_report.py` is the per-guest half. It reads the cluster inventory once, then the four per-node facts of every guest that lives locally:

```python
# qm_guest_report.py
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Report on named guests of a Proxmox node, changing nothing on it.

``scripts/qm_inventory.py`` reads the cluster as a whole. This is the per-guest
half: it answers what one VMID is, whether it is the guest you think it is, and
whether it is ready to be tested against -- again with facts only, so it is safe
to run on a node somebody else is using.

The four per-guest facts are deliberately separate reads, because they disagree
about what "no answer" means and the operations rely on that.

``QemuVmStatus`` is the single ``status: <qmpstatus>`` line of ``qm status``,
which is the finer runtime vocabulary the inventory's coarse column does not
carry: ``prelaunch``, ``paused``, ``suspended`` and ``stoprequest`` all still
mean a QEMU process exists. ``QemuVmConfig`` is ``qm config`` parsed into the
property strings exactly as printed -- sorted keys, no ``digest``, a drive's
``size=`` intact -- so it is the drive and the hardware as the node renders
them. ``QemuVmLock`` projects that same config's one ``lock`` key, which is how
Proxmox records a running backup, migration, snapshot or clone task; a guest
holding one refuses most work. ``QemuVmSnapshots`` is ``qm listsnapshot`` in
tree order with the pseudo ``current`` leaf dropped, so it lists exactly the
names ``qm snapshot``/``qm rollback`` accept.

All four answer for the *local* node only: ``qm status`` on a guest that lives
on another member prints nothing, which is indistinguishable from a guest that
does not exist. So the cluster inventory is read first, and a VMID the cluster
lists on another node is reported by the node that holds it and not read at all.
That is the same rule the module's operations apply when they refuse a remote
guest instead of guessing.

The guest roster defaults to the three dev guests ``dev_inventory.json``
describes -- 119 ``dev-alpine325``, 120 ``dev-ubuntu26`` and 121 ``dev-alma10``
-- the small one-guest-per-family fleet cloned from templates 1006, 1003 and
1001. ``--vmid`` picks other VMIDs instead. ``--check`` turns the report into a
gate: it exits nonzero unless every guest it was asked about is present in the
cluster, local to this node, running, unlocked and holding a ``scsi0`` drive --
which is what "the test fleet is up" means for the article's last example.

The inventory is hard-coded: one host, the node itself, logged in as ``root``.
It is the same inventory ``scripts/initilize_templates.py``,
``scripts/reinitilize_hosts.py`` and ``scripts/reinitilize_dev_hosts.py`` carry.
``qm`` and ``pvesh`` reach the local PGD socket as the invoking user, and
``root`` is the login that owns the ``/var/run/qemu-server`` sockets, so nothing
is elevated; an unprivileged login must set ``SUDO = True``.

Run it with::

    uv run python scripts/qm_guest_report.py
    uv run python scripts/qm_guest_report.py --check
    uv run python scripts/qm_guest_report.py --vmid 111 --vmid 112
"""

import argparse
import asyncio
import sys
from collections.abc import Iterable
from dataclasses import dataclass

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    gather_fact,
    qm,
    validate_inventory,
)

#: The one host this script reads. The node runs Debian with Proxmox VE, which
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

# ``qm`` and ``pvesh`` need root on a PVE node, and the login above is root, so
# nothing is elevated. An unprivileged login must set ``SUDO = True``: the
# module's own documentation drives every fact and operation that way.
SUDO = False
SU = False
DOAS = False

#: The default roster: the three dev guests, one per OS family.
VMIDS = (119, 120, 121)

#: The boot drive the templates imported their cloud image onto, and the key
#: ``--check`` insists on -- an unattached drive is not a test target.
DRIVE = "scsi0"


@dataclass(frozen=True)
class GuestReport:
    """One guest, as the cluster inventory and four per-node facts describe it.

    Attributes:
        vmid: The VMID that was asked about.
        name: The guest name, from the cluster inventory or ``VM <vmid>``.
        node: The node that runs the guest, or ``None`` when it is absent.
        status: ``qm status``'s QMP status, or ``None`` when it was not read.
        lock: The lock the guest holds, if any.
        snapshots: The snapshot names, oldest first, or ``None`` when unread.
        config: ``qm config``'s keys, or ``None`` when it was not read.
    """

    vmid: int
    name: str
    node: str | None
    status: str | None = None
    lock: str | None = None
    snapshots: list[str] | None = None
    config: dict[str, str] | None = None

    @property
    def present(self) -> bool:
        """Whether the cluster inventory lists this VMID at all."""
        return self.node is not None

    @property
    def readable(self) -> bool:
        """Whether the per-node facts were read, which needs a local guest."""
        return self.status is not None

    @property
    def problems(self) -> tuple[str, ...]:
        """Why this guest is not a usable test target, in the order worth reading."""
        if self.node is None:
            return (f"VM {self.vmid} is not in the cluster inventory",)
        if self.status is None:
            reason = (
                f"VM {self.vmid} lives on node {self.node}, which this host "
                "cannot read"
            )
            return (reason,)
        found: list[str] = []
        if self.status != "running":
            found.append(f"status is {self.status} rather than running")
        if self.lock:
            found.append(f"holds the {self.lock} lock")
        if self.config is not None and DRIVE not in self.config:
            found.append(f"has no {DRIVE} drive")
        return tuple(found)

    def render(self) -> str:
        """This guest as an indented block: what it is, and what it is made of."""
        lines = [f"== VM {self.vmid} ({self.name}) =="]
        if not self.present:
            lines.append("  not in the cluster inventory")
            return "\n".join(lines)
        if not self.readable:
            lines.append(f"  listed on node {self.node}, which this host cannot read")
            return "\n".join(lines)
        config = self.config or {}
        lock = f"  lock: {self.lock}" if self.lock else ""
        lines.append(f"  node:      {self.node}")
        lines.append(f"  status:    {self.status}{lock}")
        lines.append(
            f"  cpu:       {config.get('cores', 'unset')} core(s), "
            f"{config.get('memory', 'unset')}MiB"
        )
        lines.append(f"  {DRIVE}:     {config.get(DRIVE, 'unattached')}")
        lines.append(f"  net0:      {config.get('net0', 'unset')}")
        snapshots = ", ".join(self.snapshots or ()) or "none"
        lines.append(f"  snapshots: {snapshots}")
        return "\n".join(lines)


async def collect(
    host: Host, vmids: Iterable[int] = VMIDS
) -> tuple[GuestReport, ...]:
    """Read the cluster once, then the four per-node facts of every local guest.

    The cluster inventory is what tells a local guest from a remote one, and it
    is read with the same ``QemuLocalNode`` comparison the operations use. A
    remote guest is reported and not read: ``qm status`` would answer nothing for
    it, which is the answer an absent guest gives too.
    """
    local = (
        await gather_fact([host], qm.QemuLocalNode, sudo=SUDO, su=SU, doas=DOAS)
    )[host.name]
    inventory = (
        await gather_fact([host], qm.QemuVms, sudo=SUDO, su=SU, doas=DOAS)
    )[host.name]

    reports: list[GuestReport] = []
    for vmid in vmids:
        row = inventory.get(vmid)
        if row is None:
            reports.append(GuestReport(vmid=vmid, name=f"VM {vmid}", node=None))
            continue
        if row["node"] != local:
            reports.append(GuestReport(vmid=vmid, name=row["name"], node=row["node"]))
            continue
        status = (
            await gather_fact(
                [host], qm.QemuVmStatus, vmid, sudo=SUDO, su=SU, doas=DOAS
            )
        )[host.name]
        lock = (
            await gather_fact(
                [host], qm.QemuVmLock, vmid, sudo=SUDO, su=SU, doas=DOAS
            )
        )[host.name]
        snapshots = (
            await gather_fact(
                [host], qm.QemuVmSnapshots, vmid, sudo=SUDO, su=SU, doas=DOAS
            )
        )[host.name]
        config = (
            await gather_fact(
                [host], qm.QemuVmConfig, vmid, sudo=SUDO, su=SU, doas=DOAS
            )
        )[host.name]
        reports.append(
            GuestReport(
                vmid=vmid,
                name=row["name"],
                node=row["node"],
                status=status,
                lock=lock,
                snapshots=snapshots,
                config=config,
            )
        )
    return tuple(reports)


def render(reports: Iterable[GuestReport]) -> str:
    """Every report as one block per guest, separated by a blank line."""
    return "\n\n".join(report.render() for report in reports)


def check(reports: Iterable[GuestReport]) -> int:
    """Print every problem found and return 0 only when there was none."""
    checked = 0
    problems = 0
    for report in reports:
        checked += 1
        for problem in report.problems:
            problems += 1
            print(f"FAIL: {report.name} (VM {report.vmid}): {problem}")
    print(f"\n{checked} guest(s) checked, {problems} problem(s)")
    return 1 if problems else 0


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(description="Report on the guests of the node.")
    cli.add_argument(
        "--vmid",
        dest="vmids",
        action="append",
        type=int,
        metavar="N",
        help="report on this VMID (repeatable; default: the dev guests 119-121)",
    )
    cli.add_argument(
        "--check",
        action="store_true",
        help="exit nonzero unless every guest is present, local, running and "
        "unlocked, with its scsi0 drive attached",
    )
    return cli


async def main() -> None:
    args = parser().parse_args()
    vmids = tuple(args.vmids) if args.vmids else VMIDS
    try:
        validate_inventory(INVENTORY)
        host = Host.from_inventory(NODE)
        try:
            reports = await collect(host, vmids)
        finally:
            await host.aclose()
    except (OSError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError, ValueError) as exc:
        # The node is unreachable, ``qm`` or ``pvesh`` refused a command, or the
        # tool answered something no fact could parse. Print the typed message
        # rather than a traceback: this is a read, so nothing is half-done.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(render(reports))
    if args.check:
        raise SystemExit(check(reports))


if __name__ == "__main__":
    asyncio.run(main())
```

```bash
uv run python scripts/qm_guest_report.py
```

```text
== VM 119 (dev-alpine325) ==
  node:      reemote
  status:    running
  cpu:       2 core(s), 8196MiB
  scsi0:     local-lvm:vm-119-disk-0,size=32G
  net0:      virtio=BC:24:11:00:01:19,bridge=vmbr0
  snapshots: none

== VM 120 (dev-ubuntu26) ==
  node:      reemote
  status:    running
  cpu:       2 core(s), 8196MiB
  scsi0:     local-lvm:vm-120-disk-0,size=32G
  net0:      virtio=BC:24:11:00:01:20,bridge=vmbr0
  snapshots: none

== VM 121 (dev-alma10) ==
  node:      reemote
  status:    running
  cpu:       2 core(s), 8196MiB
  scsi0:     local-lvm:vm-121-disk-0,size=32G
  net0:      virtio=BC:24:11:00:01:21,bridge=vmbr0
  snapshots: none
```

The `scsi0` value is the drive as `qm config` renders it, `size=` included, which is what the resize operation reads; `net0` is the MAC the clone was re-pointed at, which is the one thing worth checking by eye. A guest the cluster lists on another node is reported by that node and not read at all, because `qm status` would answer nothing for it — the same ambiguity the operations refuse.

`--check` turns the report into a gate for the environment itself:

```bash
uv run python scripts/qm_guest_report.py --check
```

```text
3 guest(s) checked, 0 problem(s)
```

It exits nonzero unless every guest it was asked about is present in the cluster inventory, local to this node, running, unlocked and holding its `scsi0` drive. That is the definition of "the test fleet is up": a stopped guest, one left `lock`ed by an interrupted backup, or one still on the node that holds it all fail, and each failure names the guest and the reason. `--vmid 111 --vmid 112` reports on other guests, which is how you inspect a single member of the roster before rebuilding it.

## Build the test environment end to end

The whole lab, from cloud images to a checked fleet, is three commands. Preview each first — every script's default run is a preview, and the template build's preview lists the images it would download.

<!-- initial-workflow -->

```bash
uv run python scripts/initilize_templates.py --apply
uv run python scripts/reinitilize_hosts.py --apply
uv run python scripts/qm_guest_report.py --check
```

The first command builds the seven templates, the second clones and starts the seven guests, and the third proves that the fleet is present, local, running, unlocked and holding its drives. Rebuild the fleet at any time with the second command alone: it destroys each pinned VMID and re-clones it, so the guests come back with none of the changes a test made in them.

The template build converges, and the check is read-only, so this repeat is a no-op:

<!-- converged-workflow -->

```bash
uv run python scripts/initilize_templates.py --apply
uv run python scripts/qm_guest_report.py --check
```

The second template build reports every template as already built and sends nothing, and the check still passes. The fleet script is deliberately absent from that list: it is a rebuild, not a reconciliation, and a converged rerun would destroy the guests it had just started.

What the fleet is *for* is the next question. Three guests, one per family, on known addresses, with cloud-init having configured their network and their logins, are a target an application or a procedure can be tested against before it reaches production: the same requests go to `supervisor@192.168.0.119` on Alpine, `192.168.0.120` on Ubuntu and `192.168.0.121` on AlmaLinux, and a deploy that installs a package, writes a unit and starts a service proves itself against all three package managers. `scripts/reinitilize_dev_hosts.py --print-inventory` emits exactly that roster as JSON, which is the inventory such a deploy reads; how a deploy is written is the subject of the [guide](https://reemote.org/guide/).

To break one guest without touching the rest, rebuild it alone:

```bash
uv run python scripts/reinitilize_dev_hosts.py --apply --guest dev-alma10
```

## Test the examples

Every runnable example in this article is exercised offline. The focused suite imports both read-only programs, drives their facts through a simulated host, checks that the article's scripts are byte-for-byte the files the tests import, that every excerpt really is a verbatim extract of the script it names, and that the inventory fence is the dict the scripts carry:

```bash
uv run pytest -q tests/test_proxmox_article_examples.py
```

The simulated host answers the seven `qemu_*` facts directly, so the suite proves the reporting logic, the remote-guest rule and the `--check` gate without an SSH connection or a Proxmox node. The mutating scripts have their own suites, and both were applied against the node described here.

## Further information

- The [qm manual page](https://pve.proxmox.com/pve-docs/qm.1.html) documents every subcommand and option this article uses, including the ones the module deliberately does not wrap.
- The [Proxmox API viewer](https://pve.proxmox.com/pve-docs/api-viewer/) is where `pvesh` gets its paths: `/cluster/resources`, `/cluster/status` and `/cluster/nextid` are the three the facts read.
- The [Proxmox fundamentals](https://www.stephane-robert.info/en/docs/proxmox/fundamentals/) notes walk through the same guest lifecycle from a terminal, which is the manual equivalent of the first script here.
- [cloud-init](https://cloudinit.readthedocs.io/) explains what the seed drive is read by, and why the same user-data behaves differently on the three families.
- Reemote's own references: the [`qm` module](https://reemote.org/modules/qm/), the [driver and two-phase run](https://reemote.org/drivers/), the [guide](https://reemote.org/guide/) and the [SSH connector](https://reemote.org/connectors/ssh/).

## References

### Proxmox background

- [qm — Proxmox VE virtual machine commands](https://pve.proxmox.com/pve-docs/qm.1.html)
- [Proxmox VE API viewer](https://pve.proxmox.com/pve-docs/api-viewer/)
- [Proxmox VE administration guide](https://pve.proxmox.com/pve-docs/)
- [Proxmox fundamentals](https://www.stephane-robert.info/en/docs/proxmox/fundamentals/)
- [cloud-init documentation](https://cloudinit.readthedocs.io/)

- Reemote documentation: <https://reemote.org/>
- Source: <https://github.com/kimjarvis/reemote/tree/main>
- Install: `pip install reemote` (Python 3.13+)
- License: EPL-2.0
- Discord: [https://discord.gg/de8MqzA3E](https://discord.gg/de8MqzA3E)

## Implementation summary

The Proxmox workflow is now a set of ordinary Python programs in [`scripts/`](https://github.com/kimjarvis/reemote/tree/main/scripts), each of which carries the node's inventory as a dict and drives the [`qm` module](https://reemote.org/modules/qm/) over one SSH connection. `initilize_templates.py` builds cloud-init templates from seven images across the RedHat, Ubuntu and Alpine families: `qm.vm` creates the empty guest including the create-only pool, two `qm.disk` requests import the image onto `scsi0` and attach the `ide2` seed drive, `qm.config` writes boot order, networking, nameserver, search domain, the SSH key and the family's own user-data, `qm.cloudinit` regenerates the seed, and `qm.template` converts the stopped guest into a base image. `reinitilize_hosts.py` turns those templates into a fleet: `qm.vm` with `present=False` clears each pinned VMID, `qm.clone` re-clones it, `qm.config` names and re-points it at the MAC its address is bound to while deleting the search domain, `qm.disk` grows it to 32G, and `qm.state` starts it. `reinitilize_dev_hosts.py` is the same rebuild for the three-guest dev fleet, and prints the inventory it implies.

The read half is two fact-only programs. `qm_inventory.py` gathers `QemuVms`, `QemuLocalNode` and `QemuNextVmId` and prints the cluster's guests with the node each lives on, the totals and the next free VMID. `qm_guest_report.py` reads the cluster inventory once and then `QemuVmStatus`, `QemuVmConfig`, `QemuVmLock` and `QemuVmSnapshots` for every guest that is local, skipping a guest the cluster lists elsewhere instead of misreading its silence as absence; its `--check` mode exits nonzero unless the whole requested fleet is present, local, running, unlocked and holding a boot drive. Neither program yields an operation, so neither can change the node.

The discipline that makes the pair reproducible is the one the module was built around: facts are read before a plan is made, so a mutating script either spans one `run()` per phase or refreshes the facts it needs; ambiguous answers are refused rather than guessed, which is why a remote guest raises and an unreadable `pvesh` answer raises instead of reading as an empty cluster; and create-only properties such as `pool` are honoured once and never reconciled. The result is a lab that can be rebuilt from nothing with two commands and verified with a third, on one node, from a controller that never gets a Python interpreter on the Proxmox host.
