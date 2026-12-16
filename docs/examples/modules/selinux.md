Scripts under `examples/modules/selinux/` — one per fact and one per
operation of the [`selinux`](../../modules/selinux.md) module, whose thirteen
facts and twelve operations mirror pyinfra's `selinux` namespace and extend it
with the reemote originals `Booleans`, `Mode`, `KernelEnabled`, `SELogin`,
`SEUser`, `Modules`, `PermissiveDomains`, `SelinuxConfigFile`, `mode`,
`kernel_enabled`, `login`, `module`, `permissive_domain`, `restorecon`,
`autorelabel` and `config`. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The provisioning helper (`provision_selinux.py`) is not rendered here — it is
the standalone prerequisite and teardown program, not a per-fact demonstration.
It is run separately from the examples with a required inventory file
(`--inventory`, `-i`, help "inventory file", no default) and a boolean desired
state (`--present`, `-p`): `--present True` (also `-p=True`) provisions the
SELinux tooling, and `--present False` (also `-p=False`) uninstalls the
packages it installed. The scripts below assume the tooling is already present
on their hosts and do not provision it themselves; they only import utility
functions such as `inventory_parser()` from the helper.

The helper declares `SUPPORTED_FAMILIES = ("RedHat",)`: the `selinux` examples
are supported only on the RedHat family (Ubuntu and Alpine images ship SELinux
disabled and without the policy tooling), so only inventory entries whose
`"family"` is `"RedHat"` are contacted; every other family is skipped with a
clean nothing-to-do line when none match. When provisioning, one fact-gated
`dnf.packages` deploy installs the distribution's SELinux administration set —
`checkpolicy` (`checkmodule`/`semodule_package`, used by the module example),
`grub2-tools` (`grubby`, used by the kernel-enabled example),
`libselinux-utils` (`getsebool`), `policycoreutils` (`semanage`'s core,
`restorecon`, `setsebool`, `semodule`, `getenforce`/`setenforce`),
`policycoreutils-devel` (`sepolicy`, the `SEPort` fact's query) and
`policycoreutils-python-utils` (`semanage`'s Python policy tooling) — under
`sudo`. A `DnfPackages` preflight records which packages were absent before
the run, and the install deploy writes the marker file
`/var/lib/reemote-selinux-installed` on those hosts listing exactly that
delta. When deprovisioning (`--present False`), the helper reads the marker
and removes only the recorded packages (and the marker itself) through
`dnf.packages` with `present=False`, leaving packages the demo image already
carried in place. Both directions are fact-gated and idempotent. The helper is
responsible only for that supporting software: each example script restores
the host policy state it changes.

Every example reads the inventory file named by `--inventory` (for example
`--inventory inventory.json`, validated up front with `validate_inventory`)
and guards on the `"RedHat"` family: the fact scripts filter the host list with
`is_redhat` before the `gather_fact` fan-out (naming skipped hosts on a
`== Skipped (when guard is_redhat): ... ==` line and never connecting them),
and the operation scripts carry `when=is_redhat` on every request. The
dry-then-apply operation scripts also take `-c`/`--check` ("Check, dry run"),
which prints the prepare-phase plan and stops before every mutating pass: the
apply run, any bootstrap/provision build, and the `finally` restore/cleanup
pass are all skipped, while the read-only fact gathers still run and all host
connections still close. Without `--check`, each operation script undoes its
own demo from a `finally`-driven restore pass built from a pre-deployment
snapshot, so even an interrupted run hands the hosts back what they carried
before.

**Host-policy prerequisite for the mutating operations.** The tools these
scripts drive are provisioned by `provision_selinux.py` and every request is
flagged `sudo=True`. Two layers matter. *Reading* the policy store
(`semanage … -l`, `semodule -lfull`) needs no setup: an enforcing host denies
the unprivileged listing outright ("SELinux policy is not managed or store
cannot be accessed"), so the store facts (`SEPorts`, `FileContextMapping`,
`SELogin`, `SEUser`, `Modules`, `PermissiveDomains`) re-run the same command
elevated when the denial comes back — captures and idempotence gates see the
real store, never the empty answer a blind read produced. *Writing* the store
needs sudo to land in an **unconfined domain**: if the login's sudo role maps
only to a confined type (e.g. `staff_t`), the `semanage`/`semodule` mutations
fail with the same denial even through `sudo`, and `chcon`/`restorecon` can
fail with "Permission denied" on root-owned files. The host admin must map the
sudo role to an unconfined domain (e.g. `unconfined_t`) or run the target
domain permissive before these examples can apply. This is a host-policy
prerequisite, not a script gap. `selinux.mode` (which only reads or calls
`setenforce`) is unaffected.

## Reading one boolean

The fact example for `SEBoolean`: it runs `getsebool httpd_can_network_connect`
— httpd's outbound-network switch, present in every targeted policy — and
keeps the value word (`"on"` or `"off"`) of the `name --> on|off` row; empty or
malformed output reads as the empty string. This is the single-name fact the
`selinux.boolean` operation compares against for its check-before-executing
idempotence; for the whole table in one read use `Booleans` below. The script
assumes the tooling is already provisioned, gathers on the inventory's RedHat
hosts and prints each value as JSON.

::: selinux_se_boolean
    options:
      members: []

## Listing every boolean

The fact example for `Booleans`, a reemote original (the baseline ships only
the single-name `SEBoolean`): `getsebool -a` prints every kernel security
boolean as a `name --> on|off` row, and the fact keeps them all as a
name-to-bool mapping — `True` only for `on`. One read answers "which booleans
are set on this host" instead of one SSH round-trip per boolean; the
`selinux.boolean` operation still compares against `SEBoolean`. The script
assumes the tooling is provisioned and prints each host's mapping as JSON.

::: selinux_booleans
    options:
      members: []

## Reading a file's runtime context

The fact example for `FileContext`: `stat -c %C /var/www/html` prints the
stock httpd document root's runtime label as `user:role:type:level` and the
fact splits it into the four-component `SeContext` dictionary. A path on a
filesystem without SELinux labels prints `?` and a missing path prints
nothing — both read as `None`, the baseline's documented None-on-absent, so
the fact never raises for an unreadable label. This is the context the path
carries *now*; the persistent database rule that survives a relabel is the
`FileContextMapping` fact's answer.

::: selinux_file_context
    options:
      members: []

## Reading a persistent fcontext rule

The fact example for `FileContextMapping`: the local-only fcontext database
(`semanage fcontext -n -l`) is grepped for rows starting with the target
expression — here `/web(/.*)?`, a custom web-root rule — and the trailing
`user:role:type:level` of the single matching row is split into the same
`SeContext` shape `FileContext` returns. This is the *persistent* rule a
relabel would apply, not the context any file carries right now. No mapping
reads as `None` rather than the baseline's `{}` (the house None-on-absent
convention), keeping an absent rule distinguishable from a context with empty
components. A host without `semanage` exits 127 and surfaces as
`CommandNotFoundError`.

::: selinux_file_context_mapping
    options:
      members: []

## Listing labelled network ports

The fact example for `SEPorts`, gathered twice: once unfiltered and once
narrowed to `protocol="tcp"` and `se_type="http_port_t"`. `semanage port -ln`
lists every defined port label, ranges (`9000-9010`) are expanded to
individual ports, and the fact keeps them as a `protocol -> port -> type` map;
the `unreserved_port_t` catch-all is skipped because it labels no specific
port. Passing `protocol` keeps only that protocol's table (empty protocols
drop out); passing `se_type` keeps only ports carrying that label, so "which
tcp ports may httpd bind" is one filtered read instead of a client-side scan.
For a single port's specific label use the `SEPort` fact below.

