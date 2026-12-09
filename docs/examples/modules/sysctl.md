# Module examples: sysctl

Scripts under `examples/modules/sysctl/` — one per fact or operation of the
[`sysctl`](../../modules/sysctl.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The read-only fact-gathering examples (`sysctl_sysctl.py` reading `Sysctl`
for three named keys, `sysctl_sysctl_file.py` reading `SysctlFile` for
`/etc/sysctl.conf` and `sysctl_sysctl_files.py` reading `SysctlFiles` across
the standard persistence paths, all over `gather_fact`) are not rendered
here — they read a single fact, and the facts themselves are documented on
the [`sysctl` module page](../../modules/sysctl.md). The runtime fact's
example relocated here from `examples/modules/server/server_sysctl.py` when
the `Sysctl` fact moved to this namespace.

Both operation examples read the shared project-root `inventory.json` and
carry no `when` guard: `sysctl` is a universal Linux interface (`procps`/`procps-ng`
on Ubuntu and RedHat, BusyBox's own `sysctl` applet on Alpine), so they run on
every family. Each elevated request carries the host family's escalator
(`sudo=not doas, doas=doas`) — writing root-owned `/etc`
configuration and applying kernel settings needs root, while the spool
transfer itself stays unprivileged; the sudo-less Alpine demo host rides the
driver's passwordless `doas -n`. The three read-only fact gathers likewise run
unguarded on every host. They write kernel tuning and reload it, so review the plan
before applying it to a host you care about; `deprovision_sysctl.py` is the
directory's teardown twin — it removes both files the examples manage and replays the
host's own configuration.

**Host-policy prerequisite.** `sysctl` (from `procps`/`procps-ng`) is already
installed and each request carries its family's escalator, but on the SELinux hosts
applying a kernel key (`sysctl -w`) and writing `/etc` both need an **unconfined sudo
domain**. The AlmaLinux and CentOS Stream demo hosts already run there — sudo lands in
`unconfined_t` while `getenforce` answers `Enforcing` — so the examples apply for
real; map the login's sudo role to an unconfined domain (e.g. `unconfined_t`) on any
host where it does not, or `sysctl -w vm.swappiness` fails with "permission denied on
key" and the drop-in install fails reading its `/tmp` spool. The read-only fact
gathers are unaffected either way.

## Managing a single kernel parameter

The setting operation: `sysctl.setting` is a reemote original superseding
the baseline's `server.sysctl` recipe. It manages one parameter along two
independent halves — the runtime apply (`sysctl -w`, gated by the
[`Sysctl`][reemote.modules.sysctl.sysctl.Sysctl] fact with the baseline's value
normalization) and the persistence edit (a keyed line replacement gated by
[`SysctlFile`][reemote.modules.sysctl.sysctl.SysctlFile]) — each switchable
via `sysctl_set` and `persist`. `present=False` removes the key from the
persistence file (runtime values stay), `sysctl_file` targets a
`/etc/sysctl.d` drop-in instead of the legacy `/etc/sysctl.conf`, and
`ignore_errors=True` tolerates unknown or read-only keys on heterogeneous
fleets. The script yields the same request twice to show idempotence across
the two phases: prepare plans both as changes, while apply writes on the
first and reports the second as a no-op.

::: sysctl_setting
    options:
      members: []

## Managing a whole drop-in file

The conf operation: `sysctl.conf` is a reemote original for bulk
persistence — the whole file's content is the rendered `settings` pairs,
one `key = value` line each in the given order, written only when it differs
from what [`SysctlFile`][reemote.modules.sysctl.sysctl.SysctlFile] reads
back (the `systemd.dropin` whole-file model, not `setting`'s keyed edit).
The default target is the `/etc/sysctl.d/99-reemote.conf` drop-in, and a
changed write is followed by a scoped `sysctl -p <sysctl_file>` reload so
the settings apply immediately (`reload=False` defers them to the next
boot; `present=False` removes the file instead). `settings` is a tuple of
pairs, not a dict: `op()` rejects unhashable request arguments. The write
follows the same spool-and-install pattern — an unprivileged scp to `/tmp`,
then an elevated install creating `/etc/sysctl.d` if needed and landing the
file `0644`.

::: sysctl_conf
    options:
      members: []