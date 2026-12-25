# Automate a Proxmox Lab with Python

A procedure that works on one Linux distribution has a habit of failing on another. The package that carries a service on Ubuntu may be named differently on AlmaLinux, the unit file it drops may live somewhere else on Alpine, and a rule that survives a reboot on one family disappears on the next. The only reliable way to find out is to run the procedure against a machine of each family — and to be able to throw those machines away and start again, because a test that leaves a host in a state nobody wants to debug is a test that stops being run. That is a lab, and a lab is worth automating.

Proxmox VE is a hypervisor that runs on a server, and `qm` is the command its node uses to create, clone, start and destroy guests. 

Reemote is a pure-Python configuration-management library that drives it from Python: you write an ordinary Python generator that yields operations against a host, gather typed facts from the target, and await a two-phase [run](https://reemote.org/drivers/) that previews the whole plan before it changes anything. Nothing has to be installed on the managed machine — an SSH connection and a POSIX shell are enough. This article builds that lab on one real Proxmox node, in the order an operator would: templates prepared from cloud images, a small fleet cloned from them, and two read-only programs that report what the node already holds. Every script that changes the node previews by default and sends nothing without `--apply`.

## Why templates, and why cloud images

The intention is narrow, and worth stating plainly: create virtual machines from cloud images, and create them from templates, so that one prepared guest can become many and a machine can be reinitialized in seconds instead of reinstalled.

A cloud image is a disk, not an installer. It boots, runs cloud-init against a seed drive the hypervisor attaches, and configures itself from that seed — the login, the SSH key, the network. Turning one into a guest is the same sequence every time: create an empty guest, import the image onto its boot drive, attach the seed drive, write the user-data, regenerate the seed, and convert the guest into a template. Only the image URL and the handful of cloud-init options a distribution's own cloud-init understands differ from one family to the next.

That sequence is slow, and it is identical on every machine you would ever build from it. Doing it once and converting the result into a template is what makes the rest cheap: a clone takes seconds, a full clone copies the base image so a guest can be broken without touching the template or its siblings, and destroying a guest and cloning it again hands back a pristine machine with none of the changes a test left behind. Quick reinitialization is the whole point — a lab whose machines cannot be thrown away is a lab that slowly rots, and one that has to be rebuilt by hand at a console is one nobody rebuilds.

Cloud images are published per distribution, and the choice decides what the guest will be: which package manager a deploy under test meets, which cloud-init user-data it needs, and how large the imported volume is. The table is grouped by family — Enterprise Linux first, then Ubuntu, then Alpine — and inside a group the images this article builds templates from come first, at the VMIDs the build section pins; the remaining rows are the distributions the same recipe is usually run against, and each of those would need its own entry in the template roster and its own cloud-init user-data.

| Image | Source | Worth knowing |
| --- | --- | --- |
| AlmaLinux 10 GenericCloud (`x86_64_v2`) | `https://repo.almalinux.org/almalinux/10/cloud/x86_64_v2/images/AlmaLinux-10-GenericCloud-latest.x86_64_v2.qcow2` | An EL 10 image. AlmaLinux 10 follows RHEL 10 in shipping x86-64-v3 binaries by default, but it also publishes this x86-64-v2 build, so — unlike RHEL 10 — it still runs on older hardware. |
| CentOS Stream 9 GenericCloud | `https://cloud.centos.org/centos/9-stream/x86_64/images/CentOS-Stream-GenericCloud-9-latest.x86_64.qcow2` | CentOS Stream is the continuously delivered upstream of RHEL 9, so this image moves with the stream instead of sitting on one fixed minor release. |
| AlmaLinux 9 GenericCloud | `https://repo.almalinux.org/almalinux/9/cloud/x86_64/images/AlmaLinux-9-GenericCloud-latest.x86_64.qcow2` | The plain `x86_64` build, which targets the x86-64-v1 baseline and therefore runs on the oldest hardware of any image here. |
| Red Hat Enterprise Linux 9 | Red Hat's download portal, behind an account | The download needs a personal link, so it cannot be fetched unattended the way every other row can. |
| Rocky Linux 9 GenericCloud Base | `https://dl.rockylinux.org/pub/rocky/9/images/x86_64/Rocky-9-GenericCloud-Base.latest.x86_64.qcow2` | An EL 9 rebuild published as a `latest` pointer, so the file name is stable while its contents move. |
| Ubuntu 26.04 LTS (Resolute Raccoon) | `https://cloud-images.ubuntu.com/releases/26.04/release/ubuntu-26.04-server-cloudimg-amd64.img` | The newest LTS in the fleet, and the only Ubuntu row taken from the frozen `release` directory rather than the rolling `current` one. |
| Ubuntu 24.04 LTS (Noble Numbat) | `https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img` | `noble/current` is a rolling pointer that always names the latest rebuild of the same release, which is why the build gates on the file already existing instead of fetching again. |
| Ubuntu 22.04 LTS (Jammy Jellyfish) | `https://cloud-images.ubuntu.com/jammy/current/jammy-server-cloudimg-amd64.img` | The oldest LTS here, and the smallest of the three Ubuntu boot disks the node reports; its standard security maintenance ends on 31 May 2027, after which only Ubuntu Pro covers it. |
| Alpine 3.25 cloudinit | `https://dl-cdn.alpinelinux.org/alpine/v3.25/releases/cloud/alpine-3.25.0-x86_64-cloudinit-r0.qcow2` | Its cloud-init already creates the `alpine` login, which is why the template seeds no `ciuser`; the imported boot disk is a fraction of a gigabyte. |
| Alpine 3.22 bios-cloudinit | `https://dl-cdn.alpinelinux.org/alpine/v3.22/releases/cloud/alpine-3.22.8-x86_64-bios-cloudinit-r0.qcow2` | The BIOS-firmware variant of the same image family, and the smallest boot disk on the node. |

The images differ in more than their URL. The cloud-init user-data each family's own cloud-init understands is not the same, and it is the one place where the recipe is not uniform: the boot order, the DHCP addressing, the nameserver, the search domain and the SSH key are spelled identically for all seven templates, and only these three rows differ.

- **Ubuntu** — `--ciuser supervisor`, and nothing else. The recipe names no `--ciupgrade`, so Proxmox keeps its own default and an Ubuntu clone upgrades its packages on first boot.
- **RedHat** — `--ciupgrade 0 --ciuser supervisor`, on both Enterprise Linux images. The login is created by the seed, and the first boot is not spent upgrading a guest the next rebuild throws away.
- **Alpine** — `--ciupgrade 0` and no `--ciuser` at all. The user name is `alpine` and it has to stay that way, so `--ciuser` remains unset: pointing it at `alpine` would ask cloud-init to create an account the image already ships. That is why the fleet table takes the login from the family — `supervisor` on the RedHat and Ubuntu images, `alpine` on the Alpine one — and why a guest cloned from an Alpine template is reached as `alpine@192.168.0.119` while the other two answer as `supervisor@…`.

Whichever row you pick, the image has to be downloaded onto the Proxmox host itself, into `/mnt/pve/nfs-data/images/` — the directory `IMAGES_PATH` names. That path is what `import-from` reads, so it has to be the node's own view of the mount rather than a path on the controller, and the build script's [`files.download`](https://reemote.org/modules/files/) request is the node running the recipe's `wget` for itself: the target's own `curl` fetches into a spool file beside the image, renames it into place, and leaves an image the node already holds alone. Each clone is then re-pointed at a `BC:24:11:00:01:NN` MAC whose last two octets are the last octet of the address the router binds to it, which is what turns template 1001 into `dev-alma10` on `192.168.0.121`.

Both halves of that work run on the Proxmox node itself. `qm` talks to the node's own `qemu-server` sockets and needs root to do it; the three questions it cannot answer alone — which guests the whole *cluster* holds, which node the answer came from, and which VMID is free — belong to `pvesh`, the node's REST client. The programs below drive both from Python on the controller, over one SSH connection.

## What qm does on a Proxmox node

A guest is worth thinking of as two things: a configuration file under `/etc/pve/qemu-server/` named after its VMID, and the volumes that configuration points at. `qm create` writes the first and nothing else; every property afterwards is a `qm set` key. That split explains most of what follows — a pool can only be given at create time (nothing in the configuration file records pool membership), an imported image is a one-shot import rather than a property, and converting a guest into a template rewrites the *volumes* underneath it.

The command-line recipe this article automates, run on the node itself, is short enough to follow end to end — once the chosen image is in place under `/mnt/pve/nfs-data/images/`:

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
qm clone 1001 121 --full
qm set 121 --name dev-alma10 --net0 virtio=BC:24:11:00:01:21,bridge=vmbr0 --delete searchdomain
qm resize 121 scsi0 32G
qm start 121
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

Every program in this article drives one real node — a standalone Proxmox VE 9 host called `reemote` at `192.168.0.20`. It runs Debian, which is the `Ubuntu` family in this inventory schema (the apt family), and every script logs in as `root`, because that is the account that owns the `/var/run/qemu-server` sockets `qm` talks to. Save an equivalent inventory as `node.json` if you want one you can edit; the scripts carry it hard-coded:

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

That is the *node's* inventory, and it is the same dict in all four scripts. It is deliberately not `inventory.json`: that file describes hosts reemote configures, and the node is the tool this article drives. The guests the fleet script clones get their own inventory, derived from the guest table, and it is what a deploy under test would be given.

Two cautions. The `"known_hosts": null` entry disables host-key checking and exists only because the lab node was provisioned ad hoc; on a real network, obtain the fingerprint through a trusted console, populate `~/.ssh/known_hosts` and delete the key instead. And an unprivileged login is possible but must be told to elevate: set `SUDO = True` at the top of each script, which drives every fact read and every operation through `sudo`. `qm` and `pvesh` reach the local PGD socket as the invoking user, so nothing works without one of the two.

## The programs this article drives

Clone [the Reemote repository](https://github.com/kimjarvis/reemote), install its dependencies, and run the commands below from its root. Python runs on the controller, not on the Proxmox node.

```bash
git clone https://github.com/kimjarvis/reemote.git
cd reemote
uv sync --group dev
```

The four programs all live in [`scripts/`](https://github.com/kimjarvis/reemote/tree/main/scripts) and all four carry the node inventory above. Two of them change the node and preview first; the other two only read.

| Example | Changes the node | What it demonstrates |
| --- | --- | --- |
| [`scripts/qm_inventory.py`](https://github.com/kimjarvis/reemote/blob/main/scripts/qm_inventory.py) | Never | `QemuVms`, `QemuLocalNode`, `QemuNextVmId` |
| [`scripts/qm_guest_report.py`](https://github.com/kimjarvis/reemote/blob/main/scripts/qm_guest_report.py) | Never | `QemuVmStatus`, `QemuVmConfig`, `QemuVmLock`, `QemuVmSnapshots` |
| [`scripts/initilize_templates.py`](https://github.com/kimjarvis/reemote/blob/main/scripts/initilize_templates.py) | With `--apply` | `files.download`, `qm.vm`, `qm.disk` import, the cloud-init seed, `qm.template` |
| [`scripts/reinitilize_dev_hosts.py`](https://github.com/kimjarvis/reemote/blob/main/scripts/reinitilize_dev_hosts.py) | With `--apply` | `qm.clone`, `qm.config`, `qm.disk` resize, `qm.state` |

Run the read-only pair first: they cost nothing, they cannot change the node, and they tell you what it already holds — which is what decides whether the two build scripts have anything to do.

## Read the node before you touch it

Both build scripts start by asking the node what it already holds, because that answer decides what they do: an existing guest is skipped, a missing image is downloaded, a VMID that is taken is not cloned over. The two programs below ask the same questions and stop there — no operations, no `--apply`, nothing written — so they are safe to run against a node somebody else is using.

### The cluster as a whole

`scripts/qm_inventory.py` gathers the three cluster-wide facts on one connection and prints them:

```python
# qm_inventory.py: collect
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
```

`QemuVms` is the cluster's guest list, so a guest on another member is visible rather than silently absent; `QemuLocalNode` is compared against each record's `node`, so "visible" and "reachable from here" are never confused; and `QemuNextVmId` is a *prediction* rather than a reservation, which is why the build scripts pin their VMIDs instead of asking. The `Cluster` record the three reads produce splits the list into `local` and `remote` by that comparison, and `render` prints the result as a table.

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

Three things in that transcript are worth reading. Every guest reports the memory and boot disk it is *configured* with, even the stopped templates — `maxmem` and `maxdisk` come from the cluster listing, where `qm list` would print `0` for memory until a guest runs. The two guests at 111 and 112 are not part of the roster this article builds: their `Copy-of-VM-…` names read like a manual clone test, and seeing them before a build decides what to skip is exactly what this read is for. And the next free VMID is `100`, not `122`: `pvesh get /cluster/nextid` answers with the lowest free number, which is the reason every table in this article pins its VMIDs instead of asking.

`--json` prints the same rows as a document, which is what a script that wanted to consume them would parse.

### One guest at a time

`scripts/qm_guest_report.py` is the per-guest half. It reads the cluster inventory once, then the four per-node facts of every guest that lives locally:

```python
# qm_guest_report.py: collect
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
```

The four reads are deliberately separate, because they disagree about what "no answer" means: `QemuVmStatus` is the QMP status `qm status` prints, a finer vocabulary than the inventory column (`prelaunch`, `paused`, `suspended` and `stoprequest` all still mean a QEMU process exists); `QemuVmConfig` is `qm config` as the node renders it, drive sizes included; `QemuVmLock` is that config's `lock` key, which is how Proxmox records a running backup, migration, snapshot or clone; and `QemuVmSnapshots` is the `qm listsnapshot` tree with the pseudo `current` leaf dropped. All four answer for the local node only, which is why a guest the cluster lists elsewhere is reported by the node that holds it and never read.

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

The `scsi0` value is the drive as `qm config` renders it, `size=` included, which is what the resize operation reads; `net0` is the MAC the clone was re-pointed at, which is the one thing worth checking by eye.

The default roster is the three dev guests, and `--check` turns the report into a gate for the environment itself:

```python
# qm_guest_report.py: check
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
```

```bash
uv run python scripts/qm_guest_report.py --check
```

```text
3 guest(s) checked, 0 problem(s)
```

It exits nonzero unless every guest it was asked about is present in the cluster inventory, local to this node, running, unlocked and holding its `scsi0` drive. That is the definition of "the test fleet is up": a stopped guest, one left `lock`ed by an interrupted backup, or one still on the node that holds it all fail, and each failure names the guest and the reason. `--vmid 111 --vmid 112` reports on other guests, which is how you inspect a single member of the node before rebuilding it.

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

The first phase is the `mkdir` and the downloads: `files.directory` creates `IMAGES_PATH`, then one `files.download` request per image has the node fetch it with its own `curl` (or `wget`, where that is all the node provides) into a spool file inside that same directory, which the operation renames onto the image's final name. Spooling beside the destination keeps the install a same-filesystem rename instead of a multi-gigabyte copy out of `/tmp`, and because the fetch runs on the target, an image the node already holds is compared through the `File` fact and left alone — the recipe's `wget -nc` behaviour, at request level.

The create phase yields the recipe's `qm create` line as one `qm.vm` request — `cpu`, `sockets`, `cores`, `memory`, `numa`, `net0`, `ostype`, `agent`, `scsihw`, and `pool=reemote`, which rides this request because it is accepted nowhere else:

```python
# initilize_templates.py: create_guests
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
```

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

The preview sends nothing, and it plans the image downloads rather than fetching them: `files.download` has the node run its own `curl`/`wget`, so planning reads a fact and moves no bytes. The apply runs each phase in its own `run()`, so the import, the seeding and the conversion each read the guest the previous phase created. `--template NAME` narrows the run to one entry of the table, and `--rebuild` destroys the selected VMIDs first. A template the node already holds is skipped rather than reconciled, since `pool` cannot be re-applied; a second apply prints that every template is already built and sends nothing.

## Clone the templates into a test fleet

A template exists so that a guest can be made from it in seconds, and that is what turns a template build into a test environment. `scripts/reinitilize_dev_hosts.py` rebuilds three guests — 119 `dev-alpine325`, 120 `dev-ubuntu26` and 121 `dev-alma10` — one per OS family, each cloned from the template of that family: 1006, 1003 and 1001. The VMID is pinned as the first field of each table entry rather than asked of the node, and each entry carries the template it clones, the MAC the router binds to the address the guest answers on, and the family its inventory entry will declare.

The rebuild starts by clearing the VMID it is about to use:

```python
# reinitilize_dev_hosts.py: destroy_guests
def destroy_guests(
    host: Host, *, guests: tuple[Guest, ...]
) -> Generator[OperationRequest]:
    """Destroy the selected guests at the VMIDs the table pins, stopping each one.

    ``present=False`` is ``qm destroy --purge``, and the operation yields the
    ``qm stop`` it needs first because ``qm destroy`` refuses a running guest.
    The table is taken at its word: every guest it lists may already exist, so
    every one of them is destroyed -- and a VMID the node never held reports no
    change, so a guest that is not there costs nothing. Clearing the VMID is
    what lets the clone phase rebuild the guest from its template rather than
    short-circuit, and it erases every in-guest change on it.
    """
    for guest in guests:
        yield op(
            qm.vm,
            name=f"Destroy VM {guest.vmid} ({guest.name})",
            vmid=guest.vmid,
            present=False,
            purge=True,
            sudo=SUDO,
            su=SU,
            doas=DOAS,
        )
```

That phase is what makes the run a rebuild rather than a check: it erases every in-guest change on the selected guests, which is exactly what a test lab wants and the reason the default run is a preview.

Each guest is then a full clone of its template at the pinned VMID:

```python
# reinitilize_dev_hosts.py: clone_templates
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

`full=True` copies the base image instead of sharing it, which is what a lab wants: a guest can be broken and rebuilt without touching the template or its siblings. The name is deliberately left to the next phase, because `qm clone` refuses a name another guest on the node holds and, until the destroy phase has run, the guest being replaced still holds it.

Then each clone is named, wired and grown, with the two loops ordered so every guest is configured before any is resized:

```python
# reinitilize_dev_hosts.py: configure_guests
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

`net0` is spelled exactly as `qm config` prints it so a second run finds no drift, and re-pointing it is what gives the clone the address the router binds. `delete_keys=("searchdomain",)` removes the search domain the template was seeded with, which is what turns the guest's cloud-init hostname into a short name instead of an FQDN; on Enterprise Linux, whose cloud-init prefers the FQDN, that matters — without it `dev-alma10` answers as `dev-alma10.example.com`. The resize requests the absolute total, and the operation sends the difference, so a 10G base image becomes 32G once and then reports no change.

The phases are applied in order, each in its own `run()`:

```python
# reinitilize_dev_hosts.py: phases
def phases(
    guests: tuple[Guest, ...], reseed: bool
) -> tuple[tuple[str, Phase], ...]:
    """The run as ordered phases, each applied in its own ``run()``.

    Every phase is bound to ``guests``, so ``--guest`` narrows all of them at
    once. The destroy phase clears each selected guest's pinned VMID, freeing it
    so the clone phase re-clones from template instead of skipping. The start is
    always last; ``--reseed`` puts a stop phase ahead of it, which is the only
    way the cold cycle survives the pre-deploy facts a single deploy would read.
    """
    built: list[tuple[str, Phase]] = [
        (
            f"Destroying VMs {_join(guest.vmid for guest in guests)}",
            _bound(destroy_guests, guests),
        ),
        ("Cloning the templates", _bound(clone_templates, guests)),
        ("Configuring the guests", _bound(configure_guests, guests)),
    ]
    if reseed:
        built.append(
            ("Stopping the guests to reseed cloud-init", _bound(cut_power, guests))
        )
    built.append(("Starting the guests", _bound(start_guests, guests)))
    return tuple(built)
```

One run per phase rather than one deploy, because `run()` materializes every request against the facts as they were *before* it: a clone, a config change or a start issued in the same deploy as the destroy that precedes it would read a guest that is not there yet, and raise. A preview is planning, which reports those as plan lines instead, so the default run shows the whole flow before anything is sent.

The inventory for the guests is derived from the same table, so the file and the VMs cannot disagree:

```python
# reinitilize_dev_hosts.py: guest_inventory
def guest_inventory() -> list[dict]:
    """The ``dev_inventory.json`` roster this table implies, validated on the way out.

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

The address comes from the MAC's last two octets, and the login from the family — `supervisor` on the RedHat and Ubuntu images, `alpine` on the Alpine one. `--print-inventory` prints exactly that document and exits, without connecting at all, so it can be redirected into the file a deploy under test will read.

```bash
uv run python scripts/reinitilize_dev_hosts.py
uv run python scripts/reinitilize_dev_hosts.py --apply
uv run python scripts/reinitilize_dev_hosts.py --print-inventory
```

`--guest NAME` (repeatable) narrows every phase at once, so a single guest is redone without touching the other two. `--reseed` adds a stop phase ahead of the start, which is the only way to force a running guest to rebuild its cloud-init seed. Once the guests are up they answer SSH a few seconds after `qm start` returns, because cloud-init finishes their network configuration on boot.

## Build the test environment end to end

The whole lab, from cloud images to a checked fleet, is three commands. Preview each first — every script's default run is a preview, and the template build's preview plans the image downloads, so the plan says which images the node already holds and which it has to fetch.

<!-- initial-workflow -->

```bash
uv run python scripts/initilize_templates.py --apply
uv run python scripts/reinitilize_dev_hosts.py --apply
uv run python scripts/qm_guest_report.py --check
```

The first command builds the seven templates, the second destroys and re-clones the three guests and starts them, and the third proves that the fleet is present, local, running, unlocked and holding its drives. Rebuild the fleet at any time with the second command alone: it destroys each pinned VMID and re-clones it, so the guests come back with none of the changes a test made in them.

The template build converges, and the check is read-only, so this repeat is a no-op:

<!-- converged-workflow -->

```bash
uv run python scripts/initilize_templates.py --apply
uv run python scripts/qm_guest_report.py --check
```

The second template build reports every template as already built and sends nothing, and the check still passes. The fleet script is deliberately absent from that list: it is a rebuild, not a reconciliation, and a converged rerun would destroy the guests it had just started.

What the fleet is *for* is the next question. Three guests, one per family, on known addresses, with cloud-init having configured their network and their logins, are a target an application or a procedure can be tested against before it reaches production: the same requests go to `alpine@192.168.0.119`, `supervisor@192.168.0.120` and `supervisor@192.168.0.121`, and a deploy that installs a package, writes a unit and starts a service proves itself against all three package managers. `scripts/reinitilize_dev_hosts.py --print-inventory` emits exactly that roster as JSON, which is the inventory such a deploy reads; how a deploy is written is the subject of the [guide](https://reemote.org/guide/).

To break one guest without touching the rest, rebuild it alone:

```bash
uv run python scripts/reinitilize_dev_hosts.py --apply --guest dev-alma10
```

## Test the examples

Every runnable example in this article is exercised offline. The focused suite imports the four scripts by name, drives the two read-only programs through a simulated host, checks that every excerpt in this page really is a verbatim extract of the script it names, and that the inventory fence is the dict all four scripts carry:

```bash
uv run pytest -q tests/articles/test_proxmox_article_examples.py
```

The simulated host answers the `qemu_*` facts directly, so the suite proves the reporting logic, the remote-guest rule and the `--check` gate without an SSH connection or a Proxmox node. The mutating scripts have their own suites, and both were applied against the node described here.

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

The Proxmox workflow is now a set of ordinary Python programs in [`scripts/`](https://github.com/kimjarvis/reemote/tree/main/scripts), each of which carries the node's inventory as a dict and drives the [`qm` module](https://reemote.org/modules/qm/) over one SSH connection. `initilize_templates.py` builds cloud-init templates from seven images across the RedHat, Ubuntu and Alpine families: `files.download` stages each image on the node itself, `qm.vm` creates the empty guest including the create-only pool, two `qm.disk` requests import the image onto `scsi0` and attach the `ide2` seed drive, `qm.config` writes boot order, networking, nameserver, search domain, the SSH key and the family's own user-data, `qm.cloudinit` regenerates the seed, and `qm.template` converts the stopped guest into a base image. `reinitilize_dev_hosts.py` turns those templates into a small test fleet: `qm.vm` with `present=False` clears each pinned VMID, `qm.clone` re-clones it, `qm.config` names and re-points it at the MAC its address is bound to while deleting the search domain, `qm.disk` grows it to 32G, and `qm.state` starts it; the same table derives the inventory the guests are tested under.

The read half is two fact-only programs. `qm_inventory.py` gathers `QemuVms`, `QemuLocalNode` and `QemuNextVmId` and prints the cluster's guests with the node each lives on, the totals and the next free VMID. `qm_guest_report.py` reads the cluster inventory once and then `QemuVmStatus`, `QemuVmConfig`, `QemuVmLock` and `QemuVmSnapshots` for every guest that is local, skipping a guest the cluster lists elsewhere instead of misreading its silence as absence; its `--check` mode exits nonzero unless the whole requested fleet is present, local, running, unlocked and holding a boot drive. Neither program yields an operation, so neither can change the node.

The discipline that makes the pair reproducible is the one the module was built around: facts are read before a plan is made, so a mutating script either spans one `run()` per phase or refreshes the facts it needs; ambiguous answers are refused rather than guessed, which is why a remote guest raises and an unreadable `pvesh` answer raises instead of reading as an empty cluster; and create-only properties such as `pool` are honoured once and never reconciled. The result is a lab that can be rebuilt from nothing with two commands and verified with a third, on one node, from a controller that never gets a Python interpreter on the Proxmox host.