::: selinux_se_ports
    options:
      members: []

## Reading one port's specific label

The fact example for `SEPort`: `sepolicy network -p 8080` prints the specific
label row first and the generic range row second (`8080: tcp http_port_t 8080`
then `8080: tcp unreserved_port_t 1024-...`), and the fact keeps the type of
the first row only when *both* rows are present — a port covered by a generic
range alone reads as the empty string, the baseline's gate, because "inside a
range" is not a specific label. Here the question is whether tcp/8080 carries
an explicit type (the port the `selinux.port` operation example labels). The
`|| true` inside the command tolerates a host without `sepolicy`, so it reads
`""` rather than raising; the provisioner installs `policycoreutils-devel`,
which provides `sepolicy`.

::: selinux_se_port
    options:
      members: []

## Reading the runtime and boot modes

The fact example for `Mode`, a reemote original (the baseline ships no mode
fact): `sestatus` answers the whole question in one command and the fact keeps
three fields — `mode` (runtime state: `enforcing`, `permissive` or `disabled`),
`config_mode` (the mode `/etc/selinux/config` selects for the next boot) and
`policy` (the loaded policy name, e.g. `targeted`). Keeping runtime beside
config tells "enforcing now but permissive after reboot" apart from a fully
enforcing host. A disabled subsystem prints only `SELinux status: disabled` —
the mode reads `disabled` and the other fields stay empty.

