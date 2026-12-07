# fluentd — Treasure Data td-agent Fluentd role

Installs and configures Fluentd through the td-agent package.

Adapted from Ansible role: [`geerlingguy.fluentd`](https://github.com/geerlingguy/ansible-role-fluentd)

Supported OSs: Ubuntu, RedHat

<!---
| Waves | **4 fresh / 3 converged on both families** — the family's leading read closes wave 0, setup + package is wave 1 (gated by the `fluent-gem` probe, D13), the config/plugin/service tail is wave 2, and the restart handler is wave 3 |
| Outputs | none — the deploy returns `None` for every host, including on the family guard's early return |
| Extra deps | **`reemote[templates]`** (jinja2 renders `td-agent.conf.j2`) |
| Offline test | [`tests/roles/test_fluentd.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_fluentd.py) |

`fluentd` installs and configures the Treasure Data `td-agent` Fluentd package on
Ubuntu and RHEL-family hosts: on Ubuntu the `apt-transport-https`/`gnupg2`
dependencies and a URL-signed `td-agent.sources` deb822 drop-in whose signing key
the repository request fetches and installs into `/etc/apt/keyrings/td-agent.asc`;
on RedHat the same key imported into the rpm keyring and the `td.repo.j2` file
built through `dnf.repo`. Then — family-neutral — the `td-agent` package, the
rendered `/etc/td-agent/td-agent.conf` (plus a metadata companion), one
`gem.packages` request per entry in `fluentd_plugins` run through td-agent's
bundled `fluent-gem`, the started-and-enabled unit, and the role's one
`restart fluentd` handler.

It is a **library role**, not a script: one factory that returns a resumable
deploy, so a program composes it with
`yield from scoped("fluentd", fluentd(v))(host)` and a run is one `run_waves`
pass. The Ansible role's whole task list — `setup-Debian.yml`/`setup-RedHat.yml`,
then `main.yml`'s package, two `set_fact`s, template, gem loop and service —
and its one handler are that single deploy; its `defaults/main.yml` is
`FluentdVars`.

The load-bearing shape claim is that **the plugin loop cannot be planned in the
package's own wave**. Each `gem.packages` request reads the `GemPackages` fact by
running `fluent-gem list` while its wave is being *materialized*, and `run_waves`
materializes every request of a wave before applying any of them — so on a host
that does not yet have td-agent the probe would exit 127. The role therefore puts
a `fact(files.FileExists, fluent-gem)` barrier after the package and before the
config/plugin/service tail (D13), the same live-safety gate the `ruby` role uses
for `/usr/bin/gem`. td-agent ships the binary, so a healthy first install reads
`yes` and the whole tail runs in the same invocation; a `no` answer defers the
tail to the next run rather than crashing.

## 1. What it is, and where it came from

Status vocabulary: **covered** (a direct operation), **barrier** (a read the
body parks on), **recipe** (a documented shape change), **deviation** (a
deliberate porting choice).

| Ansible task | reemote request | Status |
| --- | --- | --- |
| `setup-Debian.yml` `apt: name=[apt-transport-https, gnupg2]` | `apt.packages(packages=DEPENDENCIES, sudo=True)` (Ubuntu only) | covered (D2) |
| `setup-Debian.yml` `apt_key: url=GPG-KEY-td-agent` + `apt_repository: repo=... update_cache=yes` | `apt.sources_file(filename="td-agent", uris=(.../<ver>/ubuntu/<codename>/,), suites=(<codename>,), components=("contrib",), signed_by=KEY_URL, update_cache=True, sudo=True)` — the URL key is fetched inside the request | covered (D3) |
| `ansible_distribution` / `ansible_distribution_release` interpolated into the deb URL | `yield fact(LinuxDistribution)` → `distribution_parts(info)` | barrier (D2) |
| `setup-RedHat.yml` `rpm_key: key=GPG-KEY-td-agent` | `yield control(files.fetch_url, KEY_URL)` → `dnf.key(src=stream, keyid="ab97acbe", sudo=True)` | barrier (D4) |
| `setup-RedHat.yml` `template: td.repo.j2` | `dnf.repo(src="treasuredata", baseurl=.../redhat/$releasever/$basearch, description="TreasureData", gpgcheck=True, gpgkey=KEY_URL, sudo=True)` | recipe (D5) |
| `main.yml` `package: name=td-agent state={{ fluentd_package_state }}` | `apt.packages` / `dnf.packages(packages=("td-agent",), present=…, latest=…, sudo=True)` chosen by family | covered (D6) |
| `main.yml` two `set_fact: fluent_gem_executable` gated on `fluentd_version` | `fluent_gem_executable(version)` — a pure branch, no barrier | recipe (D8) |
| `main.yml` `template: td-agent.conf.j2 dest=/etc/td-agent/td-agent.conf` | control-side Jinja2 render → `files.install(content=…, dest=CONFIG_PATH, user/group=root, mode="0644", sudo=True)` | covered (D7) |
| *(that template task's `mode: 0644`, on a pass where content already matched)* | a paired `files.file(path=CONFIG_PATH, mode="0644", sudo=True)`, notifying | recipe (D7) |
| `main.yml` `gem: name=… executable=… state=…` `with_items: fluentd_plugins` | one `gem.packages(packages=(spec,), present=…, gem_bin=…, user_install=False, sudo=True)` per item | covered (D9) |
| the gem loop + config/service tail (all reading `fluent-gem`) | gated by `yield fact(files.FileExists, plan.gem_bin)` after the package | barrier (D13) |
| `main.yml` `service: name={{ fluentd_service_name }} state/enabled` | `systemd.service(service=hv.service_name, running=…, enabled=…, sudo=True)` | covered (D10) |
| `notify: restart fluentd` on the template task | `checkpoint("configure done")` + `changed_hosts(report, NOTIFY_RESTART)` | barrier (D11) |
| handler `service: name=… state=restarted` (`listen: restart fluentd`) | `restart_handler(notified, hv.service_name)` → `Restart td-agent (handler)` | recipe (D11) |
| `include_tasks: setup-{Debian,RedHat}.yml` (`ansible_os_family` dispatch) | the family branch inside `configure` + the body's opening guard | recipe (D1) |

No library gap blocks this migration: `apt.sources_file` carries the URL-signed
key fetch, `dnf.key`/`dnf.repo` carry the RedHat setup pair, `gem.packages` covers
the Ansible `gem` module's `executable`/`version`/`state` surface, and
`files.install`/`files.file` carry the template and its mode. The role ships no
Alpine branch — `setup-*.yml` and its CI are Debian and RedHat only — so an
Alpine host is dropped by the guard rather than mapped onto the apt layout.

## 2. Install

```bash
pip install "reemote[templates]"     # or: uv add "reemote[templates]"
```

`jinja2` is the only extra. The base library imports neither `jinja2` nor
`pyyaml` — they enter through `reemote/roles/_render.py`, and `fluentd` imports
that module *inside* `render_td_agent_conf`, so `import reemote.roles` stays
clean without the extra and a missing `jinja2` surfaces at render time rather
than at import time.

SSH access to each Ubuntu or RedHat host with the key named in its `connection`,
and passwordless sudo (or a `privilege` section in the inventory): every request
carries `sudo=True`, because `/etc/td-agent` and the package databases are
root-owned and reemote has no play-level `become`. The transfers themselves stay
unprivileged — the rendered config is spooled under `/tmp` and the elevated `cp`
installs it. On Ubuntu the signing key is fetched **control-side** inside
`apt.sources_file` (the controller needs egress to `packages.treasuredata.com`);
on RedHat by the body's one `control(files.fetch_url)` barrier feeding `dnf.key`.

## 3. Variables

`FluentdVars` is a frozen pydantic model (`extra="forbid"`) whose fields carry
bare names; the role name passed to `resolve_vars` binds the entry's `fluentd`
role mapping, and every default below is upstream's `defaults/main.yml` verbatim
(the `fluentd_` prefix dropped).

--->

::: reemote.roles.fluentd
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - fluentd

**Variables:**

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `version` | `int` | `3` — the td-agent major version; keys the repo URL and (via `fluent_gem_executable`) the `fluent-gem` path | `fluentd_version` |
| `package_state` | `"present"` \| `"latest"` \| `"absent"` | `present` | `fluentd_package_state` |
| `service_name` | `str` | `td-agent` — the unit the service task and the handler act on | `fluentd_service_name` |
| `service_state` | `"started"` \| `"stopped"` \| `"restarted"` \| `"reloaded"` | `started` | `fluentd_service_state` |
| `service_enabled` | `bool` | `true` | `fluentd_service_enabled` |
| `plugins` | `tuple[Plugin, …]` | `(Plugin(name="fluent-plugin-elasticsearch"),)` — a bare string is accepted and folded to `Plugin(name=…)` | `fluentd_plugins` |
| `conf_sources` | `str` | the upstream `<source>` block scalar | `fluentd_conf_sources` |
| `conf_filters` | `str` | the upstream `<filter>` block scalar | `fluentd_conf_filters` |
| `conf_matches` | `str` | the upstream `<match>` block scalar | `fluentd_conf_matches` |

<!---

Precedence is `model defaults < inventory role mapping < overrides`, and
`extra="forbid"` plus `resolve_vars`' binding report a key that names no field, so
a typo (`packagez`) fails before any host is contacted. Sequences are `tuple`,
never `list`: the model is frozen and hashable, and a value that reaches `op()`
must hash.

`version` is the one field with three effects: the apt URL segment
(`.../<version>/ubuntu/<codename>/`), the yum baseurl (`.../<version>/redhat/…`),
and — exactly as the role's two `set_fact` tasks did — the `fluent-gem` path
(`< 4` → `/opt/td-agent/embedded/bin/fluent-gem`, `>= 4` →
`/opt/td-agent/bin/fluent-gem`). It is a resolved variable, never a fact, so no
barrier reads it (D8).

The three `conf_*` fields are the whole config content: `td-agent.conf.j2` is
just three `{{ fluentd_conf_* }}` slots between section headers, so overriding a
block changes the installed file byte-for-byte (see the render test). They default
to upstream's block scalars verbatim.

### 3.1 Plugin mapping fields

`plugins` items are `Plugin` (`extra="forbid"`, frozen). A bare string in the list
is normalised to `Plugin(name=…)` before validation, so `- fluent-plugin-foo` and
`{name: fluent-plugin-foo, version: 1.2}` both bind.

| Field | Required | Rendered as |
| --- | --- | --- |
| `name` | **yes**, non-empty | the gem name in `fluent-gem install`/`uninstall` |
| `version` | no (`None`) | reemote's `name=version` pin, which `gem.packages` spells `name:version` for gem |
| `state` | no (`present`) | `absent` maps to `present=False` (an uninstall) |

## 5. Run it

The role is library code; `examples/roles/fluentd.py` is the runnable artifact —
a standalone program with its own `main()`, no shared runner. It loads and
validates `inventory.json` from the current working directory, splits the roster
on the td-agent channel each host's release actually has (a control-side
`server.LinuxDistribution` read, closed before the deploys run), resolves the
role's variables (the defaults overlaid with each entry's channel-carrying
`fluentd` role mapping, then the call-site `overrides`), builds the deploy from
the `fluentd` factory and drives it with `run_waves` — a `dry=True` one-wave
preview, then the real apply — printing the wave tree each time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import FluentdVars, fluentd

FLUENTD_OVERRIDES = {
    "plugins": [
        {"name": "fluent-plugin-elasticsearch", "version": "5.4.3"},
        {"name": "fluent-plugin-systemd"},
    ],
}

async def main() -> None:
    entries = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(entries)
    runnable, skipped = await select_lanes(entries)     # per-host td-agent channel
    inventory = runnable                                # armed only after the gate
    vars_set = resolve_vars(FluentdVars, "fluentd", inventory, overrides=FLUENTD_OVERRIDES)
    deploy = fluentd(vars_set)                                     # plain factory
    report, _hosts = await run_waves(inventory, deploy, dry=True)   # one wave deep
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)             # the real apply
    print(report.tree())
```

`version` is absent from the overrides precisely because it is *not* uniform:
`resolve_vars`'s `overrides` apply to every host, while the channel is a per-host
fact, so it belongs in the inventory entry's nested `roles` mapping — which is
what `select_lanes` writes there. Measured against `packages.treasuredata.com` in
December 2026, the lanes are:

| Release | Channel | Why |
| --- | --- | --- |
| Ubuntu 20.04 / 22.04 / 24.04 (`focal`/`jammy`/`noble`) | `5` | the only channel with a `noble` `dists/…/Release`; v3 and v4 404 there |
| Enterprise Linux 9 | `4` | `redhat/9` at v4 ships `td-agent` 4.3.2–4.5.2 with `/opt/td-agent/bin/fluent-gem`; v5's `redhat/9` publishes `fluent-package`/`fluent-release` only, so the name the role installs is unobtainable there |
| Ubuntu 26.04 (`resolute`), Enterprise Linux 10 | none | the candidate trees 404 at v3, v4 and v5 alike, and no base or EPEL package provides `td-agent` |

The last row is a skip, not a failure: those hosts are dropped before the deploy is
built — with a printed banner naming the release read — and, because the inventory
the `finally` reads is armed only after the gate, they are never handed a teardown
of a demo that did not run.

From the repository root:

```bash
uv run python examples/roles/fluentd.py
```

The `dry=True` pass is one wave deep, and on this role the family's **leading**
barrier *is* that wave: an Ubuntu host parks on
`barrier: LinuxDistribution → unknown until run`, a RedHat host on
`barrier: fetch_url → unknown until run`. Because the repository URL (Ubuntu) and
the `dnf.key` stream (RedHat) are built from that read, neither preview fakes the
setup wave it cannot yet build. The Alpine entry of the shipped inventory appears
in no wave at all: the family guard is the body's opening `if`.

**Run the program twice.** The second run must report no change and queue no
handler: the dependencies and package are installed, the key and repository line
are in place (so the change-gated `apt-get update` never re-runs), the config is
byte-identical with root:root `0644` metadata, each gem is present at its
requested version, and the unit is running and enabled. That is the migration's
idempotence claim, and the offline suite asserts it on both families.

> **Shared demo host.** The `ubuntu` demo host has nothing Fluentd-related on it
> before a run; `td-agent`'s forward input listens on TCP `24224` once the service
> starts, and no other role example uses that port. To undo a real run:
>
> ```bash
> ssh <user>@<ubuntu-host> 'sudo systemctl disable --now td-agent'
> ssh <user>@<ubuntu-host> 'sudo apt-get purge --auto-remove -y td-agent'
> ssh <user>@<ubuntu-host> 'sudo rm -f /etc/apt/sources.list.d/td-agent.sources /etc/apt/keyrings/td-agent.asc /etc/td-agent/td-agent.conf'
> ```
>
> The RedHat hosts take the equivalent under `dnf`, minus the purge (the key lives
> in the rpm keyring, not a keyring file):
>
> ```bash
> ssh <user>@<redhat-host> 'sudo systemctl disable --now td-agent'
> ssh <user>@<redhat-host> 'sudo dnf remove -y td-agent'
> ssh <user>@<redhat-host> 'sudo rm -f /etc/yum.repos.d/treasuredata.repo /etc/td-agent/td-agent.conf /etc/td-agent/td-agent.conf.rpmsave'
> ```
>
> The `.rpmsave` is not a typo: the role overwrites the packaged
> `/etc/td-agent/td-agent.conf`, so `dnf remove` renames the modified file rather
> than deleting it (measured on a CentOS Stream 9 host after a full run and the
> example's own undo pass). That pass leaves two things the demo never claims to
> take back — the `.rpmsave` above and the plugin gems under `/opt/td-agent/lib`,
> which no RPM owns and so survive the package removal — while the repository file,
> the imported key and the package itself all go.

## 6. What it does

One deploy. Each barrier closes its own wave, and a wave with no records is not
appended — so the stream is **four waves on a fresh host and three once
converged** (the handler wave disappears when nothing notifies), the same shape on
both families:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | Ubuntu: `fact(LinuxDistribution)`; RedHat: `control(files.fetch_url, KEY_URL)` | the family's one read, which the repository request is built from: the apt URL needs the release codename (D2), `dnf.key` needs the key bytes (D4). It leads, so a dry pass parks here |
| 1 | Ubuntu: `apt.packages` deps → `apt.sources_file` repo → `apt.packages` td-agent; RedHat: `dnf.key` → `dnf.repo` → `dnf.packages` td-agent — closed by `fact(files.FileExists, fluent-gem)` | the setup half (D3/D5/D6). The barrier then asks whether the package landed `fluent-gem`, because the plugin loop below probes it (D13) |
| 2 | `files.install` config → its `files.file` companion → one `gem.packages` per plugin → `systemd.service(running, enabled)` — closed by `checkpoint("configure done")` | the configure half (D7/D9/D10), emitted only when the D13 barrier read `yes`. The checkpoint **is** the play's end-of-play `notify` flush — it reads the wave it just closed and names the hosts whose *config* changed |
| 3 | `handler`: `Restart td-agent (handler)` — only on the hosts the checkpoint named | `changed_hosts(report, NOTIFY_RESTART)`; an empty set yields no request, the wave holds no records, and the driver never appends it — which is why the rerun is one wave shorter |

Three ordering rules are load-bearing:

* **The `fluent-gem` barrier sits after the package, and the tail after it.**
  A dry/plan pass materializes the whole wave's fact reads before applying any
  request, so `gem.packages` could not probe a binary installed in the same wave.
  That gate is why the tail rides a separate wave from the package (D13).
* **The checkpoint immediately follows the tail.** Nothing is yielded between the
  service request and the `checkpoint`, so the report it returns is exactly the
  set the handler needs. Because the tail is *behind* the `gem_ok` gate, a host
  whose package has not landed yet emits neither the config nor the checkpoint's
  notification — the whole tail defers to the next run.
* **Only the config and its mode companion notify.** `NOTIFY_RESTART` is
  `{"Configure Fluentd", "Set Fluentd configuration attributes"}`: the dependency,
  key, repository, package, plugin and service tasks carry no `notify` upstream, so
  a plugin-only change converges *without* a restart wave. That is a test, not an
  assumption.

A host whose `host.family` is neither `"Ubuntu"` nor `"RedHat"` — Alpine, the
family upstream never supported — returns before its first `yield`, so it emits no
requests, no barriers and no report lines at all.

## 7. Transcript

From `tests/roles/test_fluentd.py`, against the simulated Ubuntu host seeded as a
stock machine with no td-agent (the `fluent-gem` bridge added by hand, since the
SimulatedHost's apt mutators record package *names* only, never the shipped
payload). Fresh host, first pass:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': '24', 'minor': '04', 'release_meta': {'ID': 'ubuntu', 'VERSION_ID': '24.04', 'VERSION_CODENAME': 'noble'}}
  wave 1
    ubuntu: Add required dependencies [changed: 2 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install apt-transport-https gnupg2
    ubuntu: Add td-agent repository  [changed: signing key from https://packages.treasuredata.com/GPG-KEY-td-agent will be installed at "/etc/apt/keyrings/td-agent.asc"; apt sources file "/etc/apt/sources.list.d/td-agent.sources" missing or outdated, will be written; apt update]
        $ scp <deb822 sources> -> /tmp/reemote-apt-sources-file-09da67dd287d21f9/sources
        $ sudo sh -c 'mkdir -p /etc/apt/keyrings && cp /tmp/reemote-apt-sources-file-09da67dd287d21f9/sources /etc/apt/keyrings/td-agent.asc && chmod 0644 /etc/apt/keyrings/td-agent.asc && rm -rf /tmp/reemote-apt-sources-file-09da67dd287d21f9'
        $ scp <deb822 sources> -> /tmp/reemote-apt-sources-file-c11b3b3eaa5c6f1c/sources
        $ sudo sh -c 'mkdir -p /etc/apt/sources.list.d && cp /tmp/reemote-apt-sources-file-c11b3b3eaa5c6f1c/sources /etc/apt/sources.list.d/td-agent.sources && chmod 0644 /etc/apt/sources.list.d/td-agent.sources && rm -rf /tmp/reemote-apt-sources-file-c11b3b3eaa5c6f1c'
        $ sudo apt-get update
    ubuntu: Install td-agent         [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install td-agent
    barrier: FileExists → True
  wave 2
    ubuntu: Configure Fluentd        [changed: content /etc/td-agent/td-agent.conf is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-a2db0b9403505d58/content
        $ sudo sh -c 'mkdir -p /etc/td-agent && cp /tmp/reemote-install-a2db0b9403505d58/content /etc/td-agent/td-agent.conf && chown root:root /etc/td-agent/td-agent.conf && chmod 644 /etc/td-agent/td-agent.conf && rm -rf /tmp/reemote-install-a2db0b9403505d58'
    ubuntu: Set Fluentd configuration attributes [no change: file /etc/td-agent/td-agent.conf already exists]
    ubuntu: Ensure Fluentd plugin fluent-plugin-elasticsearch is installed [changed: 1 package(s) to install]
        $ sudo /opt/td-agent/embedded/bin/fluent-gem install --no-user-install fluent-plugin-elasticsearch
    ubuntu: Ensure td-agent is started and enabled at boot [changed: td-agent.service not running (None), will start; td-agent.service not enabled, will enable]
        $ sudo systemctl start td-agent.service
        $ sudo systemctl enable td-agent.service
    barrier: configure done → 1 host notified
  wave 3
    ubuntu: Restart td-agent (handler) [changed: td-agent.service already running; td-agent.service will restart]
        $ sudo systemctl restart td-agent.service
```

Read the two barrier lines as the role's live-safety gate and its notification
read: the `FileExists → True` answer is what lets the plugin tail be emitted at
all (D13), and `configure done → 1 host notified` is the config-change read that
queues the restart. The rerun — three waves, every request a no-op, `0 hosts
notified`, no handler line anywhere:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': '24', 'minor': '04', 'release_meta': {'ID': 'ubuntu', 'VERSION_ID': '24.04', 'VERSION_CODENAME': 'noble'}}
  wave 1
    ubuntu: Add required dependencies [no change: all packages present]
    ubuntu: Add td-agent repository  [no change: apt sources file "/etc/apt/sources.list.d/td-agent.sources" is already configured]
    ubuntu: Install td-agent         [no change: all packages present]
    barrier: FileExists → True
  wave 2
    ubuntu: Configure Fluentd        [no change: content already up to date (/etc/td-agent/td-agent.conf)]
    ubuntu: Set Fluentd configuration attributes [no change: file /etc/td-agent/td-agent.conf already exists]
    ubuntu: Ensure Fluentd plugin fluent-plugin-elasticsearch is installed [no change: all packages present]
    ubuntu: Ensure td-agent is started and enabled at boot [no change: td-agent.service already running; td-agent.service already enabled]
    barrier: configure done → 0 hosts notified
```

The same shape on the RedHat host, first pass — a `control` fetch instead of the
`LinuxDistribution` read, `dnf.key`/`dnf.repo` instead of the apt drop-in, `dnf`
for the package, and one wave fewer nowhere: still four waves (its converged rerun
is likewise three, `0 hosts notified`).

> **Live-run note.** Two real facts about the only Noble-installable channel
> shaped the live run. First, Treasure Data publishes a `noble` apt channel *only*
> for td-agent v5 — the role's verbatim default `version: 3` (and `4`) 404 on
> `dists/noble/Release`, so a default run fails `apt-get update` (exit 100) exactly
> as the upstream Ansible role does. The example therefore resolves `version` per
> host — `5` on the Ubuntu releases v5 serves (the role itself keeps upstream's
> default). Second, the v5 `td-agent` deb is a
> *transitional* package that pulls in `fluent-package`, whose `fluent-gem` lands at
> `/opt/fluent/bin/fluent-gem` — not the `/opt/td-agent/bin/fluent-gem` upstream's
> `version >= 4` branch (which the role reproduces faithfully) looks for. So the
> live apply installs the package, then the D13 `fact(files.FileExists, fluent-gem)`
> barrier reads `False` and **defers the config/plugin/service tail** — exit 0, no
> crash — which is exactly the live-safety behaviour D13 exists for: the
> `fluent-gem list` probe never runs against a path the transitional package does
> not populate. The rerun is likewise stable (`[no change]` deps/repo/package, gate
> still `False`, `0 hosts notified`). The full four-wave tail with the barrier
> reading `True` is proven in the offline suite, where the `fluent-gem` bridge is
> seeded. Both are upstream-drift findings recorded for the batch report, not
> migration defects: no faithful variable value exercises the tail on this host.
>
> The RedHat half measures the other way, which is why the example's EL channel is
> `4` rather than `5`: `redhat/9` at v5 publishes `fluent-package` and
> `fluent-release` and **no** `td-agent` — nothing provides that name either, so a
> v5 pin there fails the package request outright — while `redhat/9` at v4 carries
> `td-agent` 4.3.2 through 4.5.2, whose payload *does* install
> `/opt/td-agent/bin/fluent-gem` and so takes the D13 gate `yes`. `redhat/3` 404s
> on CentOS Stream 9, and there is no EL10 tree at all: `redhat/10` and
> `redhat/10.1` 404 at v3, v4 and v5 alike (measured December 2026, and the reason
> the example skips an EL10 host instead of planning a `dnf` install that cannot
> resolve). Note that the role's own `dnf.repo` line carries
> `skip_if_unavailable=True`, so a dead channel on an EL10 host surfaces as "no
> package matches `td-agent`" rather than as a poisoned transaction — still a
> failure, and one the gate exists to avoid.

Two more shapes are worth reading in the test file.
`test_missing_fluent_gem_defers_the_config_tail`: with the binary withheld, the
stream stops at `Install td-agent` — no config, no plugin, no service, no
handler — proving the tail defers rather than crashing on the same-wave
`fluent-gem list`; bridging `existing_files` and rerunning then runs the tail.
`test_metadata_drift_converges_and_notifies`: content already at the fixpoint but
the file at `td-agent:td-agent 0600` — the install writes nothing, yet
`Set Fluentd configuration attributes` reports changed and the handler runs, D7's
companion doing the job Ansible's `check_file_attrs` did.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | The `include_tasks: setup-{Debian,RedHat}.yml` `ansible_os_family` dispatch becomes the family branch inside `configure` plus the body's opening guard; a host outside `"Ubuntu"`/`"RedHat"` emits nothing at all | the family guard is the body's opening `if`, not a `when=` on each request. There is no Alpine file upstream, so no Alpine branch exists here |
| D2 | The Debian repo line reads `fact(LinuxDistribution)` for the release codename, where kibana/elasticsearch did not | the Elastic repository URL is version-channel-only; Treasure Data's embeds `ansible_distribution \| lower` and `ansible_distribution_release` (`.../<ver>/<dist>/<codename>/<codename> contrib`). A host whose facts yield no codename is a hard error before the repository request is built |
| D3 | `apt_key: url` + `apt_repository` collapse into one `apt.sources_file(signed_by=<url>)` | reemote's URL-signed deb822 form fetches the armored key control-side, installs `/etc/apt/keyrings/td-agent.asc` and writes `/etc/apt/sources.list.d/td-agent.sources` — the modern replacement for a `trusted.gpg.d` drop-in plus a `sources.list` line (the docker precedent). `update_cache: true` rides the same request and, like the module, refreshes only when the file changes |
| D4 | `rpm_key: url` becomes a `control(files.fetch_url)` fetch plus `dnf.key(src=stream, keyid="ab97acbe")` | reemote's `dnf.key` takes a control-side stream, not a URL the target reads (the elasticsearch/kibana recipe). The pinned short id makes the import idempotent through `RpmGpgKeys`; the offline convergence carries a documented keyid bridge, a simulation limit rather than a library gap |
| D5 | `template: td.repo.j2` becomes `dnf.repo`'s constructed file | `dnf.repo` couples the section id and the filename, so the file is `/etc/yum.repos.d/treasuredata.repo` with a `[treasuredata]` section (where upstream wrote `td.repo`); `dnf repolist` still shows the same section. The `baseurl` keeps dnf's `$releasever`/`$basearch` verbatim — dnf expands them at transaction time, exactly as it did for the rendered file |
| D6 | The generic `package: td-agent` runs through `dnf.packages` on RedHat and `apt.packages` on Ubuntu under the task name | Ansible's generic module's family dispatch is the branch here; `package_state` maps to `present=False` (`absent`) or `latest=True` (`latest`) |
| D7 | `template: td-agent.conf.j2` becomes a control-side Jinja2 render installed by `files.install` with a paired `files.file` metadata companion | the companion converges `root`/`root`/`0644` on unchanged content, which `files.install`'s content-only idempotence would miss, and notifies like Ansible's template does on an ownership/mode change (the java/redis/kibana companion precedent). Rendering is why this role needs `reemote[templates]` |
| D8 | The two `set_fact: fluent_gem_executable` tasks collapse to one pure branch on `fluentd_version` | the version is a resolved variable, never a fact, so no barrier reads it: `< 4` gives `/opt/td-agent/embedded/bin/fluent-gem`, `>= 4` `/opt/td-agent/bin/fluent-gem` |
| D9 | `gem: name=… executable=… state=…` `with_items` maps to one `gem.packages` request per item | the reemote `gem` operation covers the Ansible `gem` module's `executable`/`user_install`/version-pin surface, and (unlike logstash's command-task plugins) records a real changed/unchanged report entry. A bare string is a present install of that name; a dict carries `name`/`version`/`state`. A pin uses reemote's shared `<pkg>=<version>` spelling, translated to gem's `<pkg>:<version>` token |
| D10 | `service: name={{ fluentd_service_name }}` becomes `systemd.service` with the running/enabled axes fact-gated and the restarted/reloaded verbs stateless | faithful to Ansible's service module; the service name is a variable here, not the hard-coded constant kibana uses |
| D11 | `notify: restart fluentd` becomes an in-stream `checkpoint` + `changed_hosts` + `restart_handler` | `handlers/main.yml` is a bare `service: state=restarted`, so `restart_handler` emits exactly that, and the unit is the service-name variable. `restarted` always reports changed, faithful to Ansible |
| D12 | Type gates move to `FluentdVars` and the family guard to the body's opening `if` | a wrongly typed variable is a pydantic rejection at `resolve_vars` time, before any host is contacted |
| D13 | The plugin `gem.packages` loop (and the config/service tail riding the same wave) sits behind a `fact(files.FileExists, fluent-gem)` barrier the play did not have | Ansible sequenced the tasks and trusted `fluent-gem` to exist once the package had installed it, but reemote plans a whole wave before applying it, so each `gem.packages` request reads the `GemPackages` fact (`fluent-gem list`) while its wave is being built — against a host where the binary is not yet installed, which exits 127. The barrier closes the package wave and defers the tail to a wave planned only once `fluent-gem` provably exists; td-agent ships it, so a healthy first install reads `yes` and the tail runs in that same invocation (the ruby role's `GEM_BIN` barrier, the live double-run converges) |

## 9. Scoped out

* **Alpine and any other family.** Upstream supports Debian and RedHat only —
  nothing apk-related, no OpenRC unit name — so an Alpine host is dropped by the
  guard rather than mapped onto the apt layout (D1).
* **`td-agent` v5 layout nuances.** The `fluent-gem` path is selected purely by
  `version` (`< 4` embedded, `>= 4` flattened), matching the role's two
  `set_fact` branches; a release that moves the binary again is a constant change,
  not a knob (D8).
* **Buffer directories.** The default config references
  `/var/log/td-agent/buffer/td`; the role never creates that directory, and
  `td-agent`'s own package postinst owns it. A site that needs it managed adds
  `files.directory` requests of its own.
* **Plugin dependencies and native gems.** `gem.packages` runs `fluent-gem
  install`; whether a plugin needs build tools or a native extension is the
  package's business, exactly as it was upstream's. A pin installs that one
  version; the loop does no dependency resolution beyond gem itself.
* **`fluentd_conf_*` beyond the three slots.** Upstream's template is exactly three
  block slots; extra `<label>` sections, `@label` routing or systemd-input tuning
  go in through those `conf_*` strings, not through a new field.
* **Check mode.** `ansible_check_mode` has no analogue beyond the one-wave
  `dry` preview, which parks on the family's leading barrier rather than guessing
  the config it cannot yet build.

--->
