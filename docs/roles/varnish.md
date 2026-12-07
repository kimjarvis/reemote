# varnish — Varnish Cache role

Installs and configures Varnish Cache.

Adapted from Ansible role: [`geerlingguy.varnish`](https://github.com/geerlingguy/ansible-role-varnish)

Supported OSs: Ubuntu, RedHat

<!---
| Waves | `3` on a changed Ubuntu host (0–2), `4` on a changed RedHat one (the extra wave is the gated cache refresh, D9); `2` and `3` once converged — the handler wave disappears |
| Outputs | none — the deploy returns `None`; no other role reads varnish's results |
| Extra deps | **`reemote[templates]`** — four Jinja2 templates render through `reemote.roles._render` |
| Offline test | [`tests/roles/test_varnish.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_varnish.py) |
| Factory | plain (non-`async`) — the runner calls `varnish(v)`; the release read is a `fact` barrier and the signing key is fetched by `apt.sources_file` itself |

`varnish` installs and configures Varnish Cache on Ubuntu and RedHat hosts from
packagecloud: the repository dependencies (`apt-transport-https`/`gnupg2`, or
`yum-utils` plus `pygpgme` below EL8), the vendor key and repository — a deb822
`.sources` file on Ubuntu, `/etc/yum.repos.d/varnishcache_<repo>.repo` on RedHat,
followed there by the metadata refresh the role gates on the repository changing —
the `varnish` package plus an optional VMOD package, the `/etc/systemd/system`
directory, the rendered sysvinit fragment (`/etc/default/varnish` or
`/etc/sysconfig/varnish`), the `varnish.service` unit override, the
`varnish.params` environment file that EL7+ and xenial write instead of the
fragment, the optional default VCL, the admin secret, the started/enabled
services, and upstream's `reload systemd` + `restart varnish` handlers, folded
into one restart request (D4).

It is a **library role**, not a script: one factory that returns a resumable
deploy, so a program composes it with `yield from scoped("varnish", varnish(v))(host)`
and a run is one `run_waves` pass. The Ansible role's whole task list is that
single deploy, and its `defaults/main.yml` is `VarnishVars`.

This is the corpus's **one-checkpoint template role** on the Debian side — the
shape the docker role does *not* have, because upstream flushes its handlers
nowhere mid-play: both of them run at the end of the play, so one report is the
faithful notification read. RedHat carries a **second** checkpoint, not for a
handler but because one of its setup tasks is gated on another task's `changed`
flag, which only a closed wave can report (D9).

```python
info = yield fact(LinuxDistribution)              # wave 0 — codename, segment, major
plan = varnish_plan(hv, info, host.family)        # four renders and the gates, frozen
yield from repositories(plan)(host)               # wave 1 — deps + vendor repo
if plan.family == "RedHat":
    repo_report = yield checkpoint("repository setup done")
    if host.name in changed_hosts(repo_report, (ADD_YUM_REPO,)):
        yield op(dnf.makecache, …)                # wave 2 — only if the repo moved (D9)
yield from packages(plan)(host)                   #         varnish + optional VMODs
yield from configure(plan)(host)                  #         unit dir + the gated files
yield from services(plan)(host)                   #         the enabled-services loop
configure_report = yield checkpoint("configure done")
notified = changed_hosts(configure_report, plan.notify_names)
yield from restart_handler(notified, "varnish", daemon_reload=True)(host)  # last wave
```

Both families read the same one `fact` barrier, and the guard is a family test: an
Alpine entry returns before the first `yield`, exactly as it did when the role was
Ubuntu-only.

## 1. What it is, and where it came from

The role's tasks map onto reemote operations and barriers. Status vocabulary:
**covered** (a direct operation), **recipe** (a documented shape change),
**barrier** (a read the body consumes), **deviation** (a deliberate difference).

| Ansible task | reemote stage | Status |
| --- | --- | --- |
| `include_vars: "{{ ansible_facts.os_family }}.yml"` | the frozen `SYSVINIT_CONFIG_PATHS` / `SYSTEMD_UNIT_DIR` tables, keyed by family | recipe |
| `set_fact: varnish_packagecloud_repo` | pure `packagecloud_repo()` — `6.6` → `varnish66` | covered |
| `include_tasks setup-RedHat.yml` | `repositories()`'s RedHat branch + `packages()`'s installer, chosen from the same `plan.family` | covered (D11) |
| `include_tasks setup-Debian.yml` | `repositories()`'s Ubuntu branch, behind `apt_use_packagecloud` as upstream's `when:` is | covered |
| `yum: name=yum-utils state=present` | `dnf.packages(packages=REDHAT_DEPENDENCY_PACKAGES)` | covered |
| `yum: name=pygpgme`, `when: distribution_major_version \| int < 8` | a second `dnf.packages`, opened from the read `major` | covered (D11) |
| `yum_repository:` (eleven keys, `register: …_addition`) | one `dnf.repo(src=…)` writes eight of them — the #84 pair `module_hotfixes`/`priority` included; `sslverify`/`sslcacert` are dnf's own defaults | deviation (D8) |
| `command: yum -q makecache …`, `when: …_addition.changed` | `checkpoint("repository setup done")` → `changed_hosts` → `dnf.makecache(repos=(…,))` | barrier (D9) |
| `apt: name=[apt-transport-https, gnupg2]` | `apt.packages(packages=DEPENDENCY_PACKAGES)` | covered |
| `get_url: …/gpgkey → /etc/apt/trusted.gpg.d/…asc` + `apt_repository:` | one `apt.sources_file(signed_by=<URL>)` — fetches control-side, installs `/etc/apt/keyrings/varnishcache_<repo>.asc` | deviation (D1) |
| `apt_repository:` implicit `apt-get update` | `update_cache=True` chains the refresh on a real change | deviation (D2) |
| `apt:`/`yum: name={{ varnish_package_name }}` and the VMOD package | the family's own manager, two requests, the VMOD one gated | covered |
| `file: path={{ varnish_systemd_override_path }} state=directory` | `files.directory(SYSTEMD_UNIT_DIR, mode="0755")` | covered |
| `template: varnish.j2 → {{ varnish_sysvinit_config_path }}/varnish` (`notify`) | `render_sysvinit` → `files.install` at the family's own path + a `files.file` metadata pair | covered (D6) |
| `template: varnish.service.j2 → /etc/systemd/system/varnish.service` (`notify` ×2) | `render_unit` → `files.install` + pair; this override is what the handler's folded reload fires for | deviation (D4) |
| `template: varnish.params.j2` (RHEL 7+ / xenial, no `notify`) | `render_params` → `files.install` + pair, **neither** of them in the notifying set | covered (D6) |
| `template: {{ varnish_default_vcl_template_path }}` (`when: varnish_use_default_vcl`) | `render_default_vcl` (bundled text, or a controller-side path read) → `files.install` + pair | covered |
| `template: secret.j2` | `render_secret` — the value plus a newline, plain Python | covered |
| two `service:` loops over `varnish_enabled_services` (`when:` contradicts on Debian) | one `systemd.service(running=True, enabled=True)` per unit | deviation (D5) |
| `handlers/main.yml`: `reload systemd` + `restart varnish` | `checkpoint("configure done")` → one `changed_hosts` read → `restart_handler(daemon_reload=True)`, the reload inside the restart | barrier |

Nothing here waits on an unmapped operation. The prerequisites landed before it
started: issue #17 (`apt.sources_file`'s URL `signed_by` form) and issue #14 (the
refresh chaining onto removals), plus both halves of the reload — issue #50 made
`systemd.service(daemon_reload=True)` state-gated, and its follow-up issue #75
taught that gate to see an override a unit had never loaded, which the live run
turned up. The role therefore folds upstream's `reload systemd` handler into its
restart request instead of working around the gate.

One gap surfaced while the role was drafted, and [issue #84](https://github.com/kimjarvis/reemote/issues/84)
has since closed it: `dnf.repo` could not write the task's `module_hotfixes` or
`priority` keys, so an EL8 host might have resolved a different package than the
role would have. It now takes both, so the `.repo` carries the upstream task's
`module_hotfixes=1` and the `priority=` line from
`varnish_packagecloud_repo_yum_repository_priority` (D8) — no hand-built `.repo`
text, so the operation's path, section and mode rules and its fact-compare
idempotence are what the role still relies on.

## 2. Install

```bash
pip install "reemote[templates]"
```

The role renders four upstream templates verbatim, so it imports Jinja2 only
through `reemote.roles._render` — inside the render function, never at module
scope, so `import reemote.roles` stays clean without the extra. SSH access with
the key named in each `connection`, and passwordless sudo (or a `privilege`
section): every request carries `sudo=True`. Each family needs its own manager
(`apt`/`dnf`) and its own packagecloud repository; on RedHat the `yum-utils`
dependency is what upstream's own setup file installs first. On RedHat the
vendor `varnish` RPM additionally needs `libjemalloc.so.2`, which only EPEL
provides — the role never names that repo, so the example composes the shipped
[`repo_epel`](repo_epel.md) role ahead of it (the `elasticsearch_curator`
example's pattern) and the demo run installs the repository itself.

## 3. Variables

`VarnishVars` is a frozen pydantic model (`extra="forbid"`) whose fields carry
bare names; the role name passed to `resolve_vars` binds the entry's `varnish`
role mapping, so an inventory written for the role needs no key gymnastics. The
four derived fields (`packagecloud_repo`, `apt_repo_url`, `apt_gpg_key`,
`yum_repo_baseurl`) default to `None` — "compute it from `version` and the read
distribution", exactly as the role's own `set_fact` and `defaults/main.yml`
templates them. Precedence is
`model defaults < inventory role mapping < overrides`.

--->

::: reemote.roles.varnish
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - varnish

**Variables:**

### Package and repository

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `package_name` | `str` | `varnish` | `varnish_package_name` |
| `modules_package_name` | `str` | `""` — empty skips the VMOD install | `varnish_modules_package_name` |
| `version` | `str` | `6.6` — derives the repo name **and** drives the templates' `version` gates | `varnish_version` |
| `apt_use_packagecloud` | `bool` | `true` — Ubuntu only: when false, neither deps nor repo are managed; the RedHat repository is unconditional upstream | `varnish_apt_use_packagecloud` |
| `packagecloud_repo` | `str \| None` | `null` → `varnish{version without dots}` — **both** families | `varnish_packagecloud_repo` |
| `apt_repo_url` | `str \| None` | `null` → `https://packagecloud.io/varnishcache/<repo>/<distribution>` | `varnish_apt_repo` |
| `apt_gpg_key` | `str \| None` | `null` → `https://packagecloud.io/varnishcache/<repo>/gpgkey` — **no** distribution segment; on RedHat the same URL lands in the `.repo` file's `gpgkey=` line | `varnish_apt_gpg_key_url` |
| `yum_repo_baseurl` | `str \| None` | `null` → `https://packagecloud.io/varnishcache/<repo>/el/<major>/$basearch`, from the read major version | `varnish_yum_repo_baseurl` |
| `packagecloud_repo_yum_repository_priority` | `int` | `1` — RedHat only: the `.repo` file's `priority=` line (D8, issue #84) | `varnish_packagecloud_repo_yum_repository_priority` |

### Listening and administration

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `listen_address` | `str` | `""` — every interface | `varnish_listen_address` |
| `listen_port` | `int` | `80` — the front end; `6081` on a host with a web server | `varnish_listen_port` |
| `admin_listen_host` | `str` | `127.0.0.1` | `varnish_admin_listen_host` |
| `admin_listen_port` | `int` | `6082` | `varnish_admin_listen_port` |
| `secret` | `str` | a fixed UUID — the `varnishadm` `-S` secret | `varnish_secret` |

### VCL and backends

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `use_default_vcl` | `bool` | `true` — when false, no `default.vcl` is written **or** notified | `varnish_use_default_vcl` |
| `default_vcl_template_path` | `str` | `default.vcl.j2` (bundled); anything else is a **controller-side** path | `varnish_default_vcl_template_path` |
| `default_backend_host` / `default_backend_port` | `str` / `int` | `127.0.0.1` / `8080` | `varnish_default_backend_*` |
| `backends` | `dict[str, VarnishBackend]` | `{}` — extra `backend <name> { … }` blocks | `varnish_backends` |
| `vhosts` | `dict[str, VarnishVHost]` | `{}` — name-based `req.http.host` chain in `sub vcl_recv` | `varnish_vhosts` |

### Paths and daemon tuning

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `config_path` | `str` | `/etc/varnish` — absolute, no trailing slash; holds `default.vcl` and `secret` | `varnish_config_path` |
| `limit_nofile` | `int` | `131072` — the unit's `LimitNOFILE` and `NFILES` | `varnish_limit_nofile` |
| `storage` | `str` | `file,/var/lib/varnish/varnish_storage.bin,256M` | `varnish_storage` |
| `pidfile` | `str` | `/run/varnishd.pid` — empty drops `PIDFile=` and `-P` | `varnish_pid_file` |
| `varnishd_extra_options` | `str` | `""` — appended to `ExecStart`/`DAEMON_OPTS` | `varnishd_extra_options` |

### Services

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `enabled_services` | `tuple[str, …]` | `("varnish",)` — each one started **and** enabled (D5) | `varnish_enabled_services` |

<!---

Ports accept the `"80"` spelling upstream declares them with — a `before`
validator coerces a digit string, then the `1–65535` range check applies.
`backends` and `vhosts` are the model's only mappings, and they never reach
`op()` unrendered: `render_default_vcl` turns them into a `str` before the plan
freezes, so the hashability rule is untouched. Validation is fail-fast:
`config_path` must be absolute without a trailing slash (two managed paths
concatenate onto it), `limit_nofile` positive, the names and the secret
non-empty, every mapping key and backend host non-empty, and a list normalizes
to a `tuple`.

One upstream variable is deliberately **absent** as a field:
`varnish_sysvinit_config_path`, which is a `vars/<OS>.yml` input the role
`include_vars` above any inventory value, and so became the `SYSVINIT_CONFIG_PATHS`
table. Naming it — or any other unknown key — in an inventory raises
`RoleVarsError` rather than being silently ignored. Upstream's
`varnish_packagecloud_repo_yum_repository_priority` **is** a field: issue #84
gave `dnf.repo` the `priority=` line it needed (D8).

## 5. Run it

The role is library code; `examples/roles/varnish.py` is the runnable artifact —
a standalone program with its own `main()`, no shared runner. It loads and
validates `inventory.json` from the current working directory, resolves the
role's variables (the defaults overlaid with the entry's `varnish` role mapping,
then the call-site `overrides`), builds the deploy from the `varnish` factory and
drives it with `run_waves` — a `dry=True` one-wave preview, then the real apply —
printing the wave tree each time:

```python
from reemote import resolve_vars, run_waves, scoped, validate_inventory
from reemote.roles import EpelVars, VarnishVars, repo_epel, varnish

def is_redhat(host):                            # static: only host.family
    return host.family == "RedHat"

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    inventory, _switched = await select_vendor_lanes(inventory)   # per-release lane
    vars_set = resolve_vars(
        VarnishVars, "varnish", inventory,
        overrides={"version": "7.6", "listen_port": 6081, "vhosts": {...}},
    )
    epel_vars = resolve_vars(EpelVars, "epel", inventory)          # the prerequisite

    def deploy(host):
        if is_redhat(host):                                       # repo_epel raises elsewhere
            yield from scoped("epel", repo_epel(epel_vars))(host)
        yield from scoped("varnish", varnish(vars_set))(host)

    report, _hosts = await run_waves(inventory, deploy, dry=True)     # one-wave preview
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)               # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/varnish.py
```

The call-site `VARNISH_OVERRIDES` pick `version="7.6"` and `listen_port=6081` for
practical reasons rather than effect: the vendor publishes `varnish66` (the role's
default) for `focal` only, so a current release needs a version its packagecloud
repository actually carries, and `80` is taken on any host already running a web
server. The `backends`/`vhosts` entries turn on the optional `default.vcl` loops,
so the demonstration covers the whole configure stage — four rendered files on a
modern Ubuntu host, and the same four under different names on an EL7+ one — and
the handler they notify.

That vendor lane has a ceiling, and the example respects it. Packagecloud
publishes `varnish76` for `focal`, `jammy` and `noble` only — `oracular`,
`plucky`, `questing` and `resolute` all answer `404` at
`dists/<codename>/Release`, measured December 2026 — so on Ubuntu 26.04 the
repository task dies in the `apt-get update` the add rides (issue #120 item 3).
`select_vendor_lanes` reads each Ubuntu host's `LinuxDistribution` before the demo
starts and writes `apt_use_packagecloud: false` into the `varnish` mapping of the
entries outside the published set: the role's own Debian-side switch, which skips
both the dependency pair and the repository and installs the distribution's
`varnish` (resolute ships `7.7.3-1build1`). The value goes into the inventory role
mapping rather than `VARNISH_OVERRIDES` because `overrides` apply to every host
uniformly while this decision is per release — and because a `false` in the
overrides would switch every Ubuntu host off the vendor unconditionally.

One measured caveat on the pin, recorded because it changes what the RedHat half of
the run installs: packagecloud publishes vendor builds for Ubuntu and for `el/9`
(`varnish` 7.6.0 through 7.6.5, measured December 2026) but `el/10` answers `200`
with an **empty** package list. An empty lane is still a valid repository, so the
unconditional `dnf.repo` write succeeds, the gated `dnf makecache` refreshes
nothing, and the unscoped `dnf.packages` request resolves the distribution's own
`varnish` from AppStream (`7.6.1-5.el10`, a single-package transaction) rather than
the vendor RPM. Every rendered file, the service request and the handler are
unchanged — only the provenance of the installed package differs — so the
vendor-version claim above is Ubuntu/EL9-scoped. `yum_repo_baseurl` is the
override for a host that must get a vendor RPM on EL10 — set it to a lane the
vendor does populate, since the role has no RedHat-side switch for skipping the
repository and otherwise installs the distribution build it resolves today.

The `dry=True` pass is a one-wave preview: varnish's first item is the
`LinuxDistribution` `fact` barrier, and without it neither the apt URL and its
`Suites` nor the `el/<major>` base URL can be built, so the run parks there
(`barrier: LinuxDistribution → unknown until run`) and applies nothing. On a
RedHat host the `epel:` scope comes first and its own distribution read parks
the preview one barrier earlier.

**Run the program twice.** The second run must report no change and fire no
handler: the repo (and on RedHat its key line) is in place, the package is
installed, every rendered file is byte-identical with its `root:root 0644`
metadata, and the unit is running and enabled — so the checkpoint notifies nobody,
the gated `dnf.makecache` is never issued, and the handler wave is empty. That is
the migration's idempotence claim, and the offline suite asserts it on both
families.

## 6. What it does

One deploy. Each barrier closes its own wave, and a wave with no records is not
appended — so the shape below is what the test pins. The `wave` column is Ubuntu's;
RedHat inserts one more after wave 1, which pushes its own configure/service wave
to 2 and its handler to 3.

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `fact(LinuxDistribution)` | on Ubuntu `release_meta.VERSION_CODENAME` feeds the repository's `Suites` and `name` its URL segment; on RedHat `major` feeds the `el/<major>/$basearch` base URL and every `when:` gate — so the whole request stream is a pure function of the frozen plan |
| 1 | the family's `repositories` (Ubuntu: dependencies, then the deb822 repo with its URL-signed keyring; RedHat: `yum-utils`, `pygpgme` below EL8, then `dnf.repo`) **then** — on Ubuntu only — `packages`, `configure` and `services`, closed by `checkpoint("configure done")` | no read sits between the four stages on the apt path, so they share one wave in yield order — which is what lets the repository precede the package install inside a single wave |
| 1→2 | RedHat only: `checkpoint("repository setup done")`, then `dnf.makecache` **if** the `.repo` file moved, then `packages` (through `dnf`), `configure` (the unit directory, the gated sysvinit/unit/params/VCL/secret pairs) and `services`, closed by `checkpoint("configure done")` | the role's `when: varnish_packagecloud_repo_addition.changed` is a read of the previous task's result, which only a closed wave can answer (D9) |
| last | `Restart varnish (handler)` (where any notifying name changed), with `daemon_reload=True` so a `systemctl daemon-reload` precedes the restart while the loaded fragment is stale or outranked by the override on disk | the role's two handlers as one request, in `handlers/main.yml`'s order; an unnotified host yields nothing, so the wave disappears once converged |

Three rules are load-bearing:

* **One checkpoint for the handlers, because upstream flushed nowhere.** Ansible ran
  both handlers at the end of the play, so the notification set is a single
  `changed_hosts(configure_report, plan.notify_names)` read. The docker role needs
  two reports unioned only because of its mid-play `flush_handlers`. RedHat's second
  checkpoint exists for D9's gate and notifies nobody.
* **The notifying names, enumerated from the plan.** `tasks/main.yml` marks exactly
  the four `template` tasks with `notify:`; each open one becomes a name here, plus
  the name of the metadata companion paired with it (D6). All four are open on a
  modern Ubuntu host — eight names — while on EL7+ the sysvinit fragment's gate is
  closed, so six remain. The directory, the packages, the repository, the cache
  refresh and the service loop carry no `notify:` upstream — and neither does
  `varnish.params`, whose pair therefore stays out of the set even on the hosts that
  write it. A test rigs a package-only change on each family to prove the restart
  does **not** fire for it, and another drifts the params file's mode to prove the
  companion converges it without a restart.
* **The reload rides inside the restart.** Upstream notifies `reload systemd`
  from the unit template task alone and `restart varnish` from all four, so a host
  that reloads is always a host that restarts — the two handlers collapse into one
  `restart_handler(..., daemon_reload=True)` driven by a single
  `changed_hosts(configure_report, plan.notify_names)` read. The keyword is
  state-gated (issues #50 and #75): systemd is asked whether the unit's loaded
  fragment is stale *or* outranked by a fragment on disk, so the `daemon-reload`
  lands for the freshly written `/etc/systemd/system/varnish.service`, does not
  land for a change to a non-unit file (the secret, say), and lands nowhere on a
  converged host. Before #75 the gate saw only staleness — a real systemd answered
  `no` for an override it had never loaded, and the folded form restarted the unit
  from the packaged fragment — so the role carried the reload as its own
  unconditional `systemd.daemon_reload` request; that workaround is gone.

A host whose `family` is neither `"Ubuntu"` nor `"RedHat"` returns before its first
`yield`: no requests, no barriers, no report lines — an Alpine entry in a shared
inventory is never contacted, while the two targets run in the same waves.

## 7. Transcript

From `tests/roles/test_varnish.py`, against a simulated Ubuntu 24.04 host and a
Rocky 9 one that share a single `varnish` role mapping (`version: "7.6"`,
`listen_port: 6081`, one backend and one vhost), plus an Alpine host the role never
touches. The key fetch is patched offline. The two targets interleave through the
shared waves; here are the Ubuntu lines of the first pass:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': '24', ...}
  wave 1
    ubuntu: Ensure dependencies are present [changed: 2 package(s) to install]
    ubuntu: Add packagecloud.io Varnish apt repository [changed: signing key from https://packagecloud.io/varnishcache/varnish76/gpgkey will be installed at "/etc/apt/keyrings/varnishcache_varnish76.asc"; apt sources file "/etc/apt/sources.list.d/varnishcache_varnish76.sources" missing or outdated, will be written; apt update]
    ubuntu: Ensure Varnish is installed [changed: 1 package(s) to install]
    ubuntu: Ensure Varnish config path exists [changed: /etc/systemd/system missing, will create]
    ubuntu: Copy Varnish configuration (sysvinit) [changed: content /etc/default/varnish is absent, will install]
    ubuntu: Set Varnish configuration attributes (sysvinit) [no change: file /etc/default/varnish already exists]
    ubuntu: Copy override for systemd unit [changed: content /etc/systemd/system/varnish.service is absent, will install]
    ubuntu: Set Varnish systemd unit attributes [no change: file /etc/systemd/system/varnish.service already exists]
    ubuntu: Copy Varnish default VCL [changed: content /etc/varnish/default.vcl is absent, will install]
    ubuntu: Set Varnish default VCL attributes [no change: file /etc/varnish/default.vcl already exists]
    ubuntu: Copy varnish secret      [changed: content /etc/varnish/secret is absent, will install]
    ubuntu: Set varnish secret attributes [no change: file /etc/varnish/secret already exists]
    ubuntu: Ensure varnish is started and enabled at boot [changed: varnish.service not running (None), will start; varnish.service not enabled, will enable]
    barrier: configure done → 2 hosts notified
  wave 2
    ubuntu: Restart varnish (handler) [changed: daemon-reload; varnish.service already running; varnish.service will restart]
        $ sudo systemctl daemon-reload
        $ sudo systemctl restart varnish.service
```

(The barrier lines print the closed wave's merged count, and both targets were busy
in wave 1 — which is why an Ubuntu-only checkpoint reads `2 hosts notified` here
while only the Ubuntu host's own names are ever in its set.)

The rerun — every barrier re-runs (they are reads, not cached plan values), the
checkpoints find nothing, and the **handler wave disappears entirely**:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {...}
  wave 1
    ubuntu: Ensure dependencies are present [no change: all packages present]
    ubuntu: Add packagecloud.io Varnish apt repository [no change: apt sources file "…" is already configured]
    ...
    ubuntu: Ensure varnish is started and enabled at boot [no change: varnish.service already running; varnish.service already enabled]
    barrier: configure done → 0 hosts notified
```

The Rocky 9 lines of that first pass, in the same waves — and the reason RedHat
needs one wave more than Ubuntu. Its `repositories` stage ends at a checkpoint, the
refresh it authorizes opens the next wave, and the rest of the task list follows in
that same wave; the converged pass issues no refresh at all, because the `.repo`
file did not move.

```text
  wave 0
    barrier: LinuxDistribution → {'name': 'Rocky', 'family': 'RedHat', 'major': '9', ...}
  wave 1
    web1: Ensure Varnish dependency is installed [changed: 1 package(s) to install]
    web1: Add Varnish packagecloud.io yum repo [changed: repo file /etc/yum.repos.d/varnishcache_varnish76.repo missing or differs from the desired content]
    barrier: repository setup done → 2 hosts notified
  wave 2
    web1: Refresh yum metadata cache if repo changed [changed: dnf makecache (varnishcache_varnish76)]
        $ sudo dnf -y makecache '--disablerepo=*' --enablerepo=varnishcache_varnish76
    web1: Ensure Varnish is installed [changed: 1 package(s) to install]
    web1: Ensure Varnish config path exists [changed: /etc/systemd/system missing, will create]
    web1: Copy override for systemd unit [changed: content /etc/systemd/system/varnish.service is absent, will install]
    web1: Set Varnish systemd unit attributes [no change: file /etc/systemd/system/varnish.service already exists]
    web1: Copy Varnish configuration (systemd) [changed: content /etc/varnish/varnish.params is absent, will install]
    web1: Set Varnish configuration attributes (systemd) [no change: file /etc/varnish/varnish.params already exists]
    web1: Copy Varnish default VCL [changed: content /etc/varnish/default.vcl is absent, will install]
    web1: Copy varnish secret      [changed: content /etc/varnish/secret is absent, will install]
    web1: Ensure varnish is started and enabled at boot [changed: varnish.service not running (None), will start; varnish.service not enabled, will enable]
    barrier: configure done → 2 hosts notified
  wave 3
    web1: Restart varnish (handler) [changed: daemon-reload; varnish.service already running; varnish.service will restart]
```

No `Copy Varnish configuration (sysvinit)` line appears for `web1`: EL9 is past that
task's gate, and `Copy Varnish configuration (systemd)` stands in its place — with no
notification riding it. The Alpine host appears in no wave of either pass: no barrier
record, no request line.

The live two-pass run — the Ubuntu half only — against a real Ubuntu 24.04 host
(192.168.0.181, Varnish `7.6`, `listen_port: 6081`) reproduced the shape: three
waves, one `Restart varnish (handler)` line in the last one carrying both the reload
and the restart, and a rerun of thirteen no-change requests with no handler wave. Two
details are worth recording. `default.vcl` *differed* rather than being absent,
because the vendor package ships its own file, and `apt-transport-https` was already
installed. **The RedHat family is verified offline only**: the widening was checked by
the simulated Rocky 9 host above (`pytest tests/roles/test_varnish.py`), not against a
live EL machine, so the `.repo` text and the gated `dnf makecache` carry the simulated
host's reading of them.

The reload is what makes the override real, and that is the part issue #75 fixed.
An earlier pass on that host — reload folded in, gate still staleness-only — wrote
`/etc/systemd/system/varnish.service`, asked systemd whether the unit was
reload-pending, heard `no`, and restarted the unit from
`/usr/lib/systemd/system/varnish.service`: `systemctl show -p FragmentPath` still
named the packaged file. Now that the gate also weighs the unit against the load
roots, that same single request reloads first, so `FragmentPath` becomes the
override and `ExecStart` is the rendered `-a :6081 -T 127.0.0.1:6082
-P /run/varnishd.pid -f /etc/varnish/default.vcl -S /etc/varnish/secret
-s file,...,256M`, which `varnishadm status` confirms as `Child in state running`.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | `get_url` into `/etc/apt/trusted.gpg.d` + `apt_repository` become **one** `apt.sources_file(signed_by=<URL>)` | the key lands as `/etc/apt/keyrings/varnishcache_<repo>.asc` referenced by a deb822 `Signed-By:`; `trusted.gpg.d` is the mechanism upstream's own comment calls deprecated, and the deb822 form is what this migration was scoped with |
| D2 | The index refresh rides `update_cache=True` | it chains onto a *real* sources change (write or removal, issue #14) instead of `apt_repository`'s unconditional `apt-get update` |
| D3 | The templates' `is version(…)` test is **registered** on the render environment | plain Jinja2 ships no `version` test; `VERSION_COMPARATORS` reproduces Ansible's numeric comparison, the `zabbix_agent` precedent — a template detail, not a library gap |
| D4 | The role's two handlers are **one** request, `restart_handler(notified, SERVICE, daemon_reload=True)` | upstream notifies `reload systemd` from the unit task alone and `restart varnish` from all four, so any host that reloads also restarts; the keyword's `SystemdNeedDaemonReload` gate (issues #50 and #75) reloads exactly while the loaded fragment is stale or outranked by the override on disk, where an unconditional `systemd.daemon_reload` — which this role carried until #75 landed — reloaded on every notifying change, a secret-only one included |
| D5 | `varnish_enabled_services` is **honored** | both upstream tasks gate on `ansible_facts.os_family != 'Debian'`, a contradiction for every Debian-family host, so as written the loop is dead code on Ubuntu; the migration implements what the variable says it means |
| D6 | Each rendered file gets a paired `files.file` metadata companion | `files.install` is idempotent on *content only*, while Ansible's `template` reports owner/group/mode drift too; the companion converges those bits and carries its own notifying name |
| D7 | The family guard is the **body's opening `if`**; variable gates become **pydantic validation** | off-target hosts emit nothing at all (no skipped-request log); bad values — ports out of range, an empty name, a relative `config_path` — all raise `ValidationError` before any host is contacted |
| D8 | `dnf.repo` writes eight of the `yum_repository` task's eleven keys | `sslverify`/`sslcacert` are already dnf's own behaviour; the pair that once needed [issue #84](https://github.com/kimjarvis/reemote/issues/84) is now expressible — `module_hotfixes=1` stops EL8's modular solver from filtering the repo down to the platform package, and `priority=` rides upstream's `varnish_packagecloud_repo_yum_repository_priority` even though only `dnf-plugin-priorities` readers consult it |
| D9 | RedHat closes its repository stage with a second checkpoint, `checkpoint("repository setup done")` | `dnf.makecache` is stateless and always reports a change, so only the closed wave's report can answer upstream's `when: …_addition.changed`; the `kubernetes` role's D14 is the precedent, and Ubuntu's chained refresh (D2) needs no such read |
| D10 | The xenial-only service task (`use: "service"`) is **not** reproduced | reemote's `systemd.service` has no backend override, and the main loop is already one request per name for every family (D5), so a 16.04 host gets the systemd request; the two xenial *template* gates are honored, being plain file writes |
| D11 | The family and release gates stay **fact** gates | the role already has to read `LinuxDistribution` for its repository URL, so `major` decides the EL7/EL8 branches and `VERSION_CODENAME` the xenial ones instead of the gates becoming overridable variables (as they had to in [`security`](security.md)); an inventory declares a family, and this role reads the release anyway |
| — | `set_fact` and `include_vars` **freeze** | the repo name becomes `packagecloud_repo()`, the two OS-dispatch files become the `SYSVINIT_CONFIG_PATHS` / `SYSTEMD_UNIT_DIR` tables, and the rendered texts become module constants proven byte-identical to `templates/*.j2` |

## 9. Scoped out

* **Alpine.** Upstream ships no `vars/Alpine.yml`, no `setup-Alpine.yml` and no apk
  task, so the family is not a target and an Alpine entry emits nothing at all.
* **The `use: "service"` xenial loop.** See D10 — the backend override has no
  reemote equivalent, and the family's own service loop already covers the unit.
* **`varnish_default_vcl_template_path` as a *remote* template.** Upstream resolves
  the name against the role's `templates/` directory; here the bundled text is
  inlined and any other value is read **controller-side**, so a host-side template
  directory is not consulted.
* **VCL beyond the bundled default.** The role ships one VCL; a real deployment
  brings its own. Set `use_default_vcl=False` and manage the VCL with your own
  `files.install` requests, or point `default_vcl_template_path` at a local file.

--->