::: selinux_mode
    options:
      members: []

## Reading the kernel boot parameter side

The fact example for `KernelEnabled`, a reemote original: it runs
`grubby --info=ALL` and reports whether every configured kernel boot entry
enables SELinux. `True` means no entry carries `selinux=0`, `False` means
every entry carries it, and `None` means the entries are mixed, incomplete or
too malformed to determine their SELinux state. This is the next-boot kernel
command-line side of the `selinux.kernel_enabled` operation; the running mode
is the `Mode` fact's answer. `grubby --info=ALL` needs root on RedHat — an
unprivileged run prints nothing and exits 0 — so when the first read comes
back empty the fact re-reads it elevated through the host's auto privilege
method; only a host with no escalation tool installed (or genuinely
unreadable entries) reads as `null`, while an installed tool that refuses the
credential raises `PrivilegeError` and the script reports it as an `ERROR:`
line. The script prints each host's boolean (or `null`) as JSON.

::: selinux_kernel_enabled
    options:
      members: []

## Reading /etc/selinux/config verbatim

The fact example for `SelinuxConfigFile`, the raw-content fact behind
`selinux.config`: it reads `/etc/selinux/config` verbatim through a `test -e`
marker and `cat`, keeping the text without interpreting it, or returns `None`
when the file is absent — never the empty string — so a present-but-empty file
stays distinguishable from a missing one. Keeping the verbatim text lets
`selinux.config` rewrite only the requested assignments while preserving the
stock comments, blank lines and ordering. The parsed boot-time mode is the
`Mode` fact's `config_mode` field.

::: selinux_config_file
    options:
      members: []

## Listing login mappings

The fact example for `SELogin`, a reemote original: `semanage login -ln`
prints one `login seuser range [service]` row per mapping and the fact keys
them by the Linux login name, keeping the SELinux user (`seuser`), the MLS/MCS
range (`mls_range`) and the Service column newer releases add (`service`, `*`
when absent). The `__default__` row is kept like any other — it is the
fallback mapping every unlisted login inherits. This is the read side of
least-privilege user management: the `selinux.login` operation compares
against it before adding, modifying or removing a mapping, and the `SEUser`
fact below reports what each named SELinux user may actually do.

::: selinux_se_login
    options:
      members: []

## Listing SELinux user definitions

The fact example for `SEUser`, a reemote original complementing `SELogin`:
`semanage user -ln` prints one `user prefix level range roles...` row per
definition and the fact keys them by the SELinux user name, keeping the
labeling `prefix`, the MLS `mls_level` and `mls_range`, and the
variable-length `roles` tail as a list — the roles a login mapped to that user
may assume (`staff_u` typically carries `staff_r` and `sysadm_r`, the
confined-administrator pair). Read it with `SELogin` to audit the full
confined-user chain: Linux login -> SELinux user -> allowed roles. This seam
is read-only — no operation edits SELinux user definitions.

