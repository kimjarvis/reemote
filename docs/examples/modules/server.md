# Module examples: server

Scripts under `examples/modules/server/` — one per fact or operation of the
[`server`](../../modules/server.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The read-only fact-gathering examples (`server_arch.py`, reading `Arch`,
`server_authorized_keys.py`, reading `AuthorizedKeys` for the login user,
`server_date.py`, reading `Date`,
`server_env.py`, reading `Env` for `PATH` and `HOME`,
`server_fips_enabled.py`, reading `FipsEnabled`,
`server_fqdn.py`, reading `Fqdn`,
`server_group_details.py`, reading `GroupDetails`,
`server_groups.py`, reading `Groups`,
`server_has_gui.py`, reading `HasGui`, `server_home.py`, reading `Home`
for the login user and for `root`, `server_hostname.py`, reading
`Hostname`, `server_http_endpoint.py`, reading `HttpEndpoint` for the
local web page and a closed port (with the `EndpointReady` predicate),
`server_init_system.py`, reading `InitSystem`,
`server_kernel.py`, reading `Kernel`,
`server_kernel_modules.py`, reading `KernelModules`,
`server_kernel_version.py`, reading `KernelVersion`,
`server_last.py`, reading `Last`,
`server_linux_distribution.py`, reading `LinuxDistribution`,
`server_linux_gui.py`, reading `LinuxGui`,
`server_linux_name.py`, reading `LinuxName`,
`server_locales.py`, reading `Locales`,
`server_lsb_release.py`, reading `LsbRelease`,
`server_mounts.py`, reading `Mounts`,
`server_port.py`, reading `Port` for TCP 80, UDP 53 and a closed port,
`server_processes.py`, reading `Processes`,
`server_python_version.py`, reading `PythonVersion` for the default
`python3` interpreter,
`server_tcp_endpoint.py`, reading `TcpEndpoint` for an open SSH port and a
closed one (with the `is_reachable` predicate),
`server_timezone.py`, reading `Timezone`,
`server_uptime.py`, reading `Uptime`,
`server_user.py`, reading `User`,
`server_users.py`, reading `Users`, and
`server_which.py`, reading `Which` for `python3` and `httpd`,
all over `gather_fact`) live alongside
the operation examples in
`examples/modules/server/`. They are not rendered here — each reads a single
fact, and the facts themselves are documented on the
[`server` module page](../../modules/server.md).

`provision_server.py` is the standalone prerequisite and teardown program
beside the examples. It takes a required `-i`/`--inventory` (help
`"inventory file"`, an existing regular file, no default) and a required
`-p`/`--present` boolean: `--present True` installs the supporting software the
examples assume — the per-family owner of `lsb_release` and the French locale
data (`lsb-release`, `locales`, `glibc-langpack-fr`, `lsb-release-minimal` and
`musl-locales`), `curl` and `kmod`, the `/etc/locale.gen` seed on the RedHat
and Alpine hosts, the web server (`httpd` on RedHat, `nginx` on Ubuntu and
Alpine) and the mount-example storage (the `/data` and `/scratch` directories
plus the `/dev/reemote-data` loop-backed image, `xfs` on RedHat and `ext4`
elsewhere). Before installing, a preflight reads each family's
installed-packages fact, any existing marker and the locale/mount path facts,
and a marker deploy writes `/var/lib/reemote-server-provisioned` on each host
with the delta — the packages and resources that were absent — before any
install runs. `--present False` reverses only that recorded delta: it unmounts
and detaches only marked example storage, removes only marked mount-point
directories and a marked `/etc/locale.gen` seed, and purges only the recorded
packages; packages, files and mounts the image already carried (including
base-image `curl` and `kmod`, or Ubuntu's pre-existing `nginx`) are left alone,
the marker is deleted last, and a host with no marker has nothing to reverse.
Provisioning groups the inventory by `family` and runs each
family's own install — the `lsb-release` deb through `apt.packages`,
`lsb-release-minimal` plus `musl-locales`, `curl`, `kmod` and `nginx` through
`apk.packages` on Alpine, and on Enterprise Linux two `dnf.packages` requests
with a read-only probe between them. The lsb RPM is an EPEL one there, and a
bare EL host enables no `epel` repository out of the box, so `epel-release`
installs as its own request ahead of the tools — the ordering the `ufw`
examples use for their EPEL-only firewall and the `repo_epel` role uses in its
first wave, since one dnf transaction cannot see the repository file that
transaction installs. That release name needs no per-major spelling either: it
resolves from the distribution's own extras repository on both majors
(`extras-common` on CentOS Stream 9, and on AlmaLinux 10 a virtual provide of
`epel-release-almalinux-altarch` that `dnf.packages` matches through its provides
lookup, issue #76). The tool request then names whichever spelling of the
lsb package the host's now-enabled repositories really offer: the candidates are
asked of the host with `dnf repoquery` instead of the major version being
pinned, because EL9 and EL10 both carry the EPEL RPM as literally
`lsb_release` while the older Fedora name was `redhat-lsb-core` — a name that
exists in neither demo host's repositories (`dnf install redhat-lsb-core` reports
`No match for argument` on the Enterprise Linux 10 one). Every install is
idempotent and every removal is fact-gated, so a converged host plans nothing.
The example scripts assume the supporting software is already present and never
call `provision_server`; they import only utility functions (`inventory_parser`,
`DEVICE_LINK`, `filesystem_for`) from it and read the inventory named by their
required `--inventory`. The read-only fact scripts have no `--check`; every
example that runs a dry plan and then an apply run takes `-c`/`--check`, which
stops after the read-only plan and skips the cleanup.

No example script in this namespace carries a family guard: no `when=` keyword
on a request, no host-list filter before a `gather_fact` fan-out, and no
`== Skipped (when guard …) ==` line in any run — every host of the inventory
named by `--inventory` (e.g. `inventory.json`) is contacted by every script.
What differs by family is decided from *static* inventory data (`host.family`,
or the `"family"` key of an entry before any host is materialized), never from
a mutable fact, so both phases reach the same decision and the determinism
guard holds. Four things are chosen that way: the escalator (`sudo=not doas,
doas=doas` — the Alpine demo host ships no `sudo` binary at all, so its
elevated commands ride the driver's passwordless `doas -n`), the init system
(`systemd.service` versus `openrc.service`), the web-server unit (`httpd` on
RedHat, `nginx` on Ubuntu and Alpine), and the names the distros spell
differently — package, kernel module, daemon and unit, filesystem type, locale
and login shell. The per-family tables all live in the script itself or in
`provision_server.py`.

## Ensuring system groups

`server.group` in action: the deploy creates the `docker` group (the baseline's
documented example), a `lusers` system group with a fixed gid, and pins the
`developers` group to a specific gid, all elevated with the family's own tool
(`sudo` on the systemd hosts, `doas -n` on Alpine). The operation is
idempotent — it compares each name against the `Groups` fact and yields a
`GroupAddCommand` only where the group is absent, so a second run plans no
change. `system=True` renders `groupadd -r` and `gid=1500` renders
`--gid 1500`; `system` only applies at creation, but `gid` reconciles too
(issue #62) — for a group that is already present, the `GroupDetails` fact
supplies its current numeric id, and a different, known one is repaired with
a `GroupModCommand` (`groupmod -g`) rather than left drifted. An unknown
current gid (a malformed `/etc/group` row) is left alone rather than guessed
at, and repairing a gid never `chown`s files still owned by the old numeric
id — the same limitation Ansible's `group` module has. Removing a group is
the mirror image: `present=False` yields a `GroupDelCommand` only when the
group is present. The backend is the one other static choice: `busybox=True`
on the Alpine host, where `addgroup`/`delgroup` really are applets. The
operation's own probe resolves the `addgroup` applet to the busybox binary, so
it would answer the same on the Ubuntu demo host — which ships a `busybox`
*binary* beside the shadow suite's real `groupadd` (issue #89) — but naming the
backend per family costs no fact round-trip and holds the demo's commands
fixed. The run is self-restoring: `main` snapshots `Groups` and `GroupDetails`
before applying and a cleanup deploy in a `finally` removes the groups the
example created and restores the earlier gid of any pre-existing group the
deploy reconciled. `--check` (`-c`) stops after the read-only dry plan and skips
the cleanup because nothing is applied.

::: server_group
    options:
      members: []

## Setting the hostname

`server.hostname` in action: the deploy names each host after its inventory
label (`web1` becomes `web1.example.com`), elevated with the family's own
tool. The operation is idempotent — it compares the requested name against
the `Hostname` fact and yields a `SetHostnameCommand` only where they differ,
so a second run plans no change. The `Which` fact picks the command form:
`hostnamectl set-hostname` where `hostnamectl` is available (it persists the
name across reboots), the bare `hostname` command on older systems — which is
what the Alpine host, an OpenRC image without `hostnamectl`, runs. The
baseline's `hostname_file` upload branch is deliberately dropped — reemote's
transfers cannot be elevated, so the root-owned `/etc/hostname` write has
no faithful equivalent; on a systemd host `hostnamectl` already persists
the name. The script is named `server_op_hostname.py` to keep it distinct
from the read-only `server_hostname.py` fact example. The run is
self-restoring: `main` snapshots `Hostname` and a cleanup deploy in a `finally`
sets each host's original name back. `--check` (`-c`) stops after the read-only
dry plan and skips the cleanup because nothing is applied.

::: server_op_hostname
    options:
      members: []

## Killing a process by PID

`server.kill` in action, and the determinism-safe way to "find the PID,
then kill it" in ONE deploy. Like the baseline, the operation takes an explicit
`pid` (and an optional `signal`, default `TERM`), so the script first takes
a `Processes` snapshot via `gather_fact` across every host, then builds the
deploy from a factory closing over that frozen mapping: the generator loops
over the snapshot, never live state, so prepare and apply yield the
identical `op(server.kill, pid=...)` sequence. No first deploy is needed —
nothing mutates the process table before the read, so this is just the
snapshot half of the
[two-deploy split](../core/composition.md#splitting-a-fact-dependent-deploy-in-two)
pattern. The example brings its own process to kill: `main` awaits a
`start_web_server` barrier before the snapshot, which converges the service —
`systemd.service` on the Ubuntu and RedHat hosts and `openrc.service` on the
OpenRC one — so the master PID is in the table the deploy closes over. The
supporting web server is installed by the standalone `provision_server.py
--inventory inventory.json --present True` first (one RedHat host arrives
without one); the example does not provision it. A second invocation starts the
service again, re-snapshots and kills the new PID. Exactly one PID per host is
killed, `min` of the matching set: nginx and httpd rewrite their own process
title and fork their workers from the master, so the master carries the lowest
PID of the family and the workers exit when it does; killing every match
instead would race with that shutdown, exit non-zero and abort the run. The
daemon name (`httpd` on RedHat, `nginx` on Ubuntu and Alpine), the unit that
runs it and the escalator all read the static `host.family` — the Alpine
request is flagged `doas=True`, since that host ships no `sudo` binary — so
every host reaches both the snapshot and the kill and no request carries a
`when` guard. The operation is stateless and non-idempotent (every planned kill
shows as a change), and the signal flag and PID are shell-quoted. The
frozen-snapshot trade-off: a PID that exits before the apply makes `kill` exit
non-zero (`CommandError`); re-running the script re-snapshots and plans an
empty deploy once nginx is gone. The run is self-restoring: a cleanup deploy in
a `finally` stops and disables the web server unit the barrier started. On
Alpine, killing the daemon out from under OpenRC leaves the service
`crashed` with its `/run/openrc/started/nginx` marker still in place; the
cleanup therefore follows `openrc.service` with an example-local
`reset_openrc_service` request that yields `rc-service nginx zap` once the
service is stopped, clearing the stale marker so a later start really launches
the daemon. `--check` (`-c`) probes the service barrier with a dry plan: if a host would
have to start its unit it reports the missing hosts and returns without
starting or killing anything; otherwise it prints the read-only kill plan and
skips the cleanup.

::: server_kill
    options:
      members: []

## Loading and unloading kernel modules

`server.modprobe` in action: the deploy loads one module and then ensures a
whole tuple of them, both elevated with the family's own tool because `modprobe`
needs root. The operation is idempotent — it compares the names against the
`KernelModules` fact and yields a `ModprobeCommand` only for the modules that
differ from the request, so a host where `loop` is already loaded re-loads
nothing and a second run plans no change. `module` accepts a single name or a
tuple of names, `force=True` would render `modprobe -f` (without ever forcing
a reload of an in-state module), and unloading is the mirror image:
`present=False` yields `modprobe -r -a` only for the names that are loaded.
Which modules is the per-family choice, held in a `MODULES` table: the Ubuntu
and RedHat hosts ask for `nbd`, `loop` and `brd`, all three of which resolve
against the running kernel's tree there, while the Alpine demo host boots
`6.18.58-0-virt` while its `/lib/modules` carries `6.18.65-0-virt` — so *no*
modprobe can succeed on that host, and the table hands it `loop` and `ext4`,
the two modules it has had loaded since boot (and needs for its loop-backed
`/data` mount). The operation reads them off `/proc/modules`, reports them
loaded and yields no command. A request needs the `modprobe` binary (the `kmod`
package) and the `.ko` file of each named module under the *running* kernel; the
standalone `provision_server.py --inventory inventory.json --present True`
installs `kmod` on every family, and the example assumes it is present and does
not provision it. What the example deliberately does *not* install is a
`kernel-modules-*` package: a bare install only populates `/lib/modules` for the
*newest* installed kernel, so on a host not yet rebooted into it `modprobe`
answers "not found in directory" — a version-sensitive trap rather than a
prerequisite, and a real `CommandError` that the script reports as one line (the
same path an unknown module or a module still in use on removal takes). The run
is self-restoring: a snapshot reads `server.KernelModules` before the deploy and
a cleanup deploy in a `finally` unloads the managed modules that were not loaded
before the run. `--check` (`-c`) stops after the read-only dry plan and skips
the cleanup.

::: server_modprobe
    options:
      members: []

## Mounting and unmounting filesystems

`server.mount` in action: the deploy mounts `/data` from the example's own
stand-in device `/dev/reemote-data`, with the
family's own filesystem type and the `rw` and `noatime` options, then ensures
`/scratch` is unmounted, both elevated with the family's own tool because
`mount`/`umount` need root. The
operation is idempotent — it compares against the `Mounts` fact and yields
a `MountCommand` only where the mount differs from the request: a fresh
`mount` when the mount point is absent, an `umount` when `mounted=False`
finds it present, and a `mount -o remount,...` only when an already-mounted
filesystem is missing some of the requested options (a subset check, so
extra options already on the mount never trigger a remount). When `path`
is not found directly but `device` is given, the mount is located by device
instead, and that found mount point is what an unmount or remount acts on.
Like the baseline, `/etc/fstab` is never touched — a
mount made this way does not survive a reboot unless an fstab entry is
managed separately, which is `server.fstab`'s job (the next section), not
a `files.edit` recipe: transfers never elevate, so the root-owned fstab
file is not writable that way. The operation itself requires an existing
mount target
directory and a present device, so the example assumes the support is already
present: the standalone `provision_server.py --inventory inventory.json
--present True` creates `/data` and `/scratch` with `files.directory` and
attaches a 512M loop-backed image under the example's own device name
`/dev/reemote-data` (the demo hosts have no spare disk, only `/dev/sda`, and a
host's own second disk cannot be assumed free, so the name is the example's own
rather than a partition spelling like `/dev/sdb1`, and the size clears EL 10's
xfsprogs floor of 300 MiB below which `mkfs.xfs` refuses to write a
filesystem). That setup runs under `set -e`, links the device last, and formats
only where `blkid` says the loop device does not already carry the requested
type; `--present False` unmounts and detaches only the mount storage provisioning
recorded in its marker and removes the recorded symlink, image and mount-point
directories, leaving pre-existing storage and directories alone. The filesystem type is
the other static choice — `filesystem_for` answers `xfs` for the RedHat hosts,
whose demo kernels ship no ext4 module, and `ext4` for the Alpine and Ubuntu
ones — and both the request here and the provisioning read that same table, so
no host is ever asked to mount a type its kernel cannot read. The example does
not provision anything itself. The loop attachment does not survive a reboot,
but provisioning re-attaches the image that is already there. A `mount`/`umount`
that still exits non-zero (a busy filesystem on unmount, for instance) fails the
run with a typed `CommandError`, which the script reports as one line. The run
is self-restoring: a snapshot reads `server.Mounts` before the deploy and a
cleanup deploy in a `finally` unmounts `/data` when this run mounted it and
remounts `/scratch` with its earlier device, type and options when it was
mounted before the run (a pre-existing `/data` mount whose options this run
remounted is left as the deploy set it — there is no reverse option diff).
`--check` (`-c`) stops after the read-only dry plan and skips the cleanup.

::: server_mount
    options:
      members: []

## Setting the timezone

`server.timezone` in action: the deploy ensures every host keeps
`Europe/Amsterdam` (the baseline's documented example), elevated with the
family's own tool. The
operation is idempotent — it compares the requested zone against the
`Timezone` fact and yields a `SetTimezoneCommand` (`timedatectl
set-timezone`) only where they differ, so a second run plans no change.
It is supported on **systemd systems only**: when a change is needed the
`Which` fact probes `timedatectl`, and a host without it raises
`OperationError` during the prepare phase — before anything is sent —
rather than falling back. The baseline's non-systemd fallback (symlinking
`/etc/localtime` and writing `/etc/timezone`) is deliberately dropped; on
a systemd host `timedatectl` already persists the zone across reboots. The
Alpine demo host is exactly that case: it runs OpenRC, has no `timedatectl`
and starts with no `/etc/localtime` at all, so its `Timezone` fact reads
empty. Rather than guarding the host away, the example performs the
fallback the operation refuses, with the family's own primitive — a
`files.link` request points `/etc/localtime` at
`/usr/share/zoneinfo/Europe/Amsterdam`, the `ln -s` an Alpine administrator
runs by hand, and the `server.timezone` request that follows then reads the
zone off that link and reports `timezone is set`. That link has to land
*before* the timezone deploy is prepared, so it is a barrier of its own:
`link_localtime` drives its own `run` over the same inventory first,
because `run` materializes every request against pre-deployment state and a
link and a timezone request in one generator would still have the timezone
read the empty fact and go probing for `timedatectl`. Its deploy yields the
link only on the Alpine host — the systemd hosts yield no request at all,
since linking `/etc/localtime` behind `timedatectl`'s back is the silent
edit the operation refuses — and every host still gets the one timezone
request. No supporting software is provisioned; `timedatectl` and the zoneinfo
tree are part of the base images, so the example does not need
`provision_server.py`. The run is self-restoring: `main` snapshots `Timezone`
before applying and a cleanup deploy in a `finally` puts each host's original
zone back — by re-pointing the Alpine `/etc/localtime` link (or removing it
when there was none) and by `server.timezone` on the systemd hosts; a systemd
host whose pre-run zone was empty cannot be restored through `timedatectl` and
is left on the example zone. `--check` (`-c`) is read-only: it probes the
Alpine link with a dry plan, reports it as missing when absent instead of
creating it, prints the timezone plan only when the link already exists, and
never runs the cleanup. The
script is named `server_op_timezone.py` to keep it distinct from the
read-only `server_timezone.py` fact example.

::: server_op_timezone
    options:
      members: []

## Creating and removing user accounts

`server.user` in action: the deploy creates a `deploy` service account with a
login shell and a GECOS comment in the `apps` group, appends the `staff`
group to it, normalizes an `audit` account to no secondary groups and no
GECOS comment, then removes a `legacy` account — all elevated with the
family's own tool, because
`useradd`, `usermod`, `userdel` and the home-directory pair need root. The
two groups come from `server.group` requests first, since the lockstep barrier
finishes those steps before any host touches an account. The operation is
idempotent — it compares the request against the `Users` fact and yields
`useradd` for an absent account, a `usermod` carrying only the differing
fields for a present one, and `userdel` for `present=False`, so a second run
plans no change. `groups` is a tuple because `op()` arguments must stay
hashable, and `append=True` adds memberships without removing any. The
audit step shows the explicit empty-value states: `groups=()` reconciles
the account to no secondary memberships (`usermod -G ''`, the Ansible
`groups: ""` normalization) and `comment=""` clears the GECOS field
(`usermod -c ''`), each planned only while the fact still shows something
to clear — `None`, the default, leaves both alone. The default
`ensure_home` is the baseline's `files.directory` delegation, inlined: with
`create_home=False` (the default) `useradd` builds nothing from the skeleton,
so the plan shows the `mkdir -p /home/deploy` plus `chown deploy:deploy
/home/deploy` pair that actually creates the directory. The append step also
makes the per-phase fact cache visible: in the plan both user requests read
the same pre-deployment state and both show a change, while in the apply each
step re-reads the facts, so the fourth step sees the groups the third wrote
and sends only `usermod -a -G staff deploy`. The baseline's
`public_keys`/`delete_keys` options are deliberately dropped (key files are
managed through the separate `server.user_authorized_keys` operation), as
are its plan-time
`Which` guards, so a missing `useradd` surfaces at apply as
`CommandNotFoundError`. What the families spell differently is a static
choice, not a guard: `login_shell` answers `/bin/ash` on the busybox Alpine
host — which ships no `/bin/bash`, and `useradd -s` rejects a missing shell
— and `/bin/bash` elsewhere, and `busybox_accounts` names the operations'
`busybox=` backend, because Alpine manages accounts through
`adduser`/`deluser`/`addgroup` while the Ubuntu and RedHat hosts use the
shadow suite; the automatic probe resolves the `addgroup` applet to the
`busybox` *binary* and would give the same answer on the Ubuntu demo host that
happens to have it installed (issue #89), but the static choice costs no fact
round-trip. One BusyBox limit stays
visible in the deploy: `deluser` has no `-f`, so the forced `legacy` removal
would raise `OperationError` on a BusyBox host that actually carries the
account — no demo host does, so that step plans no change there. The run is self-restoring: `main` snapshots `Users` and `Groups` before
applying and a cleanup deploy in a `finally` removes the `deploy` and `audit`
accounts it created, restores the fields it changed on pre-existing accounts,
and removes the `apps` and `staff` groups it created. The `legacy` removal is
irreversible — a `legacy` account that existed before the run and was removed
with its home directory cannot be recreated faithfully — and on a BusyBox host
the cleanup cannot restore a shell or GECOS comment it changed on an existing
account because BusyBox `modpasswd`/`adduser` cannot update those fields
(secondary groups are restored on every family). On the shadow-suite hosts a
pre-existing `deploy` account whose login shell was empty also keeps the shell
the deploy set, because `server.user` treats an empty `shell` request as
leave-alone on update, so the cleanup skips that futile restore. `--check` (`-c`) stops after
the read-only dry plan and skips the cleanup because nothing is applied. No
supporting software is needed: the example relies only on the base system's
account tools and does not use `provision_server.py`.
The script is named `server_op_user.py` to keep it distinct from the
read-only `server_user.py` fact example.

::: server_op_user
    options:
      members: []

## Authorising SSH public keys

`server.user_authorized_keys` in action: the deploy ensures the login user's
`~/.ssh` directory (mode `700`) and `authorized_keys` file (mode `600`) exist
and are owned correctly, then writes the public keys not already listed —
the baseline's documented flow with its controller-side key-file paths dropped
(every `public_keys` entry here is a literal key string, and it is a tuple
because `op()` arguments must stay hashable). The operation is idempotent —
it reads the `Home` fact to resolve the directory, a private `_KeysPathStat`
probe for the directory/file owner and mode, and the `AuthorizedKeys` fact
(read with the explicit key-file path) for which keys are present, yielding a
command only where they differ, so a second run plans no change. Creating a
key file from nothing shows the whole setup (`mkdir -p` + `chmod 700` +
`chown` for `~/.ssh`, then `touch` + `chmod 600` + `chown` for the file)
before the write. The write itself is a **spool-and-install** pair: the
operation reads the file's current text through the `AuthorizedKeysFile`
raw-content fact, appends the missing keys controller-side (comments and
ordering preserved), scps the result to a `/tmp` spool named after the key
file, then installs it with `sh -c 'mkdir -p … && cp … && chown … &&
chmod 600 … && rm -f …'` — the chown rides the install rather than trusting
the earlier one, because a BusyBox `cp` (Alpine) replaces the destination
inode and would hand the file to root. The scp half stays unprivileged even
under `sudo=True` — transfers
never elevate — so the log shows two privilege levels in one request. Here
the keys are managed for the login user themselves, so no `sudo` is needed;
managing another user's keys would flag `sudo=True`. The baseline's `delete_keys`
option is supported too (a whole-file rewrite to exactly the requested keys,
riding the same spool-and-install pair), though this example only appends.
The run is self-restoring: a snapshot reads each host's home directory, whether
`~/.ssh` exists and the current `authorized_keys` content before the run, and a
cleanup deploy in a `finally` removes the file if it was absent (and the `.ssh`
directory if this run created it) or restores the earlier content. `--check`
(`-c`) stops after the read-only dry plan and skips the cleanup. No supporting
software from `provision_server.py` is needed; the example only manages the
login user's own keys. The script is named
`server_user_authorized_keys.py` to keep it distinct from the read-only
`server_authorized_keys.py` fact example.

::: server_user_authorized_keys
    options:
      members: []

## Managing /etc/hosts entries

`server.etc_hosts` in action: the deploy ensures the line keyed by
`10.0.0.5` holds exactly `db.internal db`, elevated with the family's own
tool because `/etc/hosts` is root-owned. It replaces the earlier two-run
`files.edit` → `files.move` recipe that used to live in the files
examples — the fact read, the pure hosts-file transform and the install
now live in one operation, so a single deploy suffices. The operation is
idempotent: it compares the parsed `EtcHosts` fact first (the baseline's
no-op reasons verbatim, order-sensitive on the hostnames), and only a
differing entry triggers the write — the `AuthorizedKeysFile`
raw-content fact reads the file's current text, the transform rewrites
just the IP's line (every other line, comment and blank line preserved),
and the result rides a **spool-and-install** pair: an unprivileged scp to
a `/tmp` spool named after the managed path, then an elevated
`sh -c 'mkdir -p … && cp … && chmod 0644 … && rm -f …'` install. The scp
half stays unprivileged even on an elevated request — transfers never
elevate — so the log shows each family's two privilege levels in one
request: an unprivileged `$ scp <hosts file> -> ...` line, then
`$ sudo sh -c '...'` on the systemd hosts and `$ doas -n sh -c '...'` on
Alpine. `hostnames` is a
tuple because `op()` arguments must stay hashable; `present=False` with
names drops only those, without names removes every line for the IP. The
deploy yields the same request twice, so the apply log makes the
per-phase fact cache visible: the second step sees the entry the first
wrote and reports no change. The run is self-restoring: `main` snapshots
`EtcHosts` before applying and a cleanup deploy in a `finally` removes the
entry it added — or writes back the earlier hostnames when the IP was already
listed. `--check` (`-c`) stops after the read-only dry plan and skips the
cleanup.

::: server_etc_hosts
    options:
      members: []

## Persisting an fstab mount entry

`server.fstab` in action: the deploy ensures the entry keyed by
`/swapfile` reads exactly `/swapfile none swap sw 0 0` — the geerlingguy
swap role's central declaration, Ansible `mount`'s `name: none` form,
elevated with the family's own tool because `/etc/fstab` is root-owned. This
is the persistent
half `server.mount` deliberately does not touch, and the surface the
earlier docs wrongly called a `files.edit` recipe: a transfer never
elevates, so the root-owned file could never be written that way. The
operation is idempotent: it compares the parsed `Fstab` fact first (an
equivalent line in another spacing — tabs for spaces — reads as no
change, not a duplicate), unrequested `options`/`dump`/`passno` columns
merge from the current entry on an update like Ansible rewriting only
the differing fields, and only a differing entry triggers the write —
the `AuthorizedKeysFile` raw-content fact reads the file's current text,
the transform rewrites just the matching line (every other line,
comment and blank line preserved), and the result rides a
**spool-and-install** pair: an unprivileged scp to a `/tmp` spool named
after the managed path, then an elevated `sh -c 'mkdir -p … && cp … &&
chmod 0644 … && rm -rf …'` install. The scp half stays unprivileged
even on an elevated request, so the log shows the family's two privilege
levels in one request: an unprivileged `$ scp <fstab file> -> ...` line,
then `$ sudo sh -c '...'` on the systemd hosts and `$ doas -n sh -c '...'`
on Alpine. `options` is a tuple because `op()` arguments
must stay hashable (a comma-separated string works too); `present=False`
with the device removes the entry again, the role's `state: absent`
path. Activating the swap (`swapon`) is out of scope (issue #47), so the
entry itself is inert until something runs `swapon` — managing the line
is all fstab persistence requires. The deploy yields the same request
twice, so the apply log makes the per-phase fact cache visible: the
second step sees the entry the first wrote and reports no change. The run is
self-restoring: `main` snapshots `Fstab` before applying and a cleanup deploy
in a `finally` removes the entry it added — or writes back the earlier columns
when the swap device was already listed. `--check` (`-c`) stops after the
read-only dry plan and skips the cleanup.

::: server_fstab
    options:
      members: []

## Managing locales (baseline server.locale parity)

`server.locale` in action: the deploy ensures every host has its French
locale enabled — `fr_FR.UTF-8` on the glibc hosts, musl's bare `fr_FR` on the
Alpine one — the baseline parity for `/etc/locale.gen`, elevated with the
family's own tool because the definitions file is root-owned and
`locale-gen` writes the system locale archive. The spelling is the per-family
choice (`locale_name` reads the static `host.family`, and asking a musl host
for `fr_FR.UTF-8` would miss both the `Locales` listing and the seeded
definition line). What is genuinely Debian-only is the machinery —
`/etc/locale.gen` and `locale-gen` come from the `locales` package, while
RHEL-family hosts carry locales through `glibc-langpack-*` and Alpine
through `musl-locales`, neither with a definitions file to edit. That is a
prerequisite of the standalone `provision_server.py --inventory inventory.json
--present True`, not a reason to guard hosts away: it puts the French locale
data into `locale -a` (the `locales` deb, `glibc-langpack-fr`, `musl-locales`)
and writes the one-line `/etc/locale.gen` the RedHat and Alpine images lack —
the Ubuntu `locales` deb already owns the distro's full file, so that family is
left alone. The definitions file is required because the definition-line lookup
runs *before* the idempotence gate: a host with no `/etc/locale.gen` raises
`OperationError` however converged it is. Every host then answers the same
request as "already enabled", so the deploy demonstrates the gate rather
than regenerating a Debian-only archive. `--present False` removes the seeded
`/etc/locale.gen` only where the provisioning marker records that seed, and
purges only the packages the marker records installing.
The operation is **spool-and-install**: in one request it reads the
`Locales` fact (`locale -a`) and the raw `/etc/locale.gen` text, applies
the baseline's change condition (enable only when the locale is absent from
`locale -a`, disable only when present) and definition-line lookup — a
Python regex instead of a `FindInFile` grep, `OperationError` with
the baseline's messages on zero or multiple matches — then scp's the
transformed text to a deterministic `/tmp` spool as the login user,
installs it over `/etc/locale.gen` with an elevated `sh -c` (`chmod 0644`,
spool removed) and finishes with one elevated `locale-gen`. The log shows
the family's two privilege levels in one request: an unprivileged
`$ scp <locale.gen> -> ...` line followed by `$ sudo sh -c '...'` and
`$ sudo locale-gen` (`$ doas -n ...` for both steps on the Alpine host).
Re-running the script is a no-op once `locale -a`
reports the requested state, and a definition line already in the desired
state skips only the write, never the regeneration. The script replaces
the earlier two-run `files.edit` -> `files.move` recipe: the fact reads,
edit, install and regeneration now live inside the operation, so a single
deploy suffices. The run is self-restoring: `main` snapshots `Locales` before applying and a
cleanup deploy in a `finally` disables the locale again on every host that did
not already have it enabled before the run; `--check` (`-c`) stops after the
read-only dry plan and skips the cleanup. It is named `server_op_locale.py` to
keep it distinct from the read-only `server_locales.py` fact example.

::: server_op_locale
    options:
      members: []

## Ensuring a sysctl setting (baseline server.sysctl parity)

`server.sysctl` is superseded by the native
[`sysctl`](../../modules/sysctl.md) module (`sysctl.setting` /
`sysctl.conf`) — this recipe stays as the strict-parity demonstration,
built on the generic `files.edit` primitive (the `Sysctl` fact it compares
against relocated to that namespace as `sysctl.Sysctl`; the top-level
`reemote.Sysctl` binding still resolves).
The script snapshots `Sysctl` for `fs.file-max` and
`FileContents("/etc/sysctl.conf")` from every host in the inventory, then
applies the baseline's
two independent decisions to the frozen snapshots: the runtime gate is
the baseline's fact comparison on the normalized value (lists join with spaces
for the shell, digits become ints so `"2000"` and `2000` compare equal),
and the persist gate compares the desired content — computed by the pure
`sysctl_persist_edit` function with the baseline's `files.line` semantics
(match `key = value` with flexible spacing, commented lines included,
normalize every match, append when absent, stale `key = other` lines
survive) — against the file's current text. Run 1 applies the live value
through the demo-side stateless `sysctl_set` operation (a shell-quoted
`sysctl key=value` `StringCommand`, elevated with the family's own tool
(`sudo=not doas, doas=doas`); run 2 spools the content
to `/tmp/sysctl.conf` through `files.edit` with a closure-factory transform
frozen between the snapshot and the run; run 3 installs it into `/etc` with
`files.move` flagged `overwrite=True` and elevated the same way. The spool and the
move cannot share one deploy — `files.move` validates its source in the
prepare phase too, and prepare never sends. Re-running the script is a
no-op once the live value and the persist line both match. The run is self-restoring: a cleanup deploy in a `finally` restores the earlier
live sysctl value when this run changed it, restores the earlier
`/etc/sysctl.conf` content (or removes the file when it was absent before), and
removes any leftover spool file. `--check` (`-c`) stops after the read-only dry
plans; it cannot plan Run 3 (install) because prepare validates that the spool
file already exists and check mode never creates it. No package from
`provision_server.py` is required. The script is
named `server_op_sysctl.py`; the read-only fact example relocated to
[`sysctl_sysctl.py`](sysctl.md), and everyday use should prefer the native
[`sysctl.setting`](../../modules/sysctl.md#reemote.modules.sysctl.sysctl.setting) operation.

::: server_op_sysctl
    options:
      members: []

## Ensuring a resource limit (baseline server.security_limit parity)

`server.security_limit` in action: the deploy ensures `* soft nofile 1024`
is set on every host, elevated with the family's own tool, the baseline
parity for `/etc/security/limits.conf`. It
is a **spool-and-install** operation, and it replaces the earlier
`files.edit` + demo-side install recipe that used to live in this file: the
fact read, the line edit and the install now live inside one operation, so a
single deploy suffices. In one request it reads the raw
`/etc/security/limits.conf` text through the `AuthorizedKeysFile` content
fact and applies the baseline's anchored `files.line` lookup — a Python regex
instead of a `FindInFile` grep, the value *not* part of the pattern, so a
stale `* soft nofile 65535` line is corrected in place and every match
becomes the tab-formatted replacement; with no match the line appends — the
fields escaped literally where the baseline interpolates them raw into a BRE.
It then scp's the transformed text to a deterministic `/tmp` spool as the
login user and installs it over `/etc/security/limits.conf` with an elevated
`sh -c` (`chmod 0644`, spool removed). The log shows the family's two
privilege levels in one request: an unprivileged `$ scp <limits.conf> -> ...`
line followed by `$ sudo sh -c '...'` on the systemd hosts and `$ doas -n
sh -c '...'` on Alpine. The `chmod 0644` reset matters —
`pam_limits` reads the file as every user, so a login-user mode would
silently stop the limits applying. Re-running the script is a no-op once the
file carries the line (the content-level fixpoint), and `value` accepts both
an `int` and a symbolic string such as `"unlimited"`. No request carries a
`when` guard: `/etc/security/limits.conf` is the `pam_limits` file on every
Linux distribution, so the deploy runs on the `"Alpine"`, `"Ubuntu"` and
`"RedHat"` hosts alike and no step renders as `[skipped: when guard ...]` —
only the escalator differs, from the static `host.family`. The run is
self-restoring: `main` snapshots the raw `/etc/security/limits.conf` content
before applying and a cleanup deploy in a `finally` restores the earlier
content (or removes the file when it did not exist). `--check` (`-c`) stops
after the read-only dry plan and skips the cleanup. No supporting software is
needed.

::: server_security_limit
    options:
      members: []

## Generating an SSH key pair

`server.SshKeyPair` and `server.ssh_keypair` in action: the script first
gathers the fingerprint of the login user's conventional `~/.ssh/id_rsa.pub`
across every host with `gather_fact` — the read-only half of the
surface, two-tier so a key inside another user's `700` `.ssh` is retried
elevated, and `None` means there is no pair yet — then deploys three requests,
all elevated with the family's own tool: an unprotected `ed25519` pair commented with `user@host`,
the identical request again (the per-phase fact cache, so the plan shows both
as changes while the apply log makes the second a no-op), and an `rsa` pair at
the default `~/.ssh/id_rsa` with the conventional 4096 bits. The operation
is idempotent — it reads `Home` to resolve the directory, a private
`_KeysPathStat` probe for that directory's owner and mode, and the
`SshKeyPair` fact for the public half — so a user with no `~/.ssh` yet gets
`mkdir -p` + `chmod 700` + `chown` before the pair, while a host that already
has one plans nothing at all. The generation is one `ssh-keygen` command
wrapped in `sh -c` and run as the target user through `su -s /bin/sh <user>`,
so the pair is born owned by them (`600` private, `644` public) with no
follow-up chown — and that su is why the requests are elevated even for the
login user's own home (`sudo` on the systemd hosts, the driver's
passwordless `doas -n` on Alpine, where the same chain logs as
`$ doas -n sh -c 'su -s /bin/sh <user> -c ...'`). The type drives the default file name
(`id_ed25519` here) and only `rsa`/`rsa1` carry `size` as `-b`, so the
ed25519 line in the log has no `-b` in it. No request passes a `passphrase`:
passphrase-protected generation is out of scope — following `gpg.gen_key`, no
secret may ride a plan, a log or a `/tmp` spool on the target — so a non-empty
one raises `ValueError` while the request materializes, in the prepare phase,
before a fact is read or a command sent. No request carries a `when` guard —
the `gather_fact` fan-out is unfiltered too, since it takes no `when` of its
own — so every family is read and written. The run is self-restoring: a
snapshot reads each host's home directory, whether `~/.ssh` exists and whether
each pair's public half has a fingerprint before the run, and a cleanup deploy
in a `finally` removes only the key pairs this run generated (and the `.ssh`
directory if this run created it), leaving any pre-existing keys and directory
untouched. `--check` (`-c`) stops after the read-only dry plan and skips the
cleanup. Re-running without cleanup is a no-op because the `SshKeyPair` fact
already reports a fingerprint; `force=True` is the only thing that would
regenerate one. No package from `provision_server.py` is required; only the
base image's `ssh-keygen` is assumed.

::: server_ssh_keypair
    options:
      members: []

## Starting a service and waiting for it

The waiting design in action, on two init systems. The example starts and
enables the family's own web server — `httpd` on the RedHat hosts, `nginx` on
the Ubuntu and Alpine ones — and then waits for the init system to report it
running. The standalone `provision_server.py --inventory inventory.json
--present True` installs that daemon first (one RedHat host arrives with no web
server at all), and the example assumes it is present. The service half is the
family's own tool: `systemd.service` on the Ubuntu and RedHat hosts, which
reads the unit's `ActiveState`/`UnitFileState` and yields `systemctl
start`/`enable` only where the unit differs, and `openrc.service` on the Alpine
one, which runs `rc-service nginx start`/`rc-update add nginx default` under
the driver's passwordless `doas -n`. Because a previous example in this
namespace may have left the daemon `crashed`, the OpenRC request is also where
the crashed state is handled: the operation reads `OpenrcServices`, and a
`crashed` service gets `rc-service <name> restart` rather than a `start` that
the stale `/run/openrc/started/<service>` marker would silently no-op. The run
is self-restoring: a cleanup deploy in a `finally` stops and disables the web
server unit the deploy started, and `--check` (`-c`) stops after the read-only
dry plan and skips the cleanup.

`server.wait_service` then yields a `WaitForFactCommand` that the driver
*polls* over SSH every two seconds until `SystemdServiceState` reports
`active`, or raises `WaitTimeoutError` after sixty. There is no
`SystemdServiceState` to read on the OpenRC host — that image has no
`systemctl` at all — and rather than guard the host away the example asks the
same question with the same public parts, in an operation of its own:
`wait_openrc_service` yields the very `WaitForFactCommand` every wait in the
module is built from, over the `OpenrcStatus` fact (`rc-status default`, one
`name [ state ]` row per service) and a `ServiceStarted` predicate. The
descriptor is generic — fact class, arguments, predicate, bounds — and the
driver polls anything of that shape, so the Alpine host gets a real readiness
wait instead of a skip; it is the extension point `server.wait`,
`server.wait_service` and `server.wait_url` are themselves built on. Like
every predicate the module ships, `ServiceStarted` is a frozen dataclass rather
than a lambda: the deploy body runs twice, the predicate ends up inside the
yielded descriptor, and a frozen dataclass compares by value where a freshly
built function object would not.

Each wait is always planned as a change — it reads no facts, so the request
sequence is identical in both phases; whether the unit is already active is
discovered by the first poll. Because the apply phase runs each step on every
host concurrently and joins before the next one, every host finishes the
start step before any of them polls, and the four poll loops then run
concurrently.

::: wait_for_httpd
    options:
      members: []

## Waiting for a port to listen

The same waiting design, asked of the kernel instead of systemd: `server.wait`
yields the very same `WaitForFactCommand` — its `port` argument is the baseline's
only option — but polls the `Port` fact until its `listening` flag turns
true. The deploy starts the family's web server with the family's own tool
(`systemd.service` under `sudo` on the Ubuntu and RedHat hosts,
`openrc.service` under `doas -n` on the OpenRC one; the standalone
`provision_server.py --inventory inventory.json --present True` installs the
web server first), then waits up to forty-five
seconds for TCP port 80 at a one second interval — a port on its way up
usually appears within a second, where a unit's start takes longer, which is
why the wait's default `interval` is `1.0` rather than `wait_service`'s
`5.0`. Reading the socket table is the stronger claim of the two: a
unit can report `active` while its daemon is still binding, and a service
that systemd does not manage opens its port all the same. Like every wait
the request reads no facts and is always planned as
a change, so both phases yield it identically. The poll runs unprivileged
(`ss -ltn` needs no root), and `Port` therefore keeps presence in its own
`listening` flag instead of inferring it from the owning process — an
unprivileged listing shows the socket but not `process`/`pid`, and
`is_listening` reads the flag alone. `protocol="udp"` waits the other family;
a port outside 1-65535 or an unknown protocol raises at plan time, before
anything is sent. The run is self-restoring: a cleanup deploy in a `finally`
stops and disables the web server unit the deploy started; `--check` (`-c`)
stops after the read-only dry plan and skips the cleanup. The script is named
`server_op_wait.py` to keep it distinct from the read-only `server_port.py`
fact example.

::: server_op_wait
    options:
      members: []

## Waiting for an endpoint on another machine

The same wait, asked of the network instead of the kernel: `server.wait`'s
`host` option is the address an Ansible `wait_for` task names beside `port`, and
it only picks *which* fact the very same `WaitForFactCommand` polls. Omitted or
`"localhost"` keeps the `Port` read above; any other address polls
`TcpEndpoint`, which runs the TCP connect **on the target** — bash's
`</dev/tcp/<host>/<port>` redirection where `Which` finds bash, `nc -z` where it
finds only netcat — and is satisfied by `is_reachable`. The choice of probe
tool matters here: the Alpine host has no bash and is probed with `nc -z`,
while the systemd hosts have bash and take the redirection. So the deploy
starts its web server with the family's own tool, then asks each host to
connect to port 80 on *its own
routable address* rather than on loopback: the stronger claim of the two, since
a daemon bound to `127.0.0.1` holds the port open and still refuses the
connection a peer node would make. A refused connection, a timeout and an
unresolvable name all read as "not reachable" and keep the wait polling, while a
host with neither `bash` nor `nc` reports `CommandNotFoundError` instead of an
endpoint that never opens. A non-local `host` therefore pins `protocol` to `tcp`
and an address that is not a hostname or IP literal raises at plan time — like
the port check, before anything is sent. The address comes from the inventory
entry's own `address`, which is static data, so both phases build the identical
request and the wait stays planned as a change every run. The starting web
server is installed by the standalone `provision_server.py --inventory
inventory.json --present True`; the example assumes it is present. The run is
self-restoring: a cleanup deploy in a `finally` stops and disables the web
server unit the deploy started. `--check` (`-c`) stops after the read-only dry
plan and skips the cleanup.

::: server_wait_host
    options:
      members: []

## Waiting for an HTTP endpoint

The same design, asked of the application instead of the socket or the unit:
`server.wait_url` is the third specialised wait, the primitive that replaces an
Ansible `uri` + `until` readiness task. Neither `server.wait` (a port) nor
`server.wait_service` (a unit) reads an HTTP response, and a daemon can hold its
port open long before it can serve requests — a socket-activated unit owns the
listen socket while its workers come up, and an application server such as
Jenkins keeps answering `"Please wait while"` *while it upgrades, port already
listening*. The wait composes two public parts into the very
`WaitForFactCommand` those two yield: the `HttpEndpoint` fact, which runs
`curl -s -w '\n%{http_code}' <url>` **on the host** and returns the
`{status, body}` record — so a `localhost` URL means the target's own loopback,
the daemon this deploy is waiting on, which the controller has no route to —
and the `EndpointReady` predicate built from the request's arguments.
The standalone `provision_server.py --inventory inventory.json --present True`
installs `curl` (absent on the Alpine base image) and the family's daemon; the
example assumes that supporting software is present.

Readiness is deterministic without depending on a distribution's empty-directory
page. On Ubuntu and Alpine, `nginx` replies `404` with its `"nginx"` error page
(the Ubuntu build signs it `"nginx/1.24.0 (Ubuntu)"`). The RedHat hosts currently
answer an empty `/var/www/html` with `200` and an `"Index of /"` autoindex, so
the example installs `/var/www/html/reemote-ready.txt` there and polls that
fixed document instead. `ready_marker` picks the per-family body marker and
`web_url` picks the per-family endpoint; the accepted `status` is `(200, 403,
404)` — `nginx` uses `404`, the readiness document uses `200`, and `403` covers
an application such as Jenkins while it is still starting. Gating on the
document rather than the listening socket is the whole point: a status the
daemon chose to answer with, carrying the expected string, proves it is
serving. That role's other half — waiting for an upgrade page to *clear* — is
the same predicate with `absent="Please wait while"`. Like every wait the
request reads no facts and is always planned as a change (a zero `timeout`
still polls once, so an already-ready endpoint always succeeds), while the
service request beside it is the idempotent half that plans nothing on a
converged host. The start is the family's own tool — `systemd.service` under
`sudo`, `openrc.service` under `doas -n` — and the unit name, marker, URL and
escalator all come from the static `host.family`. Every host gets the start
request and the poll; RedHat also gets the readiness-file install that makes
its poll deterministic. The run is self-restoring: a cleanup deploy in a
`finally` stops and disables the web server unit the deploy started and
removes the RedHat readiness document; `--check` (`-c`) stops after the
read-only dry plan and skips the cleanup.

::: server_wait_url
    options:
      members: []
