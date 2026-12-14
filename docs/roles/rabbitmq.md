# rabbitmq — install RabbitMQ from the vendor repositories or release RPM

Installs RabbitMQ from the vendor repositories.

Adapted from Ansible role: [`geerlingguy.rabbitmq`](https://github.com/geerlingguy/ansible-role-rabbitmq)

Supported OSs: Ubuntu, RedHat

<!---
| Waves | 2 fresh / 2 converged (Ubuntu — the cache refresh always reports; RedHat 3 fresh / 3 converged, quiet on every request) |
| Outputs | `None` — no composing role in the corpus consumes an output |
| Extra deps | none — the one upstream template (`apt_pin.j2`) renders as an f-string |
| Offline test | [`tests/roles/test_rabbitmq.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_rabbitmq.py) |

`rabbitmq` installs RabbitMQ through the family's own package path. On Ubuntu
(`tasks/setup-Debian.yml`): the `/usr/share/man/man1` gate the erlang postinst's
`mandb` hook needs on Ubuntu ≥ 18, the two `deb1.rabbitmq.com` deb822
repositories (Erlang and RabbitMQ, both signed by the vendor keyring), the
`apt_pin.j2` Erlang version pin, an index refresh, then the `erlang` and
version-pinned `rabbitmq-server` installs. On RedHat (`tasks/setup-RedHat.yml`):
the distro `erlang` package, the vendor release-signing key imported into the
rpm keyring, and the GitHub release `.rpm` downloaded and installed from a
staged path. `tasks/main.yml` closes both arms with the started/enabled service
task.

Enterprise Linux 10 is the one target whose package path the role cannot serve on
its own: EL10 ships no `erlang` at all — not in BaseOS, not in AppStream, not in
EPEL — so its first RedHat request fails with `Unable to find a match: erlang`
(GitHub issue #107, class B). The example answers that with a pre-install pass of
its own (§5) rather than a release branch inside the role, which therefore keeps
one task list for every Enterprise Linux release.

The role's whole task list is one per-host generator, and the read the play took
*between* its steps is a barrier inside it — the `LinuxDistribution` fact the
repository URLs, the pin branch and the man gate all key off, plus one
`control` fetch on RedHat that feeds the armored vendor key to `dnf.key`:

```python
info = yield fact(LinuxDistribution)          # codename / man gate / re-check
plan = rabbitmq_plan(hv, info, host.family)
if plan.family == "RedHat":
    yield from redhat_setup(plan)(host)       # erlang → control key fetch →
                                              # import, download, dnf.rpm
else:
    yield from debian_setup(plan)(host)       # man gate, repos, pin, refresh,
                                              # erlang + pinned rabbitmq
yield from ensure_service(plan)(host)         # systemd.service, both families
```

There is **no checkpoint**: upstream's single `restart rabbitmq` handler is
never notified by any task (D8), so there is no notification to read — the
service request simply rides the setup wave.

## 1. What it is, and where it came from

Status vocabulary: **covered** (a direct operation), **barrier** (a fact/control
read the body needs), **recipe** (a documented shape change), **deviation** (a
deliberate porting choice).

| Ansible task | reemote request | Status |
| --- | --- | --- |
| `meta/main.yml` Fedora/Debian/Ubuntu support, `main.yml` `os_family` includes | `TARGET_FAMILIES = ("Ubuntu", "RedHat")` guard, `apt`/`dnf` dispatch; no Alpine branch exists upstream | deviation (D1) |
| `file: path=/usr/share/man/man1 state=directory` (`when: distribution_major_version \| int >= 18`) | `files.directory(mode="0755", recursive=True)` gated on the plan's `make_man_directory`, read from the gathered fact | barrier + covered |
| `deb822_repository: ... signed_by_url={{ rabbitmq_apt_gpg_url }}` (both repos) | two `apt.sources_file(signed_by=<URL>)` requests — fetches the armored key control-side, installs `/etc/apt/keyrings/<name>.asc` itself | covered (D4) |
| `template: src=apt_pin.j2 dest=/etc/apt/preferences.d/erlang` | f-string render (`apt_pin_content`) → `files.install(content=...)`, the Jinja conditional's `trim_blocks` layout reproduced verbatim | recipe (D3) |
| `apt: update_cache=true` | `apt.update()` — stateless always-changed, exactly like the upstream task | covered (D5) |
| `apt: name=erlang` | `apt.packages(("erlang",))` | covered |
| `apt: name=rabbitmq-server={{ version }}-1` | `apt.packages((f"rabbitmq-server={version}-1",))` — the pinned revision converges on the apt database | covered |
| `package: name=erlang` (RedHat, the file's first task) | `dnf.packages(("erlang",))`, before the key import as upstream ordered it | covered |
| `rpm_key: url={{ rabbitmq_rpm_gpg_url }}` | `control(files.fetch_url, url)` → `io.BytesIO` stream into `dnf.key(keyid="6026dfca")` — the import gates on `RpmGpgKeys`, the fetch runs every pass as `rpm_key` did | deviation (D6) |
| `get_url: url={{ rabbitmq_rpm_url }} dest=/tmp/...rpm` | `files.download_url(url, dest, mode="0644")` — the same control-side fetch, binary body staged intact | recipe (D7) |
| `yum: name={{ rpm path }}` | `dnf.rpm(src, package=..., version=...)` — the identity hint parsed from the staged filename, so a cleaned `/tmp` still converges from the rpm database | deviation (D7) |
| `service: name={{ daemon }} state={{ state }} enabled={{ enabled }}` | `systemd.service(running=state == "started", enabled=...)`, upstream task name kept | covered (D8) |
| `handlers/main.yml`: `restart rabbitmq` | **dropped** — no task in the role carries a `notify`, so it never ran upstream either | deviation (D9) |

No library gap blocked this migration, so none was filed: every task lands on a
shipped operation, fact or barrier — the URL-`signed_by` keyring (issue #17),
the stream-fed `dnf.key` and the `dnf.rpm` identity hint (issue #55) are all
corpus precedents.

## 2. Install

```bash
pip install reemote
```

No extra: the role renders no Jinja2 and reads no YAML — the pin file is an
f-string. SSH access to each host with the key named in its `connection`, and
passwordless sudo (or a `privilege` section in the inventory): every request
carries `sudo=True`, because reemote has no play-level `become`. The release RPM
and both keyring fetches happen on the **controller**, so it needs outbound
HTTPS to `github.com`, `deb1.rabbitmq.com`/`keys.openpgp.org` and
`www.rabbitmq.com`; the host needs its own distro archive for `erlang` on
RedHat — everywhere but EL10, which ships no `erlang` package and where the
example therefore stages the vendor's own el10 build as well (§5). The
`www.rabbitmq.com` key endpoint is one of the vendor CDNs that answer `urllib`'s
default `Python-urllib/3.x` agent with `403 Forbidden`, so every control-side
fetch sends a `reemote (+https://reemote.org)` `User-Agent` instead — the
`files.download_url`/`apt.sources_file` seam ([files module](../modules/files.md)).

-->

::: reemote.roles.rabbitmq
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - rabbitmq

**Variables:**

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `daemon` | `str` | `rabbitmq-server` — the unit name and package base | `rabbitmq_daemon` |
| `state` | `Literal["started", "stopped"]` | `started` — mapped to the `running` axis (D8) | `rabbitmq_state` |
| `enabled` | `bool` | `True` — passes through to `systemd.service` | `rabbitmq_enabled` |
| `version` | `str` | `3.12.2` — dotted digits (one to three parts); feeds the rpm filename, the apt spec and the pin branch (D3) | `rabbitmq_version` |
| `rpm` | `str` | `""` → `rabbitmq-server-<version>-1.el8.noarch.rpm` | `rabbitmq_rpm` |
| `rpm_url` | `str` | `""` → the GitHub release URL for `rpm` at tag `v<version>` | `rabbitmq_rpm_url` |
| `rpm_gpg_url` | `str` | `https://www.rabbitmq.com/rabbitmq-release-signing-key.asc` | `rabbitmq_rpm_gpg_url` |
| `apt_repository` | `str` | `""` → `https://deb1.rabbitmq.com/rabbitmq-server/<distribution>/<codename>` from the gathered fact | `rabbitmq_apt_repository` |
| `apt_gpg_url` | `str` | the `keys.openpgp.org` fingerprint URL of the vendor key | `rabbitmq_apt_gpg_url` |
| `erlang_apt_repository` | `str` | `""` → the same shape under `rabbitmq-erlang` | `erlang_apt_repository` |
| `erlang_apt_gpg_url` | `str` | the same fingerprint URL — both repos carry one key | `erlang_apt_gpg_url` |

<!---

Precedence is `model defaults < inventory role mapping < overrides`. The model is
frozen, and the four fields whose Ansible defaults interpolate other variables or
facts (`rpm`, `rpm_url`, `apt_repository`, `erlang_apt_repository`) use `""` as
their *sentinel*: an empty value is derived in `rabbitmq_plan` from the gathered
distribution (D2), an explicit value wins exactly as a role-var override did.
Validation is fail-fast: `version` must be dotted digits — the pin boundary
compare is an int-tuple compare, so `3.12.2 >= 3.12.10` reads false rather than
lexicographically true (D3) — and `daemon` must be non-empty. All of it raises
`ValidationError` (a `ValueError`) in `resolve_vars`, before any host is
contacted.

## 5. Run it

The role is library code; `examples/roles/rabbitmq.py` is the runnable
artifact — a standalone program with its own `main()`, no shared runner. It
loads and validates `inventory.json` from the current working directory,
resolves the role's variables (the defaults overlaid with the entry's
`rabbitmq` role mapping, then the call-site `overrides`), builds the deploy
from the `rabbitmq` factory and drives it with `run_waves` — a `dry=True`
one-wave preview, then the real apply — printing the wave tree each time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import RabbitmqVars, rabbitmq

RABBITMQ_OVERRIDES = {"version": "3.13.7"}

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    capable = await rabbitmq_capable(inventory)   # vendor-lane ceiling, see below
    if capable is not None:
        inventory = capable
    vars_set = resolve_vars(RabbitmqVars, "rabbitmq", inventory, overrides=RABBITMQ_OVERRIDES)
    deploy = rabbitmq(vars_set)
    report, _hosts = await run_waves(inventory, deploy, dry=True)   # one-wave preview
    print(report.tree())
    await preinstall_demo(inventory)             # EL10 only: the vendor Erlang RPM
    report, _hosts = await run_waves(inventory, deploy)             # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/rabbitmq.py
```

The call-site override raises the version past the pin boundary (to a revision
the vendor `noble` repository actually publishes), so the first apply
demonstrably writes the *modern* branch of the pin file
(`1:26.2.5.9-1`, not the `3.12.2` default's `1:25.3.2.18-1`). `main()` prints
the wave tree and maps the role's failure modes (bad inventory, `ValueError`
from a rejected variable or a codename-less Debian release, `HostConnectionError`,
`PrivilegeError`, `CommandError`, `OSError`, `TypeError`) to a one-line stderr
message and exit 1.

**The Ubuntu lane ceiling.** Resolving issue #120 item 3 meant measuring the
release that fails, and the answer is not the pin: resolute *does* publish a lane
for both `rabbitmq-server` and `rabbitmq-erlang`, but its Erlang starts at
`1:27.3.4.18` while the broker's `Depends` wants a lower series, and apt will not
place it. `apt-get install -s rabbitmq-server=<v>-1` on an Ubuntu 26.04 host ends
in `Unable to satisfy dependencies. Reached two conflicting assignments` for
`3.13.7` and for the current `4.1.8` alike, with the `1:26.2.5.9-1` pin staged and
without it — the pin is inert there precisely because the version it names is not
published. Raising `RABBITMQ_OVERRIDES` therefore fixes nothing, and the role has
no distro-archive path to fall back on: its Debian arm always writes both vendor
`.sources` files and always installs the hard-pinned `rabbitmq-server=<version>-1`.
`rabbitmq_capable` is the example's answer — the capability-gate shape the
`daemonize`, `zabbix_agent` and `php_xdebug` examples use. It probes
`VERSION_CODENAME` on each Ubuntu host with `Shell` before the deploy runs and
returns the servable subset, so a host outside `RABBITMQ_VENDOR_CODENAMES`
(`jammy`, `noble`) is handed back to the skip banner instead of failing mid-wave;
because the gate runs before `inventory` is armed, the undo pass never sees a
skipped host and no host is left holding a half-written repository. An
unreachable host is kept, so the deploy still reports the real connection error.

**The EL10 Erlang pre-install.** EL10 resolves `erlang` nowhere, while the release
RPM this demo installs declares `erlang >= 26.0, < 27.0` — so an untouched EL10
host fails on the role's very first RedHat request. `preinstall_erlang` is the
example's answer, and it is a deploy of its own because the role cannot host the
branch: it crosses the same `LinuxDistribution` barrier the role does, and on an
EL10 host (Fedora is named out — it ships Erlang of its own, and its version
numbering would otherwise read as a very late Enterprise Linux) stages the
vendor's `erlang-26.2.5.21-1.el10.x86_64.rpm` with `files.download_url` and installs
it with `dnf.rpm`. The role's `Ensure erlang is installed.` then reads the rpm
database, reports the package present and emits no command, and the broker's
`rpm -i` finds its dependency satisfied. Ubuntu and EL9 hosts read their release
and yield nothing, and the undo pass needs no extra request for the vendor
package beyond cleaning the staged file out of `/tmp`: it installs under the same
`erlang` name the removal already takes back.

**Run the program twice.** The second run changes exactly one line on Ubuntu —
`Update apt cache.`, because upstream's `apt: update_cache=true` task carries no
`cache_valid_time` and reported changed on every run too (D5) — and nothing at
all on RedHat: the key fetch re-runs (the import gates on the keyring), the
download is content-idempotent, and the install converges through the
`dnf.rpm` hint. Everything else reports no change. That is the migration's
idempotence claim, and the offline suite asserts it.

> **Shared demo host.** The `ubuntu` demo host also runs the other role
> examples. This role leaves two `.sources` files and keyrings, the Erlang pin,
> the `erlang`/`rabbitmq-server` packages and a running `rabbitmq-server.service`
> behind, which no other role reads. To undo a real run:
>
> ```bash
> ssh <user>@<ubuntu-host> 'sudo systemctl disable --now rabbitmq-server; sudo apt-get -y purge rabbitmq-server erlang-nox 2>/dev/null; sudo rm -f /etc/apt/preferences.d/erlang /etc/apt/sources.list.d/{rabbitmq,erlang}.sources /etc/apt/keyrings/{rabbitmq,erlang}.asc; sudo apt-get update'
> ```

## 6. What it does

One deploy. Each barrier closes its own wave, and a wave with no records is not
appended:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `fact(LinuxDistribution)` | the codename and distribution name feed both repository URLs, the Ubuntu-major-18 gate decides the `man` directory, and the pin file's branch reads `version` against `3.12.10`; a declared-RedHat host is re-checked here (D1) |
| 1 | Ubuntu: the whole `setup-Debian.yml` arm in task order (man gate, both repos with their keyrings, the pin, the cache refresh, `erlang`, the pinned `rabbitmq-server`) **then** the service request. RedHat: only `Ensure erlang is installed.`, closed by the `control(files.fetch_url)` key read | no read sits between the Ubuntu requests, so they share one wave in yield order; on RedHat the key fetch is the barrier the `rpm_key` task became |
| 2 | RedHat only: the key import, the staged `.rpm` download, the `dnf.rpm` install, then the service request | the wave the control barrier opens; Ubuntu never reaches a wave 2 barrier |

A host whose `family` is outside **both** target families returns before its
first `yield`: no requests, no barriers, no report lines — an Alpine entry in a
shared inventory is never contacted. Upstream `meta/main.yml` names no Alpine
support, so skipping it is family parity, not a scope cut.

Two rules are load-bearing:

* **No checkpoint.** The corpus's handler roles close a wave to read their
  notification set; this role has one handler and *nothing notifies it* (D9), so
  a checkpoint would close an empty wave and read nobody — the service request
  rides the setup wave instead.
* **The pin branch is derived, not asked.** `apt_pin_content` compares
  `(3, 12, 2)`-style tuples against the `3.12.10` boundary, so the version the
  user sets decides both the pin file and the apt spec in one place —
  `rabbitmq_plan` — and the whole stream is a pure function of the one fact
  read.

## 7. Transcript

From `tests/roles/test_rabbitmq.py`, against the simulated Ubuntu 24.04 host
(stock defaults). Fresh host, first pass — one barrier, then every request in
yield order:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': '24', ...}
  wave 1
    ubuntu: Ensure 'man' directory exists. [changed: /usr/share/man/man1 missing, will create]
    ubuntu: Add Erlang repository [changed: wrote /etc/apt/sources.list.d/erlang.sources]
    ubuntu: Add RabbitMQ repository [changed: wrote /etc/apt/sources.list.d/rabbitmq.sources]
    ubuntu: Setup Erlang version pin [changed: content /etc/apt/preferences.d/erlang is absent, will install]
    ubuntu: Update apt cache. [changed: will run apt-get update]
    ubuntu: Ensure erlang is installed. [changed: 1 package(s) to install]
    ubuntu: Ensure RabbitMQ is installed. [changed: 1 package(s) to install]
    ubuntu: Ensure rabbitmq is started and enabled (if configured). [changed: rabbitmq-server.service not running, will start; ... will enable]
```

The rerun — everything converges through the package database and content
fixpoints except the stateless refresh, which is what upstream's task did
every run:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {...}
  wave 1
    ubuntu: Update apt cache. [changed: will run apt-get update]
    ... (every other line reports no change)
```

The same suite's fresh Rocky 9 host — the control barrier closes the erlang
wave at the task the fetch feeds, the import, download, install and service
follow in wave 2:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Rocky', 'family': 'RedHat', 'major': 9, ...}
  wave 1
    rocky: Ensure erlang is installed. [changed: 1 package(s) to install]
    barrier: fetch_url → -----BEGIN PGP PUBLIC KEY BLOCK-----
  wave 2
    rocky: Add GPG keys. [changed: import GPG key from <stream>]
    rocky: Download RabbitMQ package. [changed: content /tmp/rabbitmq-server-3.12.2-1.el8.noarch.rpm is absent, will install]
    rocky: Ensure RabbitMQ is installed. [changed: install <rpm>]
    rocky: Ensure rabbitmq is started and enabled (if configured). [changed: ...]
```

On the RedHat rerun the fetch still runs (D6), but the import reads its keyid in
`RpmGpgKeys`, the download compares content, and the install answers from the rpm
database even after `/tmp` cleaned the staged file — no request changes. Hosts
outside the two target families — the shipped inventory's Alpine entry — appear
in no tree at all.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | The family guard is the body's opening `if`; the Debian arm migrates the role's Debian-family path as exercised by its Ubuntu target, and a declared-RedHat host is re-checked against the gathered distribution | off-target hosts emit nothing at all; the repository URL, the man gate and the setup arm all key off the gathered fact, so a mislabelled inventory raises before its first request instead of running the wrong arm |
| D2 | The four templated defaults (`rpm`, `rpm_url`, and the two repository URLs) are `""` sentinels derived in `rabbitmq_plan` | the typed model holds literals; a derived value exactly reproduces the `{{ version }}` / `{{ ansible_distribution }}`-`{{ ansible_distribution_release }}` interpolation, an explicit override wins |
| D3 | `apt_pin.j2` renders as a plain f-string over an int-tuple version compare | the template's only control flow is one version check; Ansile's `trim_blocks` layout (no blank lines around the conditional) is reproduced byte-for-byte, and the role needs no `reemote[templates]` extra |
| D4 | `deb822_repository` maps to `apt.sources_file` one-for-one, with the URL `signed_by` form | the operation fetches the armored key control-side and installs the repo-named `/etc/apt/keyrings/<name>.asc` itself — both vendor URLs were verified to serve armored text of the same key — so no separate key-download request exists |
| D5 | `apt: update_cache=true` stays a stateless `apt.update()` request | faithful to upstream: the task carried no `cache_valid_time` and reported changed on every run, so Ubuntu's converged rerun legitimately changes exactly this one entry |
| D6 | `rpm_key` takes the control-side fetch route: `control(files.fetch_url)` feeds the armored text to `dnf.key` as a stream, gated by the pinned short id `6026dfca` | Ansible derived the id from the fetched key itself; the pin reproduces that idempotence but must be updated if upstream rotates the key (the elasticsearch precedent). The fetch runs every pass, as `rpm_key` did — it too downloaded before consulting the keyring |
| D7 | The `get_url` + `yum` pair becomes `files.download_url` plus `dnf.rpm` with the `package`/`version` hint parsed from the staged filename | the download is content-idempotent while `/tmp` keeps the file; the hint carries convergence from the rpm database once it is cleaned (issue #55) |
| D8 | `service` maps to `systemd.service` on both families; `state: started`/`stopped` becomes the `running` axis | every supported Ubuntu and RHEL 7+ release ships systemd (the solr D6 assumption); `enabled` passes through unchanged |
| D9 | The never-notified `restart rabbitmq` handler is not migrated, and the role therefore has no checkpoint | no task in either setup arm, the pin or the service carries a `notify`, so the handler never runs under Ansible either — a checkpoint would close an empty wave and notify nobody |

## 9. Scoped out

* **Alpine.** Upstream `meta/main.yml` names Fedora, Debian and Ubuntu and ships
  no Alpine branch; family parity means Alpine hosts are skipped whole by the
  guard, not supported.
* **Fedora as a distinct target.** The RedHat arm serves it through the same
  dnf/rpm path (the derived `.el8` release RPM is what upstream's own default
  names), but the batch's verification targets Ubuntu and a Rocky-family host.
  The example's EL10 pre-install pass therefore names Fedora out rather than
  reading its major as an Enterprise Linux one.
* **RabbitMQ configuration** (`rabbitmq.conf`, vhosts, users, plugins). The
  upstream role ships none of it — it installs and enables the package and
  stops; neither does this migration.
* **The Erlang pin beyond the template's two branches.** Upstream's
  `apt_pin.j2` encodes exactly the `3.12.10` boundary shipped here (D3); newer
  upstream revisions that widen the table would extend `apt_pin_content`, not
  the role's shape.

-->