::: selinux_se_user
    options:
      members: []

## Listing loaded policy modules

The fact example for `Modules`, a reemote original: `semodule -lfull` lists
*every* module instance in the store as a `priority name format [disabled]`
row — unlike `semodule -l`, which hides disabled instances and lower-priority
duplicates — and the fact keeps them as a list of
`name`/`priority`/`format`/`enabled` entries in listing order. A name may
appear at several priorities (higher wins when names collide), which is why
the fact returns instances rather than a name-keyed dict; priority, format and
enabled state are what the `selinux.module` operation's state machine
compares. A host without `semodule` exits 127 and surfaces as
`CommandNotFoundError`.

::: selinux_modules
    options:
      members: []

## Listing permissive domains

The fact example for `PermissiveDomains`, a reemote original: `semanage
permissive -l` lists the domains running in permissive mode *despite* a
globally enforcing policy — denials are logged but not enforced for them — and
the fact keeps the domain names as a deduplicated list in listing order (the
builtin-types heading is skipped). When troubleshooting a service denial this
is the refined answer: a domain here means someone already carved an exception
for it, which is safer than global permissive mode, and the
`selinux.permissive_domain` operation compares against this list before adding
or removing an exception.

::: selinux_permissive_domains
    options:
      members: []

## Toggling a boolean persistently and at runtime

The boolean operation: `selinux.boolean` sets one kernel security boolean to
`on`/`off`, idempotent on `SEBoolean` — the check-before-executing the
enhancement asked for falls out of the fact-driven model, sparing the
expensive `setsebool -P` policy rewrite on an unchanged boolean. The script
enables `httpd_can_network_connect` (the switch that lets httpd open outbound
connections): its six-request deploy sets the boolean non-persistently `off`
and repeats it, sets it non-persistently `on`, returns to non-persistent
`off`, then sets `on` persistently (`setsebool -P`) and repeats that request.
Every repeat is planned as a change in prepare and reported as a no-op in
apply through the fresh per-step fact cache. `setsebool` writes kernel and
policy state, so the requests are flagged `sudo=True`. The value word is
captured from `SEBoolean` before the demo, and a `finally`-driven restore pass
sets it back persistently, so the host keeps its own boolean setting; a host
where the boolean does not exist (`""`) has nothing to restore.

::: selinux_boolean
    options:
      members: []

## Relabelling a file's context components

The file-context operation: `selinux.file_context` ports the baseline's
`chcon -t` scenario and extends it to the full context — each of `se_type`,
`se_user`, `se_role`, `se_level` is optional, at least one must be given, and
only the components differing from the `FileContext` fact are relabelled. The
script labels httpd's index page with a temporary type (`var_t`) and repeats
it, changes the type to `httpd_sys_content_t` and repeats it (both repetitions
guaranteed no-ops in apply), then asks for the whole context
`system_u:object_r:httpd_sys_content_t:s0` on the same file — a component-wise
no-op once the stock user/role/level already match. `chcon` changes the
*runtime* label only; a relabel reverts it to the persistent database rule,
which is the mapping operation's job below. The requests are flagged
`sudo=True` (the path is root-owned). A `FileExists` probe decides whether
the demo needs a target: a missing `/var/www/html/index.html` is provisioned
by a `files.install` pass first, and the `finally`-driven restore pass either
restorecons an existed-before file's database label back or deletes exactly
what was provisioned.

::: selinux_op_file_context
    options:
      members: []

## Managing a persistent fcontext rule, then relabelling

