# Migrating Ansible roles

## Migrating a handler

A handler is the single most common Ansible construct: a task carries
`notify: restart nginx`, and the named handler in `handlers/` runs once at the
end of the play, on the hosts where a notifying task actually *changed*
something. Under a barrier-free `run()` deploy, reemote has **no first-class
handler** — there is no `notify:` keyword and no event bus — because a deploy body
cannot observe its own earlier outcomes: `ctx.changed` flows one way (operation →
driver → [`ApplyReport`][reemote.drivers.ApplyReport]), and branching on it inside
a single deploy would make the prepare and apply phases yield different request
sequences, tripping [`DeterminismError`][reemote.drivers.DeterminismError].

The migration is therefore not a keyword swap but a **shape** change: the
notification read moves out of the deploy and into the gap *between* two
complete prepare/apply cycles. [`reemote.handlers`](handlers.md) packages that
shape into two helpers so you stop hand-rolling a bespoke
`notifying_hosts`/`build_restart_*` pair. Under a `run_waves` role this split is
not needed — a `checkpoint` [barrier](stages.md) closes the notifying wave and
resumes the body with its report slice, so `changed_hosts` runs in stream; the
two-deploy shape below is the **barrier-free** idiom, and its in-stream twin is
[A handler as an in-stream `checkpoint`](examples/core/waves.md#a-handler-as-an-in-stream-checkpoint).

### The mapping

| Ansible | reemote |
| --- | --- |
| `notify: restart nginx` on a task | `name=` the request; collect those names into a notifying set |
| the handler in `handlers/` | [`restart_handler(hosts, services)`][reemote.handlers.restart_handler] |
| "did this task change?" | [`changed_hosts(report, names)`][reemote.handlers.changed_hosts] over the run's `ApplyReport` |
| flush once, at end of play, per changed host | free: the second deploy runs after pass 1's apply join, at most one restart per notified host |
| a converged play queues nothing | an empty frozen set yields an empty deploy — no request at all |

### The process

1. **Split the play into two deploys.** Pass 1 is the notifying tasks (installs,
   config writes); pass 2 is the handler. Keep pass 1 branch-free so both of its
   phases agree.
2. **Name every notifying request.** The `name=` you give each [`op`][reemote.core.op]
   is what selects it later — the analogue of the string in `notify:`. Gather
   those names into a module-level `frozenset`.
3. **Read the report between the two runs.**
   [`changed_hosts(report, NOTIFYING)`][reemote.handlers.changed_hosts] makes one
   pass over pass 1's [`ApplyReport`][reemote.drivers.ApplyReport] and freezes the
   hosts whose *named* entries reported `changed` into a `frozenset[str]`. A
   `changed` entry is trustworthy — the driver is fail-fast, so a non-zero exit
   raises [`CommandError`][reemote.hosts.CommandError] rather than logging a
   change — and a skipped entry (a `when` guard failed) never queues.
4. **Build the handler deploy from the frozen set.**
   [`restart_handler(changed, "nginx", ...)`][reemote.handlers.restart_handler]
   closes over that set and returns a deploy-shaped callable yielding one
   [`systemd.service`][reemote.modules.systemd.systemd.service]`(restarted=True)`
   per service, for the notified hosts only. Because its branch consults a
   snapshot taken *before* its own prepare phase, both phases resolve it
   identically and the determinism guard holds.
5. **Run pass 2.** The restart happens in a second full prepare/apply cycle (a
   `run_waves` role needs no pass 2 — its `checkpoint` read is in-stream).

### Before / after

```yaml
# Ansible -------------------------------------------------------------
# tasks/main.yml
- name: Install nginx
  package: { name: nginx }
  notify: restart nginx
- name: Write nginx config
  copy: { src: app.conf, dest: /etc/nginx/conf.d/app.conf }
  notify: restart nginx

# handlers/main.yml
- name: restart nginx
  service: { name: nginx, state: restarted }
```

```python
# reemote -------------------------------------------------------------
from reemote import changed_hosts, dnf, files, op, restart_handler, run

NOTIFYING = frozenset({"Install nginx", "Write nginx config"})

def configure_nginx(host):
    yield op(dnf.packages, name="Install nginx", packages=("nginx",), sudo=True)
    yield op(files.install, name="Write nginx config",
             content=APP_CONF, dest="/etc/nginx/conf.d/app.conf", sudo=True)

async def main() -> None:
    _, report, _ = await run(inventory, configure_nginx)   # pass 1: notifying tasks
    changed = changed_hosts(report, NOTIFYING)             # the notification read
    restart = restart_handler(changed, "nginx")            # pass 2: the handler
    await run(inventory, restart)                          # restart on changed hosts
```

The runnable version of this — with a `when=is_redhat` guard, `--dry` handler
preview and inventory loading — is
[`handler_restart.py`](examples/core/composition.md#restarting-a-service-only-when-a-notifying-operation-changed).

### What to watch

- **`restarted=True` restarts a running unit only.** The operation's default
  `running=True` starts a stopped one, so a first pass over a freshly-installed,
  stopped unit starts it — matching `state: restarted` after an install.
- **A `dry=True` preview of pass 1 cannot know whether the handler will fire**
  (Ansible check mode skips handlers for the same reason). A `dry=True` preview
  of pass 2 *is* honest: its branch consults pass 1's frozen outcome, not
  pre-deployment state.
- **A reload, not a restart, is a one-word swap.**
  [`reload_handler(hosts, services)`][reemote.handlers.reload_handler] is the
  same factory pinned to
  [`systemd.service`][reemote.modules.systemd.systemd.service]`(reloaded=True)` —
  the reload-on-config-change half of a role that also restarts on other changes
  (a config/vhost write queues a reload while a package or default-vhost change
  queues a restart). To pick the verb at run time, or reach for `state: started`,
  use the general
  [`service_handler(hosts, services, action=...)`][reemote.handlers.service_handler]
  with `action="restarted"`, `"reloaded"` or `"running"`; `restart_handler` and
  `reload_handler` are thin wrappers over it.
- **A handler that `notify:`s another handler has no first-class analogue.**
  Ansible chains handlers (a role's `restart webserver` handler itself carrying
  `notify: restart php-fpm`); reemote handlers are flat — one frozen
  [`changed_hosts`][reemote.handlers.changed_hosts] set feeds one
  [`service_handler`][reemote.handlers.service_handler]. The chain collapses to
  listing every downstream service in the single pass-2 call —
  `restart_handler(changed, ("nginx", "php-fpm"))` restarts both on the notified
  hosts. That is equivalent here, but a hand-composition rather than a keyword:
  order the `services` tuple to reproduce the chain's ordering (upstream first).
- **A handler that is not a systemd service action has no factory — and the
  shape depends on its body.** An *operation-bodied* handler (one whose work
  is expressible as operations — a `sysctl` reload, a `firewalld` reload)
  migrates as a hand-built deploy: a function closing over
  `changed_hosts(...)` that `return`s for hosts outside the set and `yield`s
  your requests for those inside it. A *command/shell/script-bodied* handler
  has no operation to yield — a bare command inside a deploy raises
  [`ActionInDeployError`](guide.md#actions). Compose the notification read
  with the command-task recipe instead: `changed_hosts(report, NOTIFYING)`
  between runs, then
  [`gather_action(notified, Shell, command=..., sudo=True)`](guide.md#actions)
  **outside** any deploy, on the notified hosts only. The command's exit
  status is data in the `Result` — interpret it yourself and raise
  [`CommandError`][reemote.hosts.CommandError] on non-zero (the
  [build-from-source](#migrating-a-build-from-source-role) recipe's action
  step is the same shape).
- **`reload_handler`/`restart_handler` are not faithful substitutes for a
  command handler.** The reload/restart verb acts only on an *already-running*
  unit; on a stopped unit the verb is skipped and the operation's default
  `running=True` **starts the unit instead** — so the handler's own command
  never runs, and the service ends up started where the play may have
  deliberately left it stopped. The NFS role is the worked counterexample:
  its `reload nfs` handler is `command: exportfs -ra`, and on the default path
  (`nfs_exports: []`) the service-start task is skipped — yet Ansible runs
  `exportfs -ra` whenever `/etc/exports` changed, with the unit still stopped.
  `reload_handler(changed, "nfs-kernel-server")` would start the unit the gate
  left stopped and never run `exportfs`. The faithful shape for a `run()`
  program is the gather above.
- **Under `run_waves` the same handler needs no gather.** A bare command *is*
  spellable inside a deploy body once the body is resumable: an
  `act(Shell, ...)` [barrier](stages.md) runs it in the wave the
  notification checkpoint just closed, and the `Result` it resumes the body with
  is still data, so the body raises [`CommandError`][reemote.hosts.CommandError]
  itself on a non-zero exit. That is how the migrated
  [`nfs`](https://github.com/kimjarvis/reemote-examples/blob/main/docs/roles/nfs.md) library role runs its `reload nfs` handler.
- For the full rationale and the reference signatures, see the
  [handlers guide section](guide.md#change-notification-handlers) and the
  [handlers reference](handlers.md).

## Migrating host_vars

Ansible's `host_vars/<name>.yml` (and its sibling `group_vars/`) let an
inventory carry arbitrary per-host data — a `java_home`, a package list, a
config knob — that a role consumes with `{{ java_home }}`. reemote has **no
separate vars tree**: the inventory entry *is* the vars file. Any key beyond
the six the schema recognises (`host`, `family`, `connection`, `privilege`,
`tags`, `roles`) is preserved verbatim on the materialised
[`Host`][reemote.hosts.Host] as `host.extra`, because
[`InventoryEntry`][reemote.hosts.InventoryEntry] is declared with
`extra="allow"`. A deploy reads those keys the same way it reads `host.name`,
`host.family` or `host.tags` — as static inventory data a `when` guard may
also consult.

### The mapping

| Ansible | reemote |
| --- | --- |
| `host_vars/web1.yml: java_home: /opt/java` | a `java_home` key on the inventory entry — reaches the deploy as `host.extra["java_home"]` |
| `{{ java_home }}` in a task or template | `host.extra["java_home"]` (or `host.extra.get("java_home", DEFAULT)`) inside the deploy generator |
| `group_vars/webservers.yml` | no first-class analogue; a module-level `dict` keyed by a shared tag (`host.tags`), or a `when=…` guard reading `host.extra`, fills the role |
| role `defaults/main.yml` | module-level Python constants the deploy falls back to when `host.extra` is silent |

### The process

1. **Put the variable on the inventory entry.** Any key that is not one of
   the six the [`InventoryEntry`][reemote.hosts.InventoryEntry] schema
   claims is preserved by `extra="allow"` and folded into `Host.extra` by
   [`Host.from_inventory`][reemote.hosts.Host.from_inventory] — no schema
   change, no `vars:` sub-mapping needed.
2. **Read it in the deploy body.** `host.extra["java_home"]` is the analogue
   of `{{ java_home }}`. Use `host.extra.get("java_home", DEFAULT)` when the
   role carries a default (Ansible's `defaults/main.yml` shape).
3. **Keep it hashable if it reaches an `op()` argument.** A list of packages
   in `host.extra` must be converted to a tuple before being passed as
   `packages=` — every request argument is `hash()`-checked, and a list is
   not hashable (see [Guide — Deploy scripts](guide.md#deploy-scripts)).
4. **Guard with it when the role is conditional.** `host.extra` is static
   inventory data, so `when=lambda host: host.extra.get("install_java", False)`
   is legal — reading a fact inside a guard is not.

### Before / after

```yaml
# Ansible -------------------------------------------------------------
# inventory/host_vars/web1.yml
java_home: /opt/java-21
java_packages:
  - java-21-openjdk
  - java-21-openjdk-devel

# roles/java/tasks/main.yml
- name: Install Java packages
  package: { name: "{{ item }}" }
  loop: "{{ java_packages }}"
- name: Set JAVA_HOME
  lineinfile:
    path: /etc/profile.d/java.sh
    line: 'export JAVA_HOME={{ java_home }}'
    create: yes
```

```python
# reemote -------------------------------------------------------------
# inventory.json (an entry carrying the vars inline)
# {
#   "host": "web1",
#   "family": "RedHat",
#   "connection": {"address": "192.0.2.20", "username": "deploy"},
#   "java_home": "/opt/java-21",
#   "java_packages": ["java-21-openjdk", "java-21-openjdk-devel"]
# }

from reemote import dnf, files, op

JAVA_HOME_DEFAULT = "/opt/java"

def java_role(host):
    packages = tuple(host.extra.get("java_packages", ("java-21-openjdk",)))
    java_home = host.extra.get("java_home", JAVA_HOME_DEFAULT)
    yield op(dnf.packages, name="Install Java packages",
             packages=packages, sudo=True)
    yield op(files.install, name="Set JAVA_HOME",
             content=f"export JAVA_HOME={java_home}\n",
             dest="/etc/profile.d/java.sh", sudo=True)
```

### What to watch

- **`host.extra` is a plain `dict[str, Any]` with no schema.** A typo'd key
  returns `None` from `.get()`, not an error. Where a role needs a guarantee,
  validate the mapping yourself — a module-level pydantic model built from
  `host.extra` at the top of the deploy is one shape; the current inventory
  schema deliberately leaves that decision to the caller.
- **Lists must become tuples before reaching `op()`.** Every request argument
  is hash-checked; `packages=host.extra["java_packages"]` raises
  [`UnhashableArgumentError`][reemote.core.UnhashableArgumentError] when the
  value is a `list`. Wrap the read in `tuple(...)`.
- **`group_vars` has no first-class analogue.** The inventory entry is
  per-host, so shared defaults live in Python (a module-level dict keyed by a
  tag in `host.tags`, a `sub_deploy(...)` guard, or plain constants the deploy
  falls back to). The static classifiers `host.family` and `host.tags` are what
  the deploy branches on to select them.
- **`host.extra` is safe inside a `when` guard.** It is static inventory
  data — it never changes between the prepare and apply passes — so the
  determinism guard is happy. Reading a fact inside a guard is not.
- **A typed `vars` sub-mapping is a design choice, not a limitation.** The
  inventory could grow a `vars: dict[str, Any]` key (or a
  `RoleVars(BaseModel)` schema) if a project wants the vars grouped under one
  namespace instead of sitting alongside `connection`/`privilege`. Today,
  `extra="allow"` already carries the data; the shape of the read is up to
  the deploy.

## Migrating include_vars OS dispatch

A role that supports several distributions usually carries one var file per
OS — `vars/RedHat.yml`, `vars/Debian.yml` — and pulls the right one in at run
time with `include_vars: "{{ ansible_os_family }}.yml"`, keyed on a **gathered
fact**. Every later task then references `{{ nginx_package }}`, which resolves
to a different value on each host. reemote has no `include_vars`, and under a barrier-free `run()` deploy the
deeper problem is that a deploy **cannot read a fact and branch on it**: the
runner executes the deploy twice (prepare, then apply), so a generator body
that reads [`server.LinuxDistribution`][reemote.modules.server.server.LinuxDistribution]
and picks a package from it yields a different request sequence per phase and
trips [`DeterminismError`][reemote.drivers.DeterminismError] (see
[Guide — Determinism](guide.md#determinism)). Under `run_waves` that read is a
`fact` [barrier](stages.md) the body awaits in stream, so a role branches on a
live distribution with no pre-gathered snapshot — see
[Branching on a `fact` barrier](examples/core/waves.md#branching-on-a-fact-barrier-in-one-stream).
The gather → snapshot → factory recipe below is the barrier-free path.

The migration is the same **shape** change the handler and the two-deploy split
use: the fact-driven selection moves *out* of the deploy and into the gap
*before* it. Gather the distribution once, freeze a per-host package map, and
close the deploy over that map — the **gather → snapshot → factory** recipe.
The deploy then branches on an ordinary `dict` lookup of data captured before
its own prepare phase, so both phases resolve it identically and the
determinism guard holds.

`ansible_os_family` has a direct reemote equivalent: the
[`server.LinuxDistribution`][reemote.modules.server.server.LinuxDistribution]
fact returns a `family` field — the Ansible-style OS family the distro groups
under (`RedHat`, `Debian`, `Suse`, `Archlinux`, `Alpine`, …), resolved from the
distro id and its `ID_LIKE`. Key the dispatch table on `family` and one entry
covers a whole family — RHEL, RedHat, Rocky, AlmaLinux and Fedora all collapse
to `RedHat` — instead of enumerating every distribution name.

### The mapping

| Ansible | reemote |
| --- | --- |
| `vars/RedHat.yml`, `vars/Debian.yml` | a module-level table keyed by OS family |
| `ansible_os_family` | the gathered `LinuxDistribution` `family` field |
| `include_vars: "{{ ansible_os_family }}.yml"` | [`gather_fact(hosts, LinuxDistribution)`][reemote.drivers.gather_fact] before the run, mapped to that table by `family` |
| `{{ nginx_package }}` in a task | `packages_by_host[host.name]` read inside the factory-built deploy |
| dispatch resolved at play time from a gathered fact | dispatch resolved once, frozen into a `dict`, then closed over — both phases agree |
| a converged host with no matching var file | a host absent from the frozen map yields nothing — the deploy `return`s early |

### The process

1. **Gather the fact up front.** Materialize the inventory with
   [`Host.from_inventory`][reemote.hosts.Host.from_inventory] and read the
   distribution across all hosts at once with
   [`gather_fact(hosts, server.LinuxDistribution)`][reemote.drivers.gather_fact]
   — it fans `LinuxDistribution.process` out concurrently and returns a
   `{host.name: {"name", "family", "major", "minor", "release_meta"}}` mapping.
   Filter the host list yourself first if only a subset should be gathered; the
   `gather_fact` fan-out has no `when` parameter of its own.
2. **Snapshot it into a per-host map.** Translate each host's gathered
   `family` (or `name`/`major` when a role splits finer) through a
   module-level table into the concrete request data — the package manager and
   the package tuple. Freeze the result into a plain `dict[str, ...]`. Keep
   every value **hashable**: a package list must become a `tuple` before it can
   reach `op()`.
3. **Close the deploy over the map.** A factory `build_install(packages_by_host)`
   returns a deploy generator whose branch reads `packages_by_host.get(host.name)`
   — a lookup on data captured *before* this deploy's prepare phase, never a
   live fact. Hosts the snapshot does not cover `return` early and queue
   nothing.
4. **Run it.** [`run(inventory, deploy)`][reemote.drivers.run] builds its own
   fresh hosts and closes them; the gather's hosts are separate, so close them
   yourself once the snapshot is taken.

### Before / after

```yaml
# Ansible -------------------------------------------------------------
# roles/web/vars/RedHat.yml
nginx_package: nginx
# roles/web/vars/Debian.yml
nginx_package: nginx-full

# roles/web/tasks/main.yml
- name: Load OS-specific vars
  include_vars: "{{ ansible_os_family }}.yml"
- name: Install nginx
  package: { name: "{{ nginx_package }}" }
```

```python
# reemote -------------------------------------------------------------
import asyncio

from reemote import Host, apt, dnf, gather_fact, op, run, server, validate_inventory

# The OS-specific vars, as a module-level table keyed by the OS family
# LinuxDistribution reports -- one vars/<family>.yml per family, collapsed into
# data the factory can read. One entry now covers a whole family: RHEL, RedHat,
# Rocky, AlmaLinux and Fedora all report family "RedHat". The value carries the
# package manager too, so the dispatch swaps apt for dnf as well as the package
# name.
WEB_BY_FAMILY = {
    "RedHat": (dnf, ("nginx",)),
    "Debian": (apt, ("nginx-full",)),
}

def build_install(web_by_host):
    """Factory: close over the frozen per-host dispatch map."""
    def install_web(host):
        entry = web_by_host.get(host.name)
        if entry is None:                 # no matching distro -> queue nothing
            return
        pkg_mod, packages = entry
        yield op(pkg_mod.packages, name="Install nginx",
                 packages=packages, sudo=True)
    return install_web

async def main() -> None:
    inventory = ...                        # loaded + validate_inventory(...)
    # 1. Gather the distribution across all hosts, concurrently.
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        distro = await gather_fact(hosts, server.LinuxDistribution)
    finally:
        for host in hosts:
            await host.aclose()            # gather_fact does not close them
    # 2. Snapshot: freeze the per-host dispatch map from the gathered family.
    web_by_host = {
        name: WEB_BY_FAMILY[info["family"]]
        for name, info in distro.items()
        if info["family"] in WEB_BY_FAMILY
    }
    # 3+4. Close the deploy over the frozen map and run it.
    await run(inventory, build_install(web_by_host))

asyncio.run(main())
```

The runnable version of this shape — a `gather_fact` snapshot frozen into a
factory-built second deploy — is
[`two_deploy_split.py`](examples/core/composition.md#splitting-a-fact-dependent-deploy-in-two),
which branches on `dnf.DnfPackages` instead of `LinuxDistribution` but uses the
identical gather → snapshot → factory sequence.

### What to watch

- **The dispatch data must be hashable.** Every `op()` argument is
  `hash()`-checked, so a package list from a var table must be a `tuple`, not
  a `list`, or the request raises
  [`UnhashableArgumentError`][reemote.core.UnhashableArgumentError].
- **The snapshot is frozen.** If a host's distribution changed between the
  gather and the run — it will not, mid-script — the deploy would still plan
  against the snapshot. That is the same no-mid-run-replanning guarantee the
  determinism rule always makes; here the boundary is a point the script
  controls.
- **Gather and run use different host objects.** `gather_fact` opens the
  connections of the hosts you hand it and does **not** close them;
  [`run`][reemote.drivers.run] builds its own hosts from the inventory and
  closes those. Close the gather's hosts yourself once the snapshot is taken.
- **A `when` guard cannot read the fact.** `host.family` and `host.tags` are
  static inventory data a guard may consult; `LinuxDistribution` is not. If
  the OS is already known statically — carried on the inventory entry — you do
  not need to gather at all: that is the
  [host_vars migration](#migrating-host_vars), reading `host.extra` directly.
- **Key the dispatch on `family`, not `name`.** `family` is the Ansible-style
  OS family (`RedHat`, `Debian`, `Suse`, `Archlinux`, `Alpine`, …) that groups
  the RHEL rebuilds and the Debian derivatives, so one table entry covers a
  whole family — the direct equivalent of `ansible_os_family`. `name` is the
  per-distro pretty form (`RedHat`, `Rocky Linux`, `Ubuntu`, …); reach for it,
  or `major`/`release_meta`, only when a role splits finer than a family. An
  unrecognised distro's `family` falls back to its `name`, and a host with no
  release files reports `family=None` — neither matches a family key, so it
  queues nothing. See the [server reference](modules/server.md) for the full
  return shape.
- **An init-system dispatch gathers `InitSystem`.** A role that branches on
  `ansible_facts.service_mgr` — `geerlingguy.firewall`'s mutually exclusive
  `service_mgr == 'systemd'` (a unit file) and `service_mgr != 'systemd'` (an
  init script) tasks — has the same shape: gather
  [`server.InitSystem`][reemote.modules.server.server.InitSystem] up front with
  `gather_fact`, freeze the per-host choice, and close the deploy over it.
  `InitSystem` returns which init system owns PID 1 — `"systemd"`, `"openrc"`,
  `"upstart"`, `"sysvinit"`, `"runit"`, `"dinit"` or `"unknown"` — the direct
  equivalent of `service_mgr`, keyed beside `family` when a role splits on both
  the OS family and the service manager.

## Migrating Jinja2 templates

Ansible's `template:` module is one of the most common ways to write a config
file: a `.j2` file on the control node, rendered with the play's variables —
including facts `register`ed from earlier tasks — and copied to a `dest`.
reemote has **no `files.template` operation**, and cannot grow one that behaves
like Ansible's, for two structural reasons that fall straight out of the
determinism model.

**1. A render context is unhashable, and every request argument is
`hash()`-checked.** A template's `variables` would travel through
[`op(...)`][reemote.core.op] into an
[`OperationRequest`][reemote.core.OperationRequest], which must stay *hashable*
so the runner can compare the prepare-phase and apply-phase request sequences
for equality. A Jinja2 context is naturally a `dict` — and a realistic one is
nested (a list of upstream maps, a mapping of vhosts) — but a `dict`/`list` is
unhashable and raises
[`UnhashableArgumentError`][reemote.core.UnhashableArgumentError] at the `op()`
line. The only legal spelling would be a flat tuple of `(key, value)` pairs with
immutable values, which cannot express the structures a real template loops
over. The example suite enforces this statically: `tests/core/test_examples.py`
rejects any mutable container literal handed to `op(...)`.

**2. There is no way to inject a host fact into a render inside a `run()`
deploy.** The
Ansible idiom `stat` → `register: cert` → `template: … vars: {has_cert:
cert.stat.exists}` feeds a *gathered fact* into the render. A `run()` deploy
cannot: the runner executes the deploy generator twice (prepare against
pre-deployment state, apply against live state), so a body that reads
[`files.FileExists`][reemote.modules.files.files.FileExists] and renders
differently on the answer yields a different request sequence per phase and
trips [`DeterminismError`][reemote.drivers.DeterminismError] (see
[Guide — Determinism](guide.md#determinism)). reemote renders control-side from
*static* data only; a live fact can never reach a `run()` render inside the
deploy. Under `run_waves` the fact is a `fact` [barrier](stages.md) the body
awaits in stream and renders against there — which is how the
[`apache`](https://github.com/kimjarvis/reemote-examples/blob/main/docs/roles/apache.md) role turns a per-vhost `FileExists` read into its
rendered config; see
[Branching on a `fact` barrier](examples/core/waves.md#branching-on-a-fact-barrier-in-one-stream).

The migration is the same **shape** change the handler and include_vars
migrations use, with a render step dropped into the gap: **pre-render
control-side in `main()`, between deploys.** Gather the facts you need into a
frozen snapshot, render the template yourself against that snapshot plus static
inventory data, and hand the resulting `str` to
[`files.install`][reemote.modules.files.files.install]`(content=…)`. The
rendered string is an ordinary hashable value computed *before* the deploy
generator ever runs, so both phases see the identical text and the determinism
guard holds — and the fact's influence enters through the snapshot, never a live
read inside the deploy. This solves both problems at once: the unhashable `dict`
context stays in `main()`, where no request hashes it, and the host fact is
captured by [`gather_fact`][reemote.drivers.gather_fact], where a deploy *is*
allowed to use it.

### The mapping

| Ansible | reemote |
| --- | --- |
| `template: {src: example.conf.j2, dest: /etc/…}` | render the text yourself in `main()`, then `files.install(content=rendered, dest=/etc/…)` |
| `vars:` / `host_vars` fed to the render | static inventory data (`entry["host"]`, `host.extra`) read while rendering |
| `register: cert` + `{{ cert.stat.exists }}` in the template | [`gather_fact(hosts, files.FileExists, path)`][reemote.drivers.gather_fact] frozen into a snapshot before the render |
| Jinja2 `{{ }}`/`{% %}` resolved on the control node at task time | the same — but *you* own the Jinja2 `Environment`; reemote ships no template engine |
| one rendered file per host | a `{host.name: rendered_str}` map the deploy closes over |

### The process

1. **Gather the fact up front.** Materialize the inventory with
   [`Host.from_inventory`][reemote.hosts.Host.from_inventory] and read the
   cert's existence across all hosts at once with
   [`gather_fact(hosts, files.FileExists, CERT)`][reemote.drivers.gather_fact] —
   it fans `FileExists.process` out concurrently and returns a
   `{host.name: bool}` snapshot. Filter the host list yourself first if only a
   subset should be gathered; `gather_fact` has no `when` parameter of its own.
2. **Render control-side.** Build each host's Jinja2 context from *static*
   inventory data (`entry["host"]`, `entry.get("port")`, `host.extra`) plus the
   frozen snapshot, render the template text with your own `Environment`, and
   freeze the results into a plain `dict[str, str]` keyed by `host.name`. The
   fact enters here — in `main()`, before any deploy — never inside a generator.
3. **Close the deploy over the rendered map.** A factory
   `build_install(rendered_by_host)` returns a deploy that yields
   [`op(files.install, content=rendered_by_host[host.name], …)`][reemote.core.op]
   — a lookup on data captured *before* this deploy's prepare phase. Hosts the
   map does not cover `return` early and queue nothing.
4. **Run it.** [`run(inventory, deploy)`][reemote.drivers.run] builds its own
   fresh hosts and closes them; the gather's hosts are separate, so close them
   yourself once the snapshot is taken.

### Before / after

```yaml
# Ansible -------------------------------------------------------------
# roles/nginx/tasks/main.yml
- name: Check for a TLS certificate
  stat: { path: /etc/ssl/private/example.pem }
  register: cert
- name: Write nginx config
  template:
    src: example.conf.j2
    dest: /etc/nginx/conf.d/example.conf
    mode: "0644"
  vars:
    has_cert: cert.stat.exists

# roles/nginx/templates/example.conf.j2
# server {
#     listen {{ port }};
#     server_name {{ server_name }};
# {% if has_cert %}
#     listen 443 ssl;
#     ssl_certificate /etc/ssl/private/example.pem;
# {% endif %}
# }
```

```python
# reemote -------------------------------------------------------------
import asyncio

from jinja2 import Environment, StrictUndefined  # your own dependency now

from reemote import Host, files, gather_fact, op, run, validate_inventory

CERT = "/etc/ssl/private/example.pem"
DEST = "/etc/nginx/conf.d/example.conf"

# The template text (Ansible's templates/example.conf.j2), held on the control
# machine as a plain string. You render it yourself, before the deploy runs.
NGINX_CONF = """\
server {
    listen {{ port }};
    server_name {{ server_name }};
{% if has_cert %}
    listen 443 ssl;
    ssl_certificate {{ cert }};
{% endif %}
}
"""

# The renderer's choices are now YOURS; reemote only ever sees the finished
# string. Match Ansible's environment: trim_blocks=True (drop the newline
# after a block tag) and keep_trailing_newline=True (preserve the final one).
ENV = Environment(
    undefined=StrictUndefined, trim_blocks=True, keep_trailing_newline=True
)


def build_install(rendered_by_host):
    """Factory: close over the per-host text rendered before the run."""
    def install_conf(host):
        content = rendered_by_host.get(host.name)
        if content is None:                 # nothing rendered for this host
            return
        yield op(files.install, name="Write nginx config",
                 content=content, dest=DEST, mode="0644", sudo=True)
    return install_conf


async def main() -> None:
    inventory = ...                        # loaded + validate_inventory(...)
    # 1. Gather the cert-existence fact across all hosts, concurrently.
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        has_cert = await gather_fact(hosts, files.FileExists, CERT)
    finally:
        for host in hosts:
            await host.aclose()            # gather_fact does not close them
    # 2. Render control-side: static inventory data + the frozen snapshot. The
    #    fact (has_cert) enters HERE, in main(), never inside the deploy.
    rendered_by_host = {
        entry["host"]: ENV.from_string(NGINX_CONF).render(
            port=entry.get("port", 80),
            server_name=entry["host"],
            cert=CERT,
            has_cert=has_cert[entry["host"]],
        )
        for entry in inventory
    }
    # 3+4. Close the deploy over the rendered map and run it.
    await run(inventory, build_install(rendered_by_host))


asyncio.run(main())
```

The runnable version of the gather → snapshot → factory shape this builds on —
frozen between two deploys — is
[`two_deploy_split.py`](examples/core/composition.md#splitting-a-fact-dependent-deploy-in-two);
swap its `DnfPackages` snapshot for a `FileExists` snapshot and its second
deploy for a `files.install` of your own rendered text.

### What to watch

- **The rendered `content` is a plain `str`.** It is hashable, compares by value
  across the two phases, and needs no identity-stable module-level stream — the
  `files.put`-style stream contract does not apply to `files.install`. This is
  exactly why the render belongs in `main()`: the unhashable `dict` context
  never reaches a request.
- **The snapshot is frozen.** A cert provisioned between the gather and the run
  is not seen — the same no-mid-run-replanning guarantee the determinism rule
  always makes. When an *earlier deploy* creates the cert, gather *after* that
  deploy's apply join (the two-deploy split), so the render reads the state run 1
  actually left behind.
- **Gather and run use different host objects.** `gather_fact` opens the
  connections of the hosts you hand it and does **not** close them;
  [`run`][reemote.drivers.run] builds and closes its own. Close the gather's
  hosts once the snapshot is taken.
- **A root-owned `dest` needs `sudo=True`.** `files.install` spools the text to a
  `/tmp` path over unprivileged scp, then installs it elevated, so it converges
  `/etc/...` from one request; the transfer stays unprivileged regardless.
- **Per-host rendering is a dict keyed by `host.name`.** A host the rendered map
  does not cover queues nothing — the deploy `return`s early — so a subset gather
  and a `when`-guarded deploy compose the same way they do in the
  [include_vars migration](#migrating-include_vars-os-dispatch).
- **Reproduce Ansible's environment when you hand-render.** Ansible renders
  with `trim_blocks=True` (the newline after a `{% … %}` block tag is dropped)
  and preserves trailing newlines; a bare `Environment()` does neither, so the
  bytes diverge. A template that is exactly `"{{ var }}"` also resolves to the
  variable's *native type* — an int `0` stays `0`, so `default(500, true)`
  yields `500`, not `0` — which a stringify-first renderer gets wrong. And a
  variable that both gates a task (`when: x | bool`) and renders verbatim must
  keep its raw value for the render: derive a separate bool for the gate, or
  you render `True` where Ansible renders `1`. The PHP role renders every
  template in pure Python (`reemote/roles/php.py` in `reemote-examples`) and was verified
  byte-identical to Jinja2 under these defaults.

## Migrating a validate hook

Ansible's `copy:` and `template:` modules take a `validate:` command —
`validate: nginx -t -c %s` — that runs against the **staged** file before it is
moved into place. A non-zero exit fails the task and the destination is never
touched, so a malformed config can never reach `/etc/nginx/nginx.conf`. The `%s`
is a placeholder for the temporary file Ansible wrote the content to; the check
therefore runs on the very bytes about to land, not on some earlier copy.

[`files.install`][reemote.modules.files.files.install] closes this gap with a
`validate=` parameter, and it is atomic for the same structural reason the whole
spool-and-install write is: the operation yields three commands from ONE request
— an unprivileged `InstallSpoolCommand` scp to a dest-derived `/tmp` spool, an
optional `InstallValidateCommand` run against that spool, and the elevated
`InstallCommand` that copies the spool into place. The driver is fail-fast, so a
non-zero validator exit raises
[`CommandError`][reemote.hosts.CommandError] *before* the install command is ever
sent: the original file stays exactly as it was. [`files.transform`][reemote.modules.files.files.transform]
forwards `validate=` straight to the install, so a transformed root-owned config
gains the same guard.

### The mapping

| Ansible | reemote |
| --- | --- |
| `validate: nginx -t -c %s` on `copy:`/`template:` | `files.install(validate="nginx -t -c {spool}")` |
| `%s` — the staged temp file | `{spool}` — the dest-derived `/tmp` spool path |
| the destination path inside a validator | `{dest}` — substituted with the install target |
| non-zero exit fails the task, dest untouched | non-zero exit raises `CommandError` before the install command runs |
| `validate` runs with the task's `become` | the validator inherits the request's `sudo`/`su`/`doas` |

### The process

1. **Produce the content control-side.** A static file becomes a `str`;
   a Jinja2 template is pre-rendered in `main()` exactly as the
   [Jinja2 migration](#migrating-jinja2-templates) describes. Either way
   `files.install` sees a plain hashable `content`.
2. **Write the validator as a template string.** `validate=` is a plain `str`
   carrying `{spool}` and/or `{dest}` placeholders — hashable and identical
   across the prepare and apply phases, so it never trips the determinism guard.
   Both placeholders are substituted with shell-quoted paths, so a `dest` with
   spaces stays one argument.
3. **Pass it to `files.install` (or `files.transform`).** The validator is
   injected between the spool transfer and the elevated install automatically;
   there is nothing to sequence by hand.
4. **Let fail-fast do the rest.** A non-zero exit aborts the request with
   `CommandError`; the install command is never sent and the destination keeps
   its previous content.

### Before / after

```yaml
# Ansible -------------------------------------------------------------
# roles/nginx/tasks/main.yml
- name: Copy nginx configuration in place.
  template:
    src: nginx.conf.j2
    dest: /etc/nginx/nginx.conf
    validate: nginx -t -c %s      # runs on the STAGED file before it lands
  notify: reload nginx
```

```python
# reemote -------------------------------------------------------------
from reemote import files, op

NGINX_CONF = ...   # pre-rendered control-side (see the Jinja2 migration)

def configure_nginx(host):
    yield op(files.install, name="Write nginx config",
             content=NGINX_CONF, dest="/etc/nginx/nginx.conf",
             # Runs on the spooled /tmp file BETWEEN the scp and the install;
             # a non-zero exit aborts before /etc/nginx/nginx.conf is touched.
             validate="nginx -t -c {spool}", sudo=True)
```

### What to watch

- **Validate `{spool}`, not `{dest}`.** Until the install command runs, `dest`
  still holds the *previous* file; the bytes about to land live at `{spool}`.
  `nginx -t -c {spool}` checks the new config, matching Ansible's `%s`.
- **The validator is elevated with the request.** `nginx -t` must read every
  file the config references, so with `sudo=True` the `InstallValidateCommand`
  runs as root — the become-scoped behaviour Ansible's `validate` has.
- **`validate` must be a non-empty string.** An empty or whitespace-only
  template raises `ValueError` at the `op()` line rather than silently
  installing an unvalidated file.
- **It is a command template, not a shell operation.** The hook is scoped to
  validating the content being installed at a single well-defined injection
  point; reemote still has no generic in-deploy shell operation, and the
  action/deploy boundary is unchanged.
- **Atomicity is the point.** Spool, validate and install are three commands of
  one request sent in order, so there is no window where a bad config is live —
  the all-or-nothing guarantee the old put → check → install workaround (two
  deploys, a separate spool) could not make.

## Migrating a protected-file line edit (lineinfile)

Ansible edits a line inside an existing config file with `lineinfile` (one
line, keyed by a `regexp` or an exact `line`), `replace` (every match of a
regex) or `blockinfile` (a marked region). The target is almost always
**root-owned** — `/etc/httpd/conf/httpd.conf`, `/etc/ssh/sshd_config`,
`/etc/sysctl.conf` — and the edit must *preserve the rest of the file*: every
other directive, comment and blank line stays exactly as it was.

reemote's answer is [`files.transform`][reemote.modules.files.files.transform]:
you supply a **pure transform function** that maps the file's whole current
text to its whole desired text, and the operation reads the file with the
[`FileContents`][reemote.modules.files.files.FileContents] fact, applies your
transform, and — only when the result differs — writes it back through the
spool-and-install path it shares with
[`files.install`][reemote.modules.files.files.install]: the transformed text is
spooled over *unprivileged* scp to a `/tmp` path, then an elevated `sh -c`
overlays the protected file with it. A single `sudo=True` request therefore
converges a root-owned config in one deploy.

This is the piece [`files.edit`][reemote.modules.files.files.edit] cannot do.
`files.edit` applies the *same* transform contract but writes back over
`files.put`'s unprivileged scp, so `sudo`/`su` do not apply to it and its
target must be writable by the login user — it cannot converge
`/etc/httpd/conf/httpd.conf`. `files.transform` is `files.edit`'s transform
with `files.install`'s write. For the one high-traffic format that has a
dedicated operation — the hosts file — `server.etc_hosts` already spells this
out; `files.transform` is the generic form for every other protected file.

### The transform: format and structure

A transform is an ordinary module-level Python function with a fixed shape:

```python
def my_transform(current: str | None) -> str:
    ...
```

- **Input** — `current` is the file's *whole* text as one `str`, exactly as
  [`FileContents`][reemote.modules.files.files.FileContents] read it (a single
  blob, not a list of lines, so you re-split it however you like), or `None`
  when the file does not exist. Absence (`None`) and an empty file (`""`) are
  kept distinct.
- **Output** — the *whole* desired text as a `str`. Return the complete file,
  not a diff or a single line: the operation installs exactly what you return.

A transform must obey **three laws**, all enforced by how the operation runs:

1. **Pure.** It reads only its `current` argument and returns a string. No
   host access, no file or network IO, no `datetime.now()`, no randomness, no
   mutation of a global. It runs once per phase (prepare, then each apply
   step) and every run must derive the same output from the same input.
2. **Idempotent — a fixpoint.** `my_transform(my_transform(x)) ==
   my_transform(x)` for every `x`. The operation compares your output against
   the file's current text and writes only when they differ, so a second run
   over a file your transform already produced must be a no-op. In practice:
   *check before you add* — never append a line that is already present, never
   duplicate a block that already exists.
3. **Stable and hashable.** Pass a module-level function (or an object with a
   stable `__hash__`), never a `lambda` or a closure built *inside* the deploy
   generator. The transform travels through [`op(...)`][reemote.core.op] into
   an [`OperationRequest`][reemote.core.OperationRequest], which the runner
   compares by value between the prepare and apply phases; a fresh callable
   per phase diverges and raises
   [`DeterminismError`][reemote.drivers.DeterminismError] — exactly as a fresh
   IO stream would for `files.put`.

The near-universal body shape is **split, edit only the matching lines,
rejoin**, so every untouched line survives verbatim:

```python
lines = (current or "").splitlines()   # None-safe: an absent file starts empty
# ... edit / insert / remove only the lines you own ...
return "\n".join(lines) + "\n"         # restore the trailing newline
```

### The mapping

| Ansible | reemote |
| --- | --- |
| `lineinfile: {path, line}` (ensure one line) | a transform that appends `line` only when it is not already a line |
| `lineinfile: {path, regexp, line}` (set the line matching a regex) | a transform that rewrites every `regexp`-matching line to `line`, appending when none matched |
| `lineinfile: {path, regexp, state: absent}` | a transform that drops every `regexp`-matching line |
| `replace: {path, regexp, replace}` | a transform running `re.sub(regexp, replace, current)` over the whole text |
| `blockinfile: {path, block, marker}` | a transform that keeps the marked region between the `marker` lines and replaces its contents, built once as a `block_transform`-style factory |
| `create: yes` | free: an absent file reaches the transform as `None`, so `transform(None)` produces the content to create it from |
| `backup: yes` | dropped — the timestamped `cp` is non-deterministic across phases; snapshot with your own tooling if you need one |
| the module's own privilege escalation | `sudo=True` on the [`op(...)`][reemote.core.op]: the spool transfer stays unprivileged, only the install elevates |

### The process

1. **Write the transform as a module-level function.** Take
   `current: str | None`, return the whole desired `str`. Make it a fixpoint:
   check for the line/block before adding, and match on an anchored, escaped
   pattern so the "add" and "remove" directions agree on what the line *is*.
2. **Parametrize with a factory, called once.** When the edit needs arguments
   (the port, the marker text, the regex), build the transform with a factory
   *outside* the deploy generator and pass the resulting function in. The
   closure must be one stable object across both phases, so construct it at
   module level or once in `main()` — never per-yield inside the generator.
3. **Yield the `files.transform` request.** Pass `path` (the root-owned
   target) and `transform` (your function). Flag `sudo=True`: an `/etc` file
   needs root for the install half.
4. **Optionally set `mode`/`user`/`group`.** They are forwarded to the
   install, so the same request that lands the edit can also fix permissions
   or ownership. Idempotence stays **content-only**: a mode- or owner-only
   drift does not re-install (use
   [`files.file`][reemote.modules.files.files.file] to converge metadata).

### Before / after

```yaml
# Ansible -------------------------------------------------------------
# roles/httpd/tasks/main.yml
- name: Set the Listen port
  lineinfile:
    path: /etc/httpd/conf/httpd.conf
    regexp: '^Listen\s'
    line: 'Listen 8080'
  notify: restart httpd
```

```python
# reemote -------------------------------------------------------------
import re

from reemote import files, op

LISTEN_PORT = 8080

def set_listen_port(current: str | None) -> str:
    """Pure, idempotent: rewrite the Listen directive to LISTEN_PORT.

    Every non-Listen line -- directive, comment, blank -- is preserved
    verbatim. When the file already listens on the port, the output equals
    the input, so the second run is a fixpoint and files.transform reports
    no change.
    """
    wanted = f"Listen {LISTEN_PORT}"
    lines = (current or "").splitlines()
    replaced = False
    for index, line in enumerate(lines):
        if re.match(r"^\s*Listen\b", line):
            lines[index] = wanted
            replaced = True
    if not replaced:                       # no Listen line yet -> append one
        lines.append(wanted)
    return "\n".join(lines) + "\n"

def configure_httpd(host):
    yield op(files.transform, name="Set the Listen port",
             path="/etc/httpd/conf/httpd.conf",
             transform=set_listen_port, sudo=True)
```

The `notify: restart httpd` half is a separate concern — see the
[handler migration](#migrating-a-handler) for the two-deploy shape that
restarts only when this request actually changed the file.

The runnable version of this — an `ensure_listen_directive` transform applied
twice to prove the second is a no-op — lives with the `files` waves in the
companion examples repository.

### What to watch

- **Return the whole file, not a fragment.** The operation installs exactly
  the string you return, so a transform that returns only the edited line
  would truncate the file. Split, edit, rejoin.
- **Idempotence is content-equality, not intent.** A transform that always
  appends (without checking) is not a fixpoint: every run grows the file. Gate
  the add on the same anchored pattern the remove would use, so appending a
  line that already appears is a no-op.
- **Restore the trailing newline.** `splitlines()` drops it; `"\n".join(lines)
  + "\n"` puts it back. A transform that silently strips the final newline
  rewrites the file on the first run and then converges — but the churn is
  avoidable.
- **The transform must be a stable object.** A `lambda`, or a factory called
  inside the deploy generator, produces a fresh callable per phase and trips
  [`DeterminismError`][reemote.drivers.DeterminismError]. Build it once at
  module level (or once in `main()`) and pass that one function.
- **A file the login user cannot read is re-read elevated.**
  `FileContents` cats *unprivileged* first; when the login user cannot read
  the target (a `0640` service-account config), it re-reads it elevated — with
  the host's own escalation tool — so a restrictive mode keeps content
  idempotence instead of re-installing every deploy. The re-read's tool, run-as
  user and any password come from the inventory `privilege` data.
- **`sudo=True` elevates the install, not the transfer.** The scp spool copy
  always rides as the login user into world-writable `/tmp`; only the
  `sh -c` install that overlays the protected file elevates. The predictable
  `/tmp` spool name avoids collisions, not a hostile local user — the same
  trade-off every spool-and-install operation makes.

## Migrating an INI option edit (ini_file)

Ansible sets one option in one section of an INI file with `ini_file` — the
canonical case is a repository role's enable/disable toggle, where the
RPM-shipped `/etc/yum.repos.d/epel.repo` carries three sections (`[epel]`,
`[epel-debuginfo]`, `[epel-source]`), each with its own `enabled=` line, and
only the `[epel]` one may flip. Every other section, option, comment and
blank line must survive.

reemote's answer is
[`files.ini_option`][reemote.modules.files.files.ini_option]: pass `path`,
`section`, `option` and `value`, and the operation reads the file with the
[`FileContents`][reemote.modules.files.files.FileContents] fact, applies a
pure section-scoped edit, and — only when the result differs — writes it
back through the spool-and-install path it shares with
[`files.install`][reemote.modules.files.files.install]. It is
[`files.transform`][reemote.modules.files.files.transform] with the
section-scoped edit built in: no transform to write, no factory to keep a
fixpoint — the section, option and value are plain hashable strings, so the
request is deterministic across phases by construction and a second
identical request is a guaranteed no-op.

Neither neighbour fits this shape. `dnf.repo` constructs a whole
*single-section* `.repo` file from its arguments, so it would clobber the
other sections; `files.edit` is line-scoped, so a bare `^enabled=` replace
would also hit `[epel-debuginfo]`/`[epel-source]` (both ship `enabled=0`).

### The mapping

| Ansible | reemote |
| --- | --- |
| `ini_file: {path, section, option, value}` | `files.ini_option(path=…, section=…, option=…, value=…)` |
| `no_extra_spaces: true` (`option=value`) | `no_extra_spaces=True` (the default renders `option = value`, Ansible's own default) |
| `create: no` (fail on an absent file) | `create=False` (raises `ValueError`; the default creates the file holding just the section and option) |
| a missing section or option | free: the option is inserted after the section's last non-blank line; a missing section is appended blank-line-separated at EOF |
| `mode:` / `owner:` / `group:` | `mode=`/`user=`/`group=` forwarded to the install — applied on the write, content-only idempotence (a metadata-only drift is [`files.file`][reemote.modules.files.files.file]'s job) |
| `state: absent` (remove an option/section) | deliberately unshipped — a `files.transform` drop-line transform owns removal |
| `backup: yes` | dropped — the timestamped `cp` is non-deterministic across phases |
| the module's own privilege escalation | `sudo=True` on the [`op(...)`][reemote.core.op]: the spool transfer stays unprivileged, only the install elevates |

### Before / after

```yaml
# Ansible -------------------------------------------------------------
# roles/repo-epel/tasks/main.yml
- name: Ensure EPEL repo is enabled / disabled.
  ini_file:
    path: /etc/yum.repos.d/epel.repo
    section: epel
    option: enabled
    value: "{{ epel_repo_disable | ternary(0, 1) }}"
    no_extra_spaces: true
    mode: "0644"
```

```python
# reemote -------------------------------------------------------------
from reemote import files, op

EPEL_REPO_DISABLE = False   # the role's epel_repo_disable variable

def configure_epel(host):
    yield op(files.ini_option, name="Ensure EPEL repo is enabled / disabled",
             path="/etc/yum.repos.d/epel.repo",
             section="epel", option="enabled",
             value="0" if EPEL_REPO_DISABLE else "1",
             no_extra_spaces=True, mode="0644", sudo=True)
```

The `ternary` filter collapses to an ordinary Python conditional evaluated
control-side, before the request is built — the value reaching the operation
is a plain literal string, identical in both phases.

The same option set twice to prove the second is a no-op is exercised by the
live fixtures under `tests/fixtures/live/files/ini_option/`.

### What to watch

- **The edit is line surgery, not a configparser round-trip.** A stdlib
  `configparser` write drops comments, normalizes spacing and reorders
  options; the operation instead rewrites only the one active option line
  (`=` and `:` separators both recognized) and preserves everything else,
  including the file's trailing-newline state.
- **Matching is case-sensitive and first-occurrence-wins.** A section
  duplicating an option edits its first active line; a commented
  `# enabled=…` is not an option line.
- **Idempotence is content-equality.** A line already rendered exactly as
  requested (separator style included) is returned verbatim, so switching
  `no_extra_spaces` between runs rewrites the line once, then converges.
- **`sudo=True` elevates the install, not the transfer** — the same
  two-privilege-level signature every spool-and-install operation carries,
  and a file the login user cannot read is re-read elevated, so a
  restrictive mode does not re-install every deploy.

## Migrating a URL download (get_url)

Ansible pulls a file from a URL onto the target with `get_url` (a `url`, a
`dest`, a `mode`, an optional `checksum`), and the package-repository roles lean
on it twice: once for the `.repo`/`.sources` stanza and once for the
ASCII-armored GPG key. The Docker CE role is the canonical case — both artifacts
come from `download.docker.com`, and the role pairs the key download with an
`rpm_key` import.

reemote's answer is
[`files.download_url`][reemote.modules.files.files.download_url]: it takes the same
`url`/`dest`/`mode`/`checksum` and lands the body at a remote path in one
request — `sudo=True` for a root-owned target, no escalation for a
login-user-writable one. Ownership and permissions are the request's:
`user`/`group`/`mode` set the file's owner, group and mode and forward to the
install. This retires the workaround the key-import operations force
— [`dnf.key`][reemote.modules.dnf.dnf.key], `apt.key` and `gpg.key` each
*reject* a URL `src` and push the fetch onto the caller as a hand-rolled
`urllib.request` + `io.BytesIO` — and it is the general URL fetch the package
modules point a text `.repo`/key-file download at (`dnf.repo`/`dnf.rpm`/`apt.deb`
reject a URL `src` because they build or install a host-side binary file, not
because reemote cannot download).

The fetch is **control-side**: the *control* machine opens the connection
(`urllib` in a worker thread), not the target host. So the download works when
only the control side has internet egress and the host never needs `curl`/`wget`
— the opposite of Ansible's `get_url`, which fetches *on the target*. The request
carries a `reemote (+https://reemote.org)` `User-Agent` instead of `urllib`'s
default `Python-urllib/3.x`, which vendor CDNs serving release keys and tarballs
answer with `403 Forbidden` — the `get_url` roles themselves set an agent string
for the same reason. The body
delegates the write to
[`files.install`][reemote.modules.files.files.install] — decoded text when the
body is UTF-8, the raw bytes otherwise — so a download inherits
install's content-only idempotence (a converged file yields zero commands), its
dest-derived `/tmp` spool, its owner/mode handling and its two-privilege-level
signature: an *unprivileged* scp transfer plus an *elevated* `sh -c` install.

When the fleet *does* have internet egress -- or when a large artifact should
not be pulled down twice (once per phase, as a control-side body is) -- the same
`get_url` work is served host-side by
[`files.download`][reemote.modules.files.files.download]: the *target* runs
`curl` or `wget`, spools the body to a `temp_dir`/`/tmp` file, verifies every
pinned `*sum` **on the spool** and only then moves it onto `dest`. Every step is
shell text, so one `sudo=True` request covers the download, the digest checks,
the move and the owner/mode steps -- the opposite trade-off from
`download_url`'s unprivileged scp spool. Its idempotence is pyinfra's ladder read
from facts (`File`, `Date`, the hash facts) rather than a re-run of the tool:
an absent `dest` downloads, `force` always does, `cache_time` compares the
host's clock against the file's mtime, and each pin compares the digest the
destination already holds. Neither operation subsumes the other: pick
`download_url` for a fleet without egress, `download` when the hosts have it.

### The mapping

| Ansible | reemote |
| --- | --- |
| `get_url: {url, dest}` | `files.download_url(url=..., dest=...)` |
| `get_url: {mode, owner, group}` | `files.download_url(mode=..., user=..., group=...)` — forwarded to the install |
| `get_url: {checksum: "sha256:<hex>"}` | `files.download_url(checksum="sha256:<hex>")` — the same spelling, verified before the write |
| `get_url: {validate: ...}` | `files.download_url(validate=...)` — the atomic validate-then-install hook |
| `get_url` of a **binary** (a launcher `.phar`, an executable) | `files.download_url` installs it directly — a non-UTF-8 body rides `files.install(content=<bytes>)`, sha1-idempotent, in the same one-request `sudo=True` shape (the drush launcher: `dest="/usr/local/bin/drush"`, `mode="0755"`) |
| `get_url` where the **target** may fetch (the fleet has egress) | [`files.download(src=..., dest=...)`][reemote.modules.files.files.download] — the host runs `curl`/`wget`, carrying pyinfra's option names whole (`src`, `dest`, `user`, `group`, `mode`, `cache_time`, `force`, `sha1sum`/`sha256sum`/`sha384sum`/`md5sum`, `headers`, `insecure`, `proxy`, `limit_rate`, `temp_dir`, `extra_curl_args`, `extra_wget_args`) |
| `get_url` of a `.rpm`/`.deb` **to install as a package** | the package module ([`dnf.rpm`][reemote.modules.dnf.dnf.rpm], `apt.deb`) — download-then-install is their job; a tarball **to extract** is [`files.unarchive(src=<url>, dest=...)`][reemote.modules.files.files.unarchive] — it fetches the binary control-side itself |
| `rpm_key: {key: <url or path>}` (import into the keyring) | a separate [`dnf.key`][reemote.modules.dnf.dnf.key] request — it takes the key *content* as a control-side IO stream (`src=io.BytesIO(...)`), **not** the downloaded path (`dnf.key` rejects a filename/URL `src`). `files.download_url` places the key *file* a `.repo`'s `gpgkey=file://` references; `dnf.key` does the `rpm --import` |
| the module's own privilege escalation | `sudo=True` on the [`op(...)`][reemote.core.op]: the spool transfer stays unprivileged, only the install elevates |

### The process

1. **Yield the `files.download_url` request.** Pass `url` (an `http(s)` URL) and
   `dest` (the target path). Flag `sudo=True` for a root-owned target such as
   `/etc` (no escalation for a path the login user can write): ownership and
   permissions are set by the request's `sudo`/`doas`/`su` plus `user`/`group`/
   `mode`.
2. **Pin the `checksum` in production.** The Ansible
   `"<algorithm>:<hexdigest>"` spelling verifies the fetched bytes before
   anything is written, and — because the body runs once per phase (prepare,
   then apply, so the URL is fetched twice per host) — pinning the digest is what
   makes both phases install byte-identical content. Without it a URL whose body
   changes mid-run would plan one content and install another.
3. **Optionally set `mode`/`user`/`group`/`validate`.** They forward straight to
   the install. Idempotence stays **content-only**: a mode- or owner-only drift
   does not re-download (use
   [`files.file`][reemote.modules.files.files.file] to converge metadata).
4. **Import a downloaded key as a separate step.** `files.download_url` lands the key
   *file*; loading it into the rpm keyring is
   [`dnf.key`][reemote.modules.dnf.dnf.key], which takes the key *content* as a
   control-side IO stream — fetch the same bytes into an `io.BytesIO` for it,
   and pass `keyid=` (the key's short id) to make the import idempotent
   against the `RpmGpgKeys` fact; without `keyid` the import direction is
   stateless — rpm dedupes, so it re-imports every run. Or skip the explicit
   import and let the downloaded `.repo`'s `gpgkey=`
   point dnf at the key.

### Before / after

```yaml
# Ansible -------------------------------------------------------------
# roles/docker/tasks/main.yml
- name: Add the Docker CE repo
  get_url:
    url: https://download.docker.com/linux/centos/docker-ce.repo
    dest: /etc/yum.repos.d/docker-ce.repo
    mode: '0644'
- name: Add the Docker CE GPG key
  get_url:
    url: https://download.docker.com/linux/centos/gpg
    dest: /etc/pki/rpm-gpg/RPM-GPG-KEY-DOCKER
    mode: '0644'
```

```python
# reemote -------------------------------------------------------------
from reemote import files, op

def configure_docker_repo(host):
    yield op(files.download_url, name="Add the Docker CE repo",
             url="https://download.docker.com/linux/centos/docker-ce.repo",
             dest="/etc/yum.repos.d/docker-ce.repo", sudo=True)
    yield op(files.download_url, name="Add the Docker CE GPG key",
             url="https://download.docker.com/linux/centos/gpg",
             dest="/etc/pki/rpm-gpg/RPM-GPG-KEY-DOCKER", sudo=True)
```

Both `get_url` tasks become one `files.download_url` each, and the downloaded
`.repo`'s `gpgkey=` line then points dnf at the key. If the role *also* ran
`rpm_key` to import the key into the keyring, add a
[`dnf.key`][reemote.modules.dnf.dnf.key] request whose `src` is the key bytes in
an `io.BytesIO` (fetched control-side) — `dnf.key` imports content, it does not
read the path `files.download_url` wrote.

Control-side fetches — including an unpinned download run twice to prove the
second is a no-op — are exercised by the live fixtures under
`tests/fixtures/live/files/download_url/`. The host-side `files.download`
shape — the two Docker CE downloads, pinned or gated by `cache_time` — is the
`files_download.py` wave in the companion examples repository.
The companion shape — a role that needs the response *body back in the
program* rather than installed at a path (Ansible's `uri` with
`return_content: true`) — is
[Migrating a content-returning GET](#migrating-a-content-returning-get-uri) below.

### What to watch

- **The fetch is control-side, not on the target.** Unlike Ansible's `get_url`,
  the *control* machine opens the connection. That is what lets a host with no
  internet egress still receive the file, but it means the control side must be
  able to reach the URL, and the body is fetched once per phase (twice per host
  per run). Pass `checksum` to pin it. If the inverse is true -- the fleet has
  egress and the control side does not -- use
  [`files.download`][reemote.modules.files.files.download] instead, which fetches
  on the target.
- **Text or binary.** `files.download_url` decodes the body as UTF-8 when it can
  and delegates the text to `files.install`; a non-UTF-8 body (a launcher
  `.phar`, an executable) installs the raw bytes through the same
  spool-and-install chain, idempotent on the destination's
  [`RemoteFileSha1`][reemote.modules.files.files.RemoteFileSha1]. A `.rpm`/`.deb`
  destined for **package installation** still belongs to the package module
  ([`dnf.rpm`][reemote.modules.dnf.dnf.rpm]); a tarball destined for
  **extraction** is [`files.unarchive`][reemote.modules.files.files.unarchive]
  — it fetches the binary control-side, spools it unprivileged and extracts on
  the host, all in-operation.
- **`url` must be `http(s)`.** A `file:`/`ftp:` scheme raises `ValueError` before
  any fetch.
- **A text file the login user cannot read is re-read elevated.** Text
  idempotence is `files.install`'s content-equality against the
  [`FileContents`][reemote.modules.files.files.FileContents] read, which cats
  unprivileged first and re-reads elevated — with the host's own escalation
  tool — when the login user cannot read the target (a `0640` secret), so a
  restrictive mode keeps content idempotence instead of re-downloading every
  deploy. A **binary** install instead compares
  [`RemoteFileSha1`][reemote.modules.files.files.RemoteFileSha1], whose
  `sha1sum` read-back stays **unprivileged**: give the destination a
  login-readable mode (a `0755` launcher) or it re-installs every deploy.
- **`sudo=True` elevates the install, not the transfer.** The scp spool copy
  always rides as the login user into world-writable `/tmp`; only the `sh -c`
  install that overlays the protected file elevates — the same trade-off every
  spool-and-install operation makes.

## Migrating a content-returning GET (uri)

Ansible's `uri` module with `return_content: true` performs an HTTP request and
hands the response body back to the play as a registered variable. The
geerlingguy.composer role is the canonical case: a `uri` task fetches the
Composer installer's SHA-384 signature from `composer.github.io`, and the
registered `.content` then pins the installer download
(`checksum: "sha384:{{ composer_installer_signature.content }}"`). The
`get_url` half maps to [`files.download_url`][reemote.modules.files.files.download_url]
above; the `uri` half — an HTTP fetch whose *body returns to the program* —
maps to [`files.fetch_url`][reemote.modules.files.files.fetch_url].

`files.fetch_url(url, *, checksum=None) -> str` is a **control-side helper, not
an operation**: a plain coroutine you await from `main()` (or any control-side
code), never through [`op(...)`][reemote.core.op]. It fetches the `http(s)` URL
on the *control* machine (`urllib` in a worker thread — both it and
`files.download_url` ride the same verified-fetch seam, `_fetch_url_verified`),
verifies the
optional Ansible-style `"<algorithm>:<hexdigest>"` checksum against the raw
bytes, and returns the body decoded as UTF-8. It stays **text only** — a
binary response raises `ValueError`; installing one at a path is
`files.download_url`'s or `files.install(content=<bytes>)`'s job. The determinism recipe is
**fetch once, then freeze**: await it once in `main()` and close the returned
text into the per-host plan the deploy consumes, so both deploy phases build
identical requests from the same frozen string.

### The mapping

| Ansible | reemote |
| --- | --- |
| `uri: {url, return_content: true}` (a GET) | `await files.fetch_url(url)` in `main()` — the body comes back as a `str` |
| `register: sig` + `{{ sig.content }}` | an ordinary Python variable — freeze it into the deploy factory |
| the signature-pinned `get_url` follow-up | [`files.download_url(checksum=f"sha384:{signature}")`][reemote.modules.files.files.download_url] — the same `"<algorithm>:<hexdigest>"` spelling |
| `uri` running **on each target host** | the *controller* fetches once for all targets (the same HTTPS trust model); on-target HTTP stays a [`Shell`][reemote.actions.Shell] action outside the deploy |
| full `uri` parity (POST/PUT, headers, body, status-code handling) | out of scope for this helper — an op-level HTTP surface is tracked separately if POST/webhook use cases materialize |

### The process

1. **Fetch once in `main()`.** `signature = (await files.fetch_url(SIG_URL)).strip()`
   — one control-side GET per program run, before any deploy. Pass
   `checksum="<algorithm>:<hexdigest>"` when the artifact has a published
   digest; a mismatch raises `ValueError` before the caller sees the content.
2. **Freeze the text into the plan.** Build the deploy with a factory closing
   over the fetched `str` (the same frozen-plan shape the
   [host_vars](#migrating-host_vars) and handler recipes use). Never fetch
   inside the deploy generator: the body runs once per phase per host, and a
   URL whose body changes mid-run would plan one value and apply another.
3. **Consume the frozen text.** The composer shape feeds it to
   `files.download_url(checksum=f"sha384:{signature}")`; other roles feed a fetched
   config to `files.install(content=...)` or branch on it between deploys.
4. **Gate the fetch as the role gated the task.** The composer role runs the
   `uri` task `when: not composer_bin.stat.exists` — gather the
   already-installed state first (a fact deploy or a `Shell` probe) and skip
   the fetch when no target needs it.

### Before / after

```yaml
# Ansible -------------------------------------------------------------
# roles/composer/tasks/main.yml
- name: Get Composer installer signature.
  uri:
    url: https://composer.github.io/installer.sig
    return_content: true
  register: composer_installer_signature
  when: not composer_bin.stat.exists

- name: Download Composer installer.
  get_url:
    url: https://getcomposer.org/installer
    dest: /tmp/composer-installer.php
    mode: '0755'
    checksum: "sha384:{{ composer_installer_signature.content }}"
  when: not composer_bin.stat.exists
```

```python
# reemote -------------------------------------------------------------
import asyncio
from reemote import files, op, run

SIG_URL = "https://composer.github.io/installer.sig"
INSTALLER_URL = "https://getcomposer.org/installer"

def build_installer(signature):
    def deploy(host):
        yield op(files.download_url, name="Download Composer installer",
                 url=INSTALLER_URL, dest="/tmp/composer-installer.php",
                 mode="0755", checksum=f"sha384:{signature}")
    return deploy

async def main():
    # The uri return_content half: one control-side GET, frozen into the plan.
    signature = (await files.fetch_url(SIG_URL)).strip()
    await run(inventory, build_installer(signature))

asyncio.run(main())
```

The registered variable becomes an ordinary `str`: the `uri` task is the
`await files.fetch_url(...)` line, and the `get_url` task is the
checksum-pinned `files.download_url` request the factory yields. The runnable
version — signature fetch, pinned download, second-run no-op — is the
`files_fetch_url.py` wave in the companion examples repository.

### What to watch

- **The fetch is control-side and once per run.** Ansible's `uri` runs on each
  target, per run; the helper fetches on the controller, once for all targets.
  The trust model is the same (HTTPS to the vendor), but the *controller* needs
  egress to the URL. That is the deliberate trade-off — no host `curl`/`wget`,
  and one fetch instead of one per host per phase.
- **Not an operation.** `fetch_url` takes no `OpContext` and never enters an
  `OperationRequest`, so the request hashability rule does not apply to the
  helper call itself — but the text you freeze into `op(...)` arguments must
  stay hashable, and a `str` is. On-target HTTP (a POST, a webhook, a GET that
  must run on the host) stays a [`Shell`][reemote.actions.Shell] action driven
  by [`gather_action`](guide.md#actions), outside any deploy.
- **Text only, `http(s)` only.** A binary body raises `ValueError` —
  installing one at a path is
  [`files.download_url`][reemote.modules.files.files.download_url]'s or
  [`files.install(content=<bytes>)`][reemote.modules.files.files.install]'s
  job; a `file:`/`ftp:` scheme raises before any fetch.
- **The checksum pin is the determinism guarantee.** Without it, a URL whose
  body changes between the fetch and a later re-fetch would feed different
  values to different phases. The composer shape pins the *download* with the
  fetched signature; the signature fetch itself is the root of trust and runs
  once, so both phases consume the same frozen digest.

## Migrating a build-from-source role

Some roles install software the package managers do not carry: they clone an
upstream tree (`git:`), then compile and install it with a `command:`/`shell:`
sequence — `./buildconf --force`, `./configure --prefix=/usr/local`, `make`,
`make install` — before wiring the result into place with a symlink
(`file: state=link`) and a config or unit file (`copy:`/`template:`). The
source may also arrive as a tarball (`unarchive:` with a URL `src`) rather
than a clone, and the install may be a remote copy under a new name
(`copy: {remote_src: true}`) rather than `make install`. The build
is usually an **opt-in path, default off**, guarded by a `when:` flag and a
`creates:`/`stat:` check so the expensive compile runs only when the tree is
fresh or the binary is missing.

Under a barrier-free `run()` deploy this role does not migrate as one deploy,
and the reason is structural, not a missing feature. `run()` has **no generic
command operation inside a deploy** — a deliberate determinism boundary. The
runner executes the deploy generator twice (prepare against pre-deployment
state, apply against live state), so a `make` step in the body would run
*twice*, the prepare phase would mutate the host mid-plan (poisoning every
later fact read), and an immediate command has no request value for the guard
to pair — it trips
[`DeterminismError`][reemote.drivers.DeterminismError] (see
[Guide — Determinism](guide.md#determinism)). The compile half therefore belongs
to [`Shell`][reemote.actions.Shell] / [`Script`][reemote.actions.Script] driven
by [`gather_action`](guide.md#actions), **outside** the deploy — before,
between or after it, never inside a `run()` generator. `gather_action` raises
[`ActionInDeployError`](guide.md#actions) the moment it is called while a
deploy is running, so the boundary is enforced, not conventional (see
[Guide — Actions](guide.md#actions)); the same error still fires on the wave
path, since the loop keeps the deploy guard around every pull. Under
`run_waves` the sanctioned in-body form is `yield act(Shell, ...)`, a barrier
that parks the generator until the build has finished and resumes the body
with the [`Result`][reemote.actions.Result] as data — so the whole
build-then-install sequence fits in one role body, and the
[`php_xdebug`](https://github.com/kimjarvis/reemote-examples/blob/main/docs/roles/php_xdebug.md) library role ships exactly that shape
(`fact(FileExists)` gate, `act(Shell)` build, then `files.copy` install, in
one stream). A runnable twin is
[An `act` probe whose result is data](examples/core/waves.md#an-act-probe-whose-result-is-data)
(`examples/core/waves/barrier_act.py`). The gather → action →
deploy recipe below is the barrier-free path.

The migration is a **split**, not a swap: the declarative "converge the tree"
half (clone, symlink, config write) becomes one idempotent deploy, the
imperative "compile it" half becomes an action fan-out, and `main()` sequences
them — deploy the source, run the build as an action, then deploy the links and
config that depend on the built binary.

### The mapping

| Ansible | reemote |
| --- | --- |
| `git: {repo, dest, version}` clone the source | [`git.repo(src=..., dest=..., branch=...)`][reemote.modules.git.git.repo] — inside a deploy |
| `unarchive: {src: <url>, dest, creates, mode}` fetch + extract a tarball source | [`files.unarchive(src=..., dest=..., creates=..., mode=...)`][reemote.modules.files.files.unarchive] — inside a deploy; the URL is fetched control-side as binary and the `creates` gate is **in-operation** (a converged tree fetches nothing); `mode` is the issue #58 `chmod -R` of `dest` |
| `command: ./buildconf --force` / `./configure …` / `make` / `make install` | barrier-free: [`gather_action(hosts, Shell, command="…")`](guide.md#actions) — **outside** any `run()` deploy, one action per step (or a staged build script run by [`Script`][reemote.actions.Script]); under `run_waves`: `result = yield act(Shell, command=..., name=..., sudo=True)` inside the body, one barrier per step |
| `environment:` on a task | `env=` on the [`op(...)`][reemote.core.op] for the declarative half (the driver prefixes the rendered command `env K=V …` *innermost*, inside `sudo`/`su`/`doas`, and the values show up in the run log), `env=` on the `Shell`/`Script` action for the build steps — one shared spelling for both halves (issue #66, the deploy counterpart of #4's actions) |
| `file: {src, dest, state: link}` symlink the binary | [`files.link(path=..., target=...)`][reemote.modules.files.files.link] — inside a deploy |
| `copy:`/`template:` a config or unit file | [`files.install(content=..., dest=...)`][reemote.modules.files.files.install] — inside a deploy (pre-render a template control-side, see the [Jinja2 migration](#migrating-jinja2-templates)) |
| `copy: {src: <built binary>, dest, remote_src: true, mode}` install the artifact | [`files.copy(src=..., dest=..., mode=..., overwrite=True)`][reemote.modules.files.files.copy] — inside the **post-build** deploy; `dest` auto-detects (existing directory → copy inside, else rename), sha1-gated so a converged install no-ops |
| `when: build_from_source` (opt-in, default off) | a Python `if`/`when=` guard on static inventory data (`host.extra`, `host.family`, `host.tags`) — the *guard* reads only static data on both paths, since a `when` predicate is a plain `host -> bool`; under `run_waves` the build step is additionally gated on a `fact(FileExists)` [barrier](stages.md) in the body (see the `creates:` row below) |
| `creates: /usr/local/bin/foo` (skip if already built) | barrier-free: gather the built state *between* `run()` deploys — a fact, or a `Shell` probe whose [`Result`][reemote.actions.Result] you freeze — and gate the build action on it; under `run_waves`: `built = yield fact(FileExists, path=...)` in the body gates the following `act(Shell)` step in the same stream |
| `register: build` + `failed_when` | read `result["exit_status"]`/`result["stdout"]` from the frozen `Result` dict; an action interprets nothing, so *you* decide what a non-zero build exit means |

### The process

1. **Deploy the source tree.** One deploy yields the
   [`git.repo`][reemote.modules.git.git.repo] clone — or the
   [`files.unarchive`][reemote.modules.files.files.unarchive] extraction of a
   tarball source, whose `creates` gate is in-operation, so the extraction
   needs no between-deploys probe of its own — plus any config/unit write
   that does not depend on the built binary, and any
   [`files.directory`][reemote.modules.files.files.directory] the install
   step's `dest` parent needs. Keep it branch-free so both of its
   phases agree; the opt-in flag is static inventory data (`host.extra`), so a
   `when=` guard may read it.
2. **Read the built state between deploys.** To make the compile run only when
   needed — the `creates:`/`stat:` idempotence the role relied on — gather it
   *after* the source deploy's apply join: either a fact (does
   `/usr/local/bin/foo` exist?) or a `Shell` probe whose
   [`Result`][reemote.actions.Result] you freeze into a per-host snapshot.
3. **Run the build as an action, outside any deploy.**
   [`gather_action(hosts, Shell, command="./configure … && make && make install", sudo=True)`](guide.md#actions)
   runs the compile concurrently on the selected hosts and is a barrier: every
   host's build has finished before the next deploy starts. Filter the host list
   yourself (or pass `tags=`) so only the opt-in hosts build. For a
   long sequence, stage a build script with `files.put`/`files.install` in deploy
   1 and run it with [`Script`][reemote.actions.Script] instead of a chained
   `Shell` command.
4. **Deploy what depends on the build.** A second deploy yields the
   [`files.link`][reemote.modules.files.files.link] symlinks and any config that
   references the installed binary. When the role installs the built artifact
   under a new name instead of `make install` (Ansible
   `copy: {src: <built binary>, dest, remote_src: true, mode, owner}`), yield
   [`files.copy(src=..., dest=..., mode=..., user=..., group=..., overwrite=True, sudo=True)`][reemote.modules.files.files.copy]
   here — the remote-to-remote copy is sha1-gated, so an already-installed
   artifact is a no-op. Build it from a factory closing over the
   frozen snapshot when the link/config depends on what step 2 or 3 observed.
5. **Sequence it all in `main()`.** Deploy → gather → action → deploy, each an
   awaited barrier. Close the gather's hosts yourself (`gather_fact` does not);
   `gather_action` and [`run`][reemote.drivers.run] close their own.

### Before / after

```yaml
# Ansible -------------------------------------------------------------
# roles/foo/tasks/install-from-source.yml   (opt-in, default off)
- name: Clone the source tree
  git: { repo: "https://example.com/foo.git", dest: /usr/local/src/foo, version: main }
- name: Build foo
  shell: ./buildconf --force && ./configure --prefix=/usr/local && make && make install
  args: { chdir: /usr/local/src/foo }
  when: build_from_source | default(false)
- name: Symlink the binary into PATH
  file: { src: /usr/local/src/foo/bin/foo, dest: /usr/local/bin/foo, state: link }
```

```python
# reemote -------------------------------------------------------------
import asyncio

from reemote import Host, Shell, files, gather_action, git, op, run, validate_inventory

SRC = "/usr/local/src/foo"
BUILD_DIR = SRC


def clone_source(host):
    """Deploy 1: the declarative half. Branch-free; the opt-in flag is static."""
    if not host.extra.get("build_from_source", False):
        return
    yield op(git.repo, name="Clone the source tree",
             src="https://example.com/foo.git", dest=SRC, branch="main",
             sudo=True)


def link_binary(host):
    """Deploy 2: what depends on the built binary."""
    if not host.extra.get("build_from_source", False):
        return
    yield op(files.link, name="Symlink the binary into PATH",
             path="/usr/local/bin/foo", target=f"{SRC}/bin/foo", sudo=True)


async def main() -> None:
    inventory = ...                        # loaded + validate_inventory(...)
    # 1. Deploy the source tree (its own connections, opened and closed by run).
    await run(inventory, clone_source)

    # 2+3. Build as an action, OUTSIDE any deploy. Filter to the opt-in hosts,
    #      then run the compile concurrently; the await is the barrier.
    hosts = [
        Host.from_inventory(entry) for entry in inventory
        if entry.get("build_from_source", False)
    ]
    results = await gather_action(
        hosts, Shell, sudo=True,
        command=(f"cd {BUILD_DIR} && ./buildconf --force "
                 "&& ./configure --prefix=/usr/local && make && make install"),
    )
    for name, result in results.items():   # an action interprets nothing -- you do
        if result["exit_status"] != 0:
            raise RuntimeError(f"build failed on {name}: {result['stderr']}")

    # 4. Deploy what depends on the build, over fresh connections.
    await run(inventory, link_binary)


asyncio.run(main())
```

The deploy → action → deploy shape this builds on — an install deploy, a
bespoke `Shell` probe between the two, then a factory-built second deploy that
closes over the frozen `Result` dict — is the runnable
[`deploy_action_deploy` example](examples/core/actions.md#deploy-action-deploy);
swap its `nginx -v` probe for your compile step and its configure deploy for the
links. A whole role migrated on this shape — build-from-source as the
**default** path, a tarball source via `files.unarchive`, and a versioned
`files.copy` install of the built extension — is the
[`php_xdebug`](https://github.com/kimjarvis/reemote-examples/blob/main/docs/roles/php_xdebug.md) library role. It keeps the same ordering
inside one deploy — an `act(Shell)` barrier for the build, closed before the copy
wave — which is what the barrier model exists to make unnecessary to sequence by
hand.

### What to watch

- **Under `run()`, the compile never goes inside a generator.** `op(Shell, ...)`
  is refused ([`materialize`][reemote.drivers.materialize] wants an
  async-generator operation) and a direct `gather_action(...)` inside a body
  raises [`ActionInDeployError`](guide.md#actions) on both paths — the wave
  loop keeps the deploy guard active around every pull. There is no `run()`
  spelling that puts a `make` step in a deploy; the boundary is the point. On
  the wave path the boundary moves: `yield act(Shell, ...)` is the sanctioned
  in-body form, executed by the driver *between* pulls, with the `Result` the
  body receives as ordinary data.
- **A build is not idempotent, and that is fine — outside a `run()` deploy.**
  The determinism guard only governs `run()` deploys; `run_waves` has none, but
  an ungated build still churns. To avoid a needless recompile, do the
  `creates:` check yourself: on the barrier-free path gather the built state
  (step 2) and skip the `gather_action` for hosts whose binary already exists;
  under `run_waves` gate the in-body `act(Shell)` step on a preceding
  `fact(FileExists)` barrier, exactly as the
  [`php_xdebug`](https://github.com/kimjarvis/reemote-examples/blob/main/docs/roles/php_xdebug.md) role does.
- **An action interprets nothing.** A non-zero `make` exit — even 127 — comes
  back as data in the [`Result`][reemote.actions.Result] (`exit_status`,
  `stdout`, `stderr`); it does not raise. Inspect it and raise yourself, exactly
  as the `failed_when`/`register` idiom did. Library-level failures
  (`HostConnectionError`, `PrivilegeError`) still raise.
- **`gather_action` closes its own hosts.** Unlike `gather_fact`, the action
  fan-out tears down every selected host's connection when it finishes, so do
  not `aclose` them afterward; each call re-connects. `run` builds and closes its
  own fresh hosts too, so the three phases do not share connections.
- **Filter to the opt-in hosts before the fan-out.** `gather_action` has no
  `when` of its own; select the host list yourself, or pass `tags=` (a host must
  carry every listed tag) from the same static classifiers the deploy guards on.
- **Keep the declarative halves in the deploys.** The clone, the symlink and the
  config write are idempotent operations and belong in a deploy — only the
  open-ended compile is an action. Resist the temptation to drag the whole role
  into one big `Shell` command; split it and each half keeps the guarantees its
  model makes.
- **The post-build `files.copy` must follow the build barrier.** On the
  barrier-free path, [`files.copy`][reemote.modules.files.files.copy] validates
  `src` in **both** `run()` phases (prepare reads pre-state), so a "build then
  copy" flow cannot share one `run()` deploy — the copy belongs in the deploy
  *after* the build action. Under `run_waves` the same ordering is in-body: the
  `act(Shell)` barrier closes the build wave before the body emits the
  `files.copy` request, so one role body carries the whole sequence (this is
  what [`php_xdebug`](https://github.com/kimjarvis/reemote-examples/blob/main/docs/roles/php_xdebug.md) does). Either way the rename `dest`
  needs an existing parent (create it with
  [`files.directory`][reemote.modules.files.files.directory] in deploy 1 / the
  setup wave), and `overwrite=True` is sha1-gated: drift is overwritten
  (Ansible's `force: yes`), equal content no-ops, and `mode`/`user`/`group`
  converge in the same request — no separate `files.file` pass.
