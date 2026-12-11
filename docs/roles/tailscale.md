# tailscale — Tailscale node role

Installs, authenticates and connects a Tailscale node, or removes it.

Adapted from Ansible role: [`artis3n.tailscale.machine`](https://github.com/artis3n/ansible-role-tailscale)

Supported OSs: Ubuntu, RedHat

<!---
| Waves | present, binaries managed: **2** (the distribution read, then the request wave closed by the status read); present with `manage_binaries_skip`: 1; absent: 1 request wave |
| Outputs | `TailscaleOutputs(backend_state, online, current_tailnet, tailscale_ips)` — read by a composing role |
| Extra deps | none (`reemote[templates]` is not needed) |
| Offline test | [`tests/roles/test_tailscale.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_tailscale.py) |

`tailscale` brings a node onto a tailnet on both target families: the vendor
package repository (the apt tree keyed by the Ubuntu release **codename**, the RPM
tree by the enterprise-linux **major** version), the `tailscale` client package,
the `tailscaled` systemd unit, the node authentication and connection (the
`tailscale up --authkey=…` task), and the closing "is connected" read — or, with
`state: absent`, the mirror teardown: stop the daemon, purge the package, remove
the repository and delete the daemon's state trees.

This is a **mapping** role: the `reemote.modules.tailscale` surface
(`ensure_authenticated`, `ensure_connection_state`, the `TailscaleStatus` fact) and
the apt/dnf/systemd/files operations already ship, so the whole role is one
resumable per-host deploy and the two reads the Ansible play took between its
steps — the distribution facts that key the repository URL, and the post-`up`
connection check — become barriers *inside* the body rather than a second `run()`:

```python
distro = yield fact(LinuxDistribution)          # the codename / major behind the repo URL
yield from manage_binaries(family, segment)(host)
yield from start_daemon()(host)
yield from authenticate(hv)(host)               # op(ensure_authenticated) + op(ensure_connection_state)
status = yield fact(TailscaleStatus, sudo=True) # outputs source AND the "Connected" assertion (D8)
```

## 1. What it is, and where it came from

| Ansible task | reemote request | Status |
| --- | --- | --- |
| `set_fact` / `include_tasks: tasks/determine_distro_family.yml` | the `host.family` switch + two frozen repository constants | deviation (D1) |
| `apt_key` + `apt_repository` (Debian) / `get_url` + `apt.sources_file` (Ubuntu) | `apt.sources_file(signed_by=…, update_cache=True)` | covered |
| `apt: name={{ tailscale_package }} state={{ state }}` | `apt.packages(packages=(…,))` | covered |
| `zypper`/`dnf` repo file (RedHat) | `dnf.repo(baseurl=…, gpgkey=…, repo_gpgcheck=True)` | covered |
| `yum`/`dnf: name={{ tailscale_package }} state={{ state }}` | `dnf.packages(packages=(…,))` | covered |
| `systemd: name=tailscaled state=started enabled=yes` | `systemd.service(running=True, enabled=True)` | covered |
| `command: tailscale up --authkey=file:… {{ tailscale_args }}` (`register`, `retries`, `no_log`) | `op(ts.ensure_authenticated, auth_key=…, …)` + `op(ts.ensure_connection_state, present=True)` | recipe (D3/D4) |
| `template: tasks/templates/state.j2` + the SHA256 authkey idempotency stamp | dropped — reconciled on the live status fact | deviation (D6) |
| `handler: Confirm Tailscale is Connected` (`command: tailscale status`, `when` + `until`) | `yield fact(TailscaleStatus, sudo=True)` + a `Running` assertion | deviation (D8) |
| `tasks/facts.yml`: `tailscale status` / `whois` / version, `register` | the `TailscaleOutputs` read back from that status fact | deviation (D7) |
| `tasks/uninstall.yml`: `systemd` stop, `apt`/`dnf` remove, repo remove, `tailscale logout` | `systemd.service(running=False, enabled=False)`, `apt/dnf.packages(present=False)`, `apt/dnf` repo removal, `files.directory(present=False)` × 2 | deviation (D10) |
| `include_vars: vars/<distro>.yml`, the per-distro `when` tables | the frozen Ubuntu/RedHat constants, one family guard | deviation (D1) |

No library gap blocked this migration: `apt.sources_file`/`dnf.repo` carry the
vendor-repo add, the `tailscale` module already ships `ensure_authenticated` (a
spool-and-install `tailscale up`), `ensure_connection_state` and the
`TailscaleStatus` fact the outputs and the connected assertion read. The only
non-mapped surface is `tailscale whois` (hostname, services, tags) and the CLI
version string, which the status fact does not model — a feature-only gap on the
optional facts path, not a blocker (D7).

## 2. Install

```bash
pip install reemote          # or: uv add reemote
```

Nothing else. No `reemote[templates]` — the role renders no template and reads no
YAML; it is pure f-string-free constant wiring over the shipped operations.

SSH access to each Ubuntu/RedHat host with the key named in its `connection`, and
passwordless sudo (or a `privilege` section in the inventory): every request
carries `sudo=True`, because reemote has no play-level `become` — the repository,
package, unit and `tailscale up` all touch root-owned state.

## 3. Variables

`TailscaleVars` is a frozen pydantic model (`extra="forbid"`) whose fields carry
bare names; the role name passed to `resolve_vars` binds the entry's `tailscale`
role mapping, so an inventory written for the role needs no key gymnastics.

--->

::: reemote.roles.tailscale
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - tailscale

**Variables:**

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `state` | `Literal["present","latest","absent"]` | `present` — role default is `latest` (D2) | `state` |
| `auth_key` | `str` | `""` | `tailscale_authkey` |
| `hostname` | `str \| None` | `null` — **reemote addition** (D3) | — (`tailscale up --hostname`) |
| `login_server` | `str \| None` | `null` — **reemote addition** (D3) | — (`tailscale up --login-server`) |
| `advertise_tags` | `tuple[str, …]` | `()` | `tailscale_tags` |
| `up_skip` | `bool` | `false` | `tailscale_up_skip` |
| `manage_binaries_skip` | `bool` | `false` | `tailscale_manage_binaries_skip` |
| `release_stability` | `Literal["stable"]` | `stable` — **frozen** (D9) | `release_stability` |
| `insecurely_log_authkey` | `bool` | `false` — **inert** (D9) | `insecurely_log_authkey` |
| `auth_key_in_state` | `bool` | `true` — **inert** (D9) | `auth_key_in_state` |
| `verbose` | `bool` | `false` — **inert** (D9) | `verbose` |

<!---

Precedence is `model defaults < inventory role mapping < overrides`. Sequences are
`tuple`, never `list`: the model is frozen and hashable, and a value that reaches
`op()` must hash (`advertise_tags` is passed straight to `ensure_authenticated`).
The inert knobs are carried rather than dropped so an existing inventory still
binds — the offline test pins that `verbose`/`insecurely_log_authkey`/
`auth_key_in_state` change no request.

`tailscale_args` is *not* a field: `ensure_authenticated` authenticates through a
fixed spool-and-install command with no arbitrary-argument channel, so a
`tailscale_args` key in the inventory is a forbidden extra (`RoleVarsError`), not a
silent no-op (D3). `hostname` and `login_server` are the two flags the role reached
through it, promoted to first-class params here.

## 5. Run it

The role is library code; `examples/roles/tailscale.py` is the runnable artifact —
a standalone program with its own `main()`, no shared runner. It loads and
validates `inventory.json` from the current working directory, resolves the role's
variables (the defaults overlaid with the entry's `tailscale` role mapping, then
the call-site `build_overrides()`), builds the deploy from the `tailscale` factory
and drives it with `run_waves` — a `dry=True` one-wave preview, then the real
apply — printing the wave tree each time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import TailscaleVars, tailscale

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(TailscaleVars, "tailscale", inventory, overrides=build_overrides())
    deploy = tailscale(vars_set)
    report, _hosts = await run_waves(inventory, deploy, dry=True)   # one-wave preview
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)             # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/tailscale.py
```

Bringing a node onto a tailnet needs a `TAILSCALE_AUTH_KEY` secret, which has no
place in an inventory-driven example, so `build_overrides()` reads it from the
environment: with the key set the run installs, starts `tailscaled` **and**
authenticates and connects each host; without it the demo falls back to
`up_skip=True`, which installs the client and starts the daemon but leaves the node
logged out. `export TAILSCALE_AUTH_KEY=tskey-auth-…` and re-run to see the
authentication wave.

The `dry=True` pass is a one-wave preview: the body's first item is the
`LinuxDistribution` barrier, so the run parks there (`barrier: LinuxDistribution →
unknown until run`), gathers facts over SSH but applies nothing. A converged
rerun is the real preview.

`main()` maps the role's failure modes (bad inventory, `ValueError` from a rejected
variable, a missing auth key for a non-skipped connect, an unreadable distribution
fact, or the node not `Running` after up, `CommandError`, `HostConnectionError`,
`PrivilegeError`, `OSError`, `TypeError`) to a one-line stderr message and exit 1.

**Run the program twice.** The second pass must report no change: the repository
and package are installed, the unit is running and enabled, and an already
`Running` node makes `ensure_authenticated`/`ensure_connection_state` no-ops —
which is the migration's idempotence claim, and the offline suite asserts it on
both families. To take Tailscale back off, set `state="absent"` and re-run.

> **This example connects for real and mutates the hosts named in
> `inventory.json`.** Do not run it against machines you do not own.

### 5.1 Composing this role

`examples/roles/tailscale.py` runs `tailscale` on its own. To use it as a
*component*, embed it with
`out = yield from scoped("tailscale", tailscale(v))(host)` — see
[`examples/roles/composing_roles.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/composing_roles.py).
The role returns `TailscaleOutputs` on **every** path, including the family guard's
early return and the `absent` teardown (both carry empty defaults), so a parent can
gate a dependent stage on `out.online` without special-casing skipped hosts.

## 6. What it does

One deploy. Each barrier closes its own wave, and a wave with no records is not
appended — so the wave count is host- and config-dependent:

| Wave | Item | Why |
| --- | --- | --- |
| 0 (unless `manage_binaries_skip`) | `fact(LinuxDistribution)` | the release codename / enterprise major the vendor repository URL interpolates, and the only proof the declared family matches the machine |
| 1 | `manage_binaries` (`apt.sources_file`/`dnf.repo`, then `*.packages`) → `start_daemon` (`systemd.service`) → `authenticate` (`op(ensure_authenticated)`, `op(ensure_connection_state)`) — all one wave, closed by `fact(TailscaleStatus, sudo=True)` | the driver materializes and applies one request per host before pulling the next, so `tailscaled` exists by the time the service request runs (the `repo_epel` precedent); the status read is both the outputs source and the connected assertion (D8) |

The `absent` stream is a single request wave — `systemd.service(running=False,
enabled=False)`, the package removal, the repository removal, then the two
`files.directory(present=False)` state-tree removals — and reads nothing, so it
never runs the `LinuxDistribution` barrier.

There is **no checkpoint**: the role has no config file whose change should restart
anything, so there is no handler fan-in — the "is connected" step was only ever a
post-condition read, and it is a `fact` barrier here (D8). A host whose
`host.family` is outside `"Ubuntu"`/`"RedHat"` returns before its first `yield`, so
it emits no requests, no barriers and no report lines at all.

## 7. Transcript

Sketch of a fresh Ubuntu host, first pass, key present (the offline suite
`tests/roles/test_tailscale.py::test_wave_tree_and_secret_never_logged` pins the
two-wave shape, that the rerun reports no change, and that the auth key never
reaches the log -- `ensure_authenticated` spools it and passes
`--authkey=file:/tmp/reemote-tailscale-auth-…`, never argv):

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Ubuntu', 'major': 24, 'minor': 4, 'release_meta': {'VERSION_CODENAME': 'noble'}}
  wave 1
    node1: Add the Tailscale repository  [changed: /etc/apt/sources.list.d/tailscale-stable.sources absent, will install]
    node1: Install tailscale             [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y … install tailscale
    node1: Start the Tailscale daemon    [changed: tailscaled.service not running (None), will start; not enabled, will enable]
    node1: Authenticate the Tailscale node [changed: tailscale up with auth key]
        $ scp <auth key> -> /tmp/reemote-…/authkey
        $ sudo sh -c 'chmod 600 … && tailscale up --authkey=file:… … && rm -rf …'
    node1: Connect the Tailscale node    [no change: already Running]
    barrier: TailscaleStatus → {'backend_state': 'Running', 'self_dns_name': 'node1.example.ts.net', 'tailscale_ips': […], 'current_tailnet': 'example.ts.net', 'online': True}
```

The rerun — `LinuxDistribution` answers again (it is a read, not a cached value),
every request no-ops, and no line reports a change. The `node1: Install tailscale`
reports `[no change: all packages present]`, the unit is already running/enabled,
`ensure_authenticated` sees a `Running` node and yields nothing, and the status read
still returns `Running`, so the assertion holds.

An Alpine (or any non-target) host appears in no tree: no barrier record, no
request line.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | A host outside the `"Ubuntu"`/`"RedHat"` families emits **nothing at all**; the role's per-distro `include_vars` tables collapse to two frozen repository constants | the family guard is the body's opening `if`, not a `when=` on each request. Debian/Pop!_OS/OSMC/Mint, Fedora, openSUSE, Arch and the Alpine/OpenRC leg are out of the chosen target set |
| D2 | `state` defaults to `"present"`, not the role's `"latest"` | `dnf.packages` reports a change on every run for `latest` (no upgradable-package fact yet), so only `present` converges; an explicit `latest` still upgrades on the apt path |
| D3 | `tailscale_args` is a **forbidden extra**, not a silently-dropped one; `--hostname`/`--login-server` are surfaced as `hostname`/`login_server` params | `ensure_authenticated` runs a fixed spool-and-install `tailscale up` with no arbitrary-argument channel; the two flags operators reached through it most often become first-class fields, and an unexpected `tailscale_args` key raises `RoleVarsError` rather than being ignored |
| D4 | `tailscale_up_timeout` and the `async`/`poll`/`register` on the `up` task are dropped | reemote is fail-fast: the operation returns once the command has run, and a transient failure aborts the run for the operator to re-run |
| D5 | `tailscale_oauth_ephemeral`/`_preauthorized` build no query parameters | those are properties of the auth key itself, so the operator supplies an OAuth key that already carries them and the spool transports it |
| D6 | The `state.j2` SHA256 idempotency file, its XDG state directory and README are dropped | reemote reconciles authentication on the live `TailscaleStatus` fact, not a stamp file — a node already `Running` is a no-op with no recorded key hash |
| D7 | The `facts.yml` whois/ipv4/ipv6/version registered outputs become `TailscaleOutputs` | IPv4/IPv6 and the tailnet are covered; `tailscale whois` (hostname, services, tags) and the CLI version string are not modelled by the status fact, so they are scoped out — a feature-only gap on the optional facts path, not a blocker |
| D8 | The `Confirm Tailscale is Connected` handler is a `fact` barrier plus a `Running` assertion, not a `checkpoint`/handler | the role has no config file whose change should restart anything, so there is no fan-in to notify; the `up` task's handler was only ever a post-condition read, and it doubles as the outputs source here |
| D9 | `insecurely_log_authkey`, `auth_key_in_state` and `verbose` are carried but **inert**; `release_stability` is frozen to `"stable"` | reemote never logs the spooled key and has no per-request verbosity, and the role's unstable build branch is out of scope |
| D10 | The uninstall `tailscale logout` step is replaced by the package purge plus state-tree removal (`files.directory(present=False)`) | reemote has no logout operation, and the node identity a logout would clear goes with `/var/lib/tailscale` |

## 9. Scoped out

* **Non-target families.** Debian (non-Ubuntu), Fedora, openSUSE, Arch and the
  Alpine/OpenRC leg are not migrated: `vars/<distro>.yml` and its `include_vars`
  dispatch disappear into the two frozen repository constants and the body's
  `host.family` switch. An off-target host is skipped, not mapped.
* **The unstable build.** `release_stability: unstable` and the `when: release_stability == 'unstable'`
  task are out of scope; the field is frozen to `"stable"`.
* **`tailscale whois` outputs.** Node services, tags and the CLI version string
  (the role's `facts.yml` whois leg) are not modelled by the status fact (D7); the
  `TailscaleOutputs` carry backend state, online, tailnet and node IPs only.
* **Arbitrary `tailscale up` flags.** Everything the role passed through
  `tailscale_args` other than `--hostname`/`--login-server`/`--advertise-tags` has
  no channel here (D3); a caller needing one runs its own operation.
* **Per-host privilege.** Tailscale needs root and the inventory says how a host
  elevates; there is no play-level `become` to reproduce, and one run has one
  privilege view per host.

--->