The mapping operation: `selinux.file_context_mapping` manages one persistent
rule in the local fcontext database — `present=True` adds (`semanage fcontext
-a`) or modifies (`-m`) the rule for a target expression, `present=False`
deletes it (`-d`) — idempotent on the `FileContextMapping` fact. The script
exercises every branch: it adds the `/web(/.*)?` rule with a temporary `var_t`
and repeats it, modifies the rule to `httpd_sys_content_t` and repeats that
(both repetitions guaranteed no-ops in apply), relabels the `/web` tree with
`selinux.restorecon` after the mapping step — the documented remedy for the
operation's own limitation that a database rule never touches labels existing
files carry, the fact-operation pairing the design recommends — then deletes
the rule and repeats the delete. A missing `/web` tree is provisioned by a
`files.directory` pass before the demo (the `FileExists` probe decides), and
the `finally`-driven restore pass deletes a rule the capture did not find or
re-ensures the captured original type, then either relabels the pre-existing
tree from the restored database or removes the tree this script created. All
requests are flagged `sudo=True`.

::: selinux_op_file_context_mapping
    options:
      members: []

## Labelling a network port with add, modify and delete

The port operation: `selinux.port` labels a protocol/port pair and adds the
*modify* capability the baseline's add/remove-only operation lacked —
`present=True` adds an unlabelled port (`semanage port -a`) or changes a
differently-labelled one in place (`-m`), `present=False` deletes the label
(`-d`). Idempotence dispatches on tooling: the `SEPort` fact when `sepolicy`
is installed, otherwise the `SEPorts` table. The script labels tcp/65432
(httpd's alternate port, an unreserved number) with a temporary `ssh_port_t`
and repeats it, modifies the label to `http_port_t` and repeats that, then
deletes the label and repeats the delete — every repetition a guaranteed no-op
in apply, exercising `-a`, `-m` and `-d`. `semanage port` writes the policy
store, so the requests are flagged `sudo=True`. The tcp label table is
captured from `SEPorts` before the demo, and a `finally`-driven restore pass
acts on that snapshot: deleting the label when the port carried none or
re-ensuring the original type when it carried one, so the host keeps its own
port table.

::: selinux_port
    options:
      members: []

## Switching the runtime mode

The mode operation: `selinux.mode` is a reemote original — the baseline ships
no mode operation — setting the *runtime* enforcing state with `setenforce`,
idempotent on the `Mode` fact. The script's four-request deploy ensures
`permissive` and repeats it, then ensures `enforcing` and repeats it, so both
directions of the state machine run on every host: a host starting enforcing
switches permissive, switches back to enforcing (where its restore puts
enforcing back, a no-op), and a host starting permissive no-ops at permissive,
switches to enforcing, and its restore returns it to permissive. Both
repeats are planned as changes in prepare and reported as no-ops in apply.
Two boundaries are deliberate: the boot-time mode in `/etc/selinux/config` is
the config operation's job below, and a *disabled* subsystem raises
`ValueError` — `setenforce` cannot enable SELinux, the transition needs the
config edit, `autorelabel` and a reboot. The requests are flagged `sudo=True`.
The runtime mode is captured from `Mode` before the demo, and a
`finally`-driven restore pass re-ensures it, so no host is left in a mode it
was not found in.

::: selinux_op_mode
    options:
      members: []

## Confining a login to an SELinux user

The login operation: `selinux.login` is a reemote original managing the
Linux-user -> SELinux-user mapping (`semanage login -a/-m/-d`), the core of
least-privilege confined-user management, idempotent on the `SELogin` fact
comparing both the SELinux user and the MLS/MCS range. The script maps the
login `nobody` — validated against NSS, existing on every host, and never
owning a real session, so the confinement is inert — to a temporary `user_u`
(`-a`) and repeats it, modifies the mapping to `staff_u` at range `s0` (`-m`,
the confined-administrator user whose roles the `SEUser` fact reports) and
repeats that, then removes the mapping (`-d`) and repeats the delete. The
repeats are all apply-phase no-ops; the mapping takes effect at the user's
*next* login. `semanage login` writes the policy store, so the requests are
flagged `sudo=True`; the `SELogin` capture ahead of the demo lets the
`finally`-driven restore pass delete a mapping the capture did not find or
re-ensure the original SELinux user and range when the login had one.

::: selinux_login
    options:
      members: []

## Installing and toggling a custom policy module

The module operation: `selinux.module` is a reemote original managing
compiled policy modules through a four-state machine — `present` installs
(`semodule -X <priority> -i <source>`) or re-enables a disabled instance,
`absent` removes (`-r`), `enabled`/`disabled` flip an installed instance
(`-e`/`-d`) — idempotent on the `Modules` fact. The parameter is named
`module_name` because `op()` reserves `name` for the request label (the
baseline's `bool_name` precedent). The script builds the compiled `myhttpd`
package on the hosts themselves with an elevated `Shell` action: it writes a
`myhttpd.te` under `/tmp` (a declaration plus one allow rule, since
`checkmodule` rejects an empty module body) and runs `checkmodule -M -m` and
`semodule_package` elevated through one `sh -c` chain; the tooling
(`checkpolicy`) is already provisioned by `provision_selinux.py`, and a
failed build aborts the script before the demo.
The first deploy installs the `.pp` package twice (the second a guaranteed
no-op in apply); because enabling or disabling an uninstalled module raises
`ValueError` in prepare, a second deploy then disables the installed module
and repeats it, then enables it and repeats that, exercising both state
transitions. The `finally`-driven restore pass uses the `Modules` snapshot — which
classifies each host as `absent`, `enabled`, `disabled` or `mixed` — to remove
the module (state `absent`) on hosts where it was not installed before or
re-assert the captured `enabled`/`disabled` state on a pre-installed host; a
host whose pre-existing instances disagree at different priorities (`mixed`)
is skipped by the demo and the restore alike, because the name-keyed
`-e`/`-d` cannot rebuild that mixture. The `/tmp` build sources are deleted
afterwards. `semodule` rewrites the policy store, so the requests are flagged
`sudo=True`.

::: selinux_module
    options:
      members: []

## Carving a per-domain permissive exception

The permissive-domain operation: `selinux.permissive_domain` is a reemote
original adding or removing one domain from the permissive list (`semanage
permissive -a/-d`), idempotent on the `PermissiveDomains` fact — the safe
alternative to global permissive mode when troubleshooting one service: the
exception is one domain wide, persistent and auditable. The script's
four-request deploy adds the exemption for `httpd_t` and repeats it, then
removes the exemption and repeats the remove; the repeat in each pair is
planned as a change in prepare and reported as a no-op in apply through the
fresh per-step fact cache. The requests are flagged `sudo=True`. The host is
returned to the permissive state it was found in: the script first reads the
exempt list through an *elevated* `Shell` action (an enforcing host denies the
unprivileged store listing) and records per host whether `httpd_t` was already
exempt, and a `finally`-driven pass runs `semanage permissive -d httpd_t ||
true` elevated on hosts where it was enforcing before and `semanage permissive
-a httpd_t || true` on hosts where it was already exempt — unconditionally, so
even an interrupted demo leaves the exemption list as captured. In `--check`
mode the read-only probe runs, but the undo pass is skipped.

::: selinux_permissive_domain
    options:
      members: []

## Relabelling a tree (the stateless contract)

The restorecon operation: `selinux.restorecon` is a reemote original
reapplying the persistent fcontext database to existing files (`restorecon
[-R] [-F] <path>`) — the remedy for `chcon` labels being runtime-only and
database rules never touching existing labels. It is deliberately
**stateless**: no fact compares a whole tree's labels against the database, so
every request yields and reports a change, in the plan and the log, on the
first run and every re-run. The script yields `restorecon -R /var/www/html`
twice and then once more with `force=True` (`-F`, which resets even the
user-customizable user/role/level components) to make the stateless contract
visible — none of the requests is a no-op. `restorecon` itself is harmless to
re-run (it only writes labels that differ). A `FileExists` probe decides
whether the tree must be provisioned first with `files.directory`, and the
`finally`-driven restore pass deletes exactly the tree this script created — a
pre-existing tree keeps standing, since its labels are what `restorecon`
converges on anyway. The requests are flagged `sudo=True`.

::: selinux_restorecon
    options:
      members: []

## Scheduling a full-system relabel

The autorelabel operation: `selinux.autorelabel` is a reemote original
creating the `/.autorelabel` marker (`touch /.autorelabel`) that tells the
next boot to relabel *every* file from the database — the heavy remedy for a
disabled-to-enabled transition (files created while SELinux was off carry no
labels) or severely corrupted contexts. **Warning**: the relabel runs before
services start, can take many minutes, and only happens at the next reboot,
which the operation does not trigger; for one tree, `restorecon` is the
surgical tool. Idempotent on the marker's existence, the script schedules the
relabel twice — the second a guaranteed no-op in apply ("a full relabel is
already pending"). Creating a file at `/` needs root, so the requests are
flagged `sudo=True`. The marker's existence is probed with `FileExists` ahead
of the demo, and the `finally`-driven restore pass deletes it (via
`files.file`) only when the demo created it, so no reboot is left waiting on
a full-filesystem relabel and a marker an operator placed on purpose is left
alone.

::: selinux_autorelabel
    options:
      members: []

## Managing SELinux kernel boot parameters

The kernel-parameter operation: `selinux.kernel_enabled` reconciles
`selinux=0` across every entry reported by `grubby --info=ALL`, idempotent on
the `KernelEnabled` fact. `enabled=True` removes the argument; `enabled=False`
adds it. The change is boot-only: no runtime mode changes and no reboot is
issued. The example captures the original all-kernel Boolean state, then
walks both directions of the state machine with a repeat each way: a host
starting enabled disables, re-ensures disabled (no-op), re-enables and
re-ensures enabled (no-op); a host starting disabled runs the same walk
starting from enable. Both consistent hosts therefore end in their original
state, and the `finally` restore pass re-ensures the capture. Mixed or
unknown hosts are skipped because their original per-entry mixture cannot be
reconstructed from the Boolean fact. Every request is flagged `sudo=True`.

::: selinux_op_kernel_enabled
    options:
      members: []

## Managing /etc/selinux/config at boot

The config operation: `selinux.config` is a reemote original — the baseline
ships no config operation — ensuring the boot-time settings in
`/etc/selinux/config`, and it supersedes the `files.edit` + `files.move`
two-run recipe this example used to demonstrate: the whole spool-and-install
dance is now inside [`config`][reemote.modules.selinux.selinux.config], so one
request in one deploy replaces the snapshot gather, the controller-side gate
and both runs. The script's four-request deploy exercises both shapes: it
first ensures only `SELINUX=permissive` (leaving `SELINUXTYPE` untouched) and
repeats the request as an apply-phase no-op, then ensures both
`SELINUX=enforcing` and `SELINUXTYPE=targeted` and repeats that request as
another no-op. Each setting is optional — `None` leaves that key untouched.
Internally the operation reads the file's text with the `SelinuxConfigFile`
content fact, drops every existing assignment of each requested key
(commented ones included) and appends `KEY=value` unquoted; a file that
already holds exactly the wanted assignments is a no-op. When the content
differs, the request sends an unprivileged `scp` spooling the new text to a
deterministic `/tmp` path (transfers never elevate), then an elevated `sh -c`
that copies it over the file, chmods it `0644` and removes the spool — the
request's `sudo=True` covers the install only. The settings take effect at the
*next reboot*; switching a *disabled* subsystem to enforcing additionally
needs `selinux.autorelabel` before that reboot. The file's full text is
captured through `SelinuxConfigFile` before the demo, and a `finally`-driven
restore pass writes the captured `SELINUX`/`SELINUXTYPE` values back — or
deletes a config file the demo created — so the host keeps its own boot
settings.

::: selinux_config
    options:
      members: []
