# passenger — Phusion Passenger (nginx module) role

| | |
| --- | --- |
| Role | [`geerlingguy.passenger`](https://github.com/geerlingguy/ansible-role-passenger) |
| Module | [`reemote.roles.passenger`](https://github.com/kimjarvis/reemote/blob/main/src/reemote/roles/passenger.py) |
| Runner | [`examples/roles/passenger.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/passenger.py) |
| Target | **Ubuntu** — hosts in the `"Ubuntu"` OS family |
| Variables | the entry's `passenger` role mapping → `PassengerVars` |

<!---
| Waves | `5` on a changed host (0–4); `4` once converged — the handler wave disappears |
| Outputs | none — the deploy returns `None`; no other role reads passenger's results |
| Extra deps | **`reemote[templates]`** — two Jinja2 templates render through `reemote.roles._render` |
| Offline test | [`tests/roles/test_passenger.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_passenger.py) |
| Factory | plain (non-`async`) — the runner calls `passenger(v)`; the release and CPU reads are `fact` barriers, the keyserver lookup is a `control` barrier and the `notify` read is a `checkpoint`, all inside the body |

`passenger` installs [Phusion Passenger](https://www.phusionpassenger.com) as an
nginx module from the vendor apt repository and writes the two configuration
files the role owns. On Ubuntu: the Phusion signing key in
`/etc/apt/trusted.gpg.d/passenger.gpg`, `apt-transport-https`, the
`oss-binaries.phusionpassenger.com` sources line, the `nginx` and
`libnginx-mod-http-passenger` packages, and the symlink that enables the packaged
module load file. Then the rendered `/etc/nginx/nginx.conf` — whose
`worker_processes` comes from the host's own CPU count — and the rendered
`/etc/nginx/sites-available/passenger` vhost with its `sites-enabled` symlink, the
optional removal of Ubuntu's default site, and the `restart nginx` handler both
template tasks notify.

It is a **library role**, not a script: one factory that returns a resumable
deploy, so a program composes it with
`yield from scoped("passenger", passenger(v))(host)` and a run is one `run_waves`
pass. The Ansible role's whole task list is that single deploy, and its
`defaults/main.yml` is `PassengerVars`.

The role is the corpus's clearest **three-barrier configure read**: the release
(`LinuxDistribution`) picks which arm of `nginx.conf` renders *and* supplies the
repository's suite, the keyserver body is fetched on the controller because
`apt.key` takes key content and not a keyserver, and the CPU count
(`hardware.Cpus`) fills the template variable upstream resolved from
`ansible_processor_vcpus` — a value no static inventory can know.

```python
info = yield fact(LinuxDistribution)          # wave 0 — codename + template arm
key_text = yield control(files.fetch_url, KEYSERVER_URL)   # wave 1 — D2
yield from repository(codename, io.BytesIO(...))(host)     # wave 2 — key, repo
yield from install()(host)                                #          pkgs + module link
cpus = yield fact(hardware.Cpus)                          #          closes the wave
yield from configure(configure_plan(hv, distribution, str(cpus)))(host)
notified = changed_hosts(yield checkpoint("configure done"), notifying_names(plan))
yield from handler(notified)(host)                        # wave 4 — restart nginx
```

## 1. What it is, and where it came from

The role's twelve tasks and one handler map onto reemote operations and three
kinds of barrier:

| Ansible task | reemote stage | Status |
| --- | --- | --- |
| `include_vars: "{{ ansible_facts.os_family }}.yml"` | the frozen `www-data` default (`DEFAULT_NGINX_USER`, from `vars/Debian.yml`) plus the **gathered** distribution name for the templates' gates | recipe (D1/D4) |
| `set_fact: nginx_user={{ __nginx_user }}` (`when: nginx_user is not defined`) | `PassengerVars.user: str \| None = None`, resolved inside `render_nginx_conf` | covered |
| `apt_key: keyserver=keyserver.ubuntu.com id=561F9B9CAC40B2F7` | `control(files.fetch_url, <pks lookup URL>)` → `apt.key(src=<BytesIO>, dest="/etc/apt/trusted.gpg.d/passenger.gpg", keyid=APT_KEY_ID)`, with the **current** Phusion id | barrier + deviation (D2/D11) |
| `apt: name=apt-transport-https state=present` | `apt.packages(packages=(TRANSPORT_PACKAGE,))` | covered |
| `apt_repository: repo='deb … {{ ansible_facts.distribution_release }} main' update_cache=true` | `apt.repo(src=f"deb {REPO_URL} {codename} main", filename=APT_FILENAME, update_cache=True)`, the suite read from the `LinuxDistribution` barrier | covered (D3/D4) |
| `apt: name=[nginx, libnginx-mod-http-passenger]` | one `apt.packages(packages=PACKAGES)`, in the role's order | covered |
| `file: {src: mod-http-passenger.load, dest: 50-mod-http-passenger.conf, state: link}` | `files.link(path=MODULE_LOAD_DEST, target=MODULE_LOAD_SRC)` | covered (D6) |
| `template: nginx.conf.j2 → /etc/nginx/nginx.conf` (`notify`) | `render_nginx_conf` → `files.install(mode="0644")` under the notifying name | recipe |
| `template: passenger.j2 → /etc/nginx/sites-available/passenger` (`notify`) | `render_passenger_vhost` → `files.install(mode="0644")` | recipe |
| `file: {src: sites-available/passenger, dest: sites-enabled/passenger, state: link}` | `files.link(path=VHOST_ENABLED, target=VHOST_AVAILABLE)` | covered |
| `file: {path: sites-enabled/default, state: absent}` (`when: nginx_remove_default_vhost`, `notify`) | `files.file(path=DEFAULT_VHOST, present=False, force=True)`, its name in the notification set only while the flag is set | covered (D5/D9) |
| `nginx_worker_processes: "{{ ansible_processor_vcpus \| default(ansible_processor_count) }}"` | `yield fact(hardware.Cpus)`, rendered **unquoted** | barrier (D7) |
| `handlers/main.yml`: `restart nginx` (`service: name=nginx state=restarted`) | `checkpoint("configure done")` → `changed_hosts` → `service_handler(notified, ("nginx",), action="restarted")` | barrier (D9) |
| the play's `become:` (the role's tasks carry none) | `sudo=True` per request; the run-as user from the inventory `privilege` section | deviation (D8) |

No library gap blocks this migration, so none was filed. The two limits the role
touches already have numbered precedents: `apt.key` takes key **content** rather
than a keyserver (the `dnf.key` issue #25 case), which the `control` barrier
covers, and its `keyid` gate (issue #53) is what makes the import converge instead
of re-running on every pass like the deprecated `apt-key adv` it replaced. Both
templates were probed against ansible-core 2.17 and reproduce byte-for-byte, on
each of their two `ansible_facts.distribution` arms (see §7).

What the offline suite could not see is which key the vendor repository is signed
with *today*. The live run answered it: upstream's pinned id is a 2013 key that
Phusion retired when it rotated the linux-repo signing keys for Passenger 6.1.2,
so a faithful import leaves `apt-get update` reporting `NO_PUBKEY D870AB033FB45BD1`
and nothing installs. The migration therefore imports the key that actually signs
the repository (D11), and §7 records both the failure and the fix.

## 2. Install

```bash
pip install "reemote[templates]"
```

The role renders two upstream templates verbatim, so it imports Jinja2 only
through
[`reemote.roles._render`](https://github.com/kimjarvis/reemote/blob/main/src/reemote/roles/_render.py)
— inside the render function, never at module scope, so `import reemote.roles`
stays clean without the extra. SSH access with the key named in each
`connection`, and passwordless sudo (or a `privilege` section): every request
carries `sudo=True`, since reemote has no play-level `become`.

The run also reaches `keyserver.ubuntu.com` **from the controller** — the body's
`control` barrier fetches the armored key before any host is touched — and
`oss-binaries.phusionpassenger.com` from the host, for `nginx` and
`libnginx-mod-http-passenger`.

## 3. Variables

`PassengerVars` is a frozen pydantic model (`extra="forbid"`) whose fields carry
bare names; the role name passed to `resolve_vars` binds the entry's `passenger`
role mapping, so upstream's `passenger_server_name` is `server_name` there and
`nginx_worker_connections` is `worker_connections` — the `passenger_` and
`nginx_` prefixes are the role's namespace, not part of the field. The two
`None`-able fields mean "compute it from the host", exactly as the role's
`set_fact` fallback and its `{{ ansible_processor_vcpus }}` default do.
Precedence is `model defaults < inventory role mapping < overrides`.

--->

::: reemote.roles.passenger
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - passenger

**Variables:**

### The application vhost (`templates/passenger.j2`)

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `server_name` | `str` | `www.example.com` — the vhost's `ServerName`; non-empty | `passenger_server_name` |
| `app_root` | `str` | `/opt/example/public` — the `root` line, i.e. the app's `public` dir | `passenger_app_root` |
| `app_env` | `str` | `production` — `passenger_app_env` | `passenger_app_env` |

### Passenger directives (`nginx.conf`, Debian arm)

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `root` | `str` | `/usr/lib/ruby/vendor_ruby/phusion_passenger/locations.ini` | `passenger_root` |
| `ruby` | `str` | `/usr/bin/ruby` | `passenger_ruby` |

### `nginx.conf` directives

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `user` | `str \| None` | `null` → `www-data` (`vars/Debian.yml`'s `__nginx_user`), as the role's `set_fact` | `nginx_user` |
| `worker_processes` | `str \| None` | `null` → the `fact(hardware.Cpus)` count, rendered unquoted (D7) | `nginx_worker_processes` |
| `worker_connections` | `str` | `768` | `nginx_worker_connections` |
| `keepalive_timeout` | `str` | `65` | `nginx_keepalive_timeout` |

### Toggles

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `remove_default_vhost` | `bool` | `true` — gates the removal request **and** its presence in the notification set | `nginx_remove_default_vhost` |

<!---

Every value that reaches a template is a `str`, with
`coerce_numbers_to_str` so an inventory writing `worker_connections: 1024` renders
`1024` exactly as Jinja would render the integer. Validation is fail-fast: each of
`server_name`, `app_root`, `app_env`, `root`, `ruby`, `worker_connections` and
`keepalive_timeout` must be non-blank, because each lands in a config directive;
`user` and `worker_processes` may be `null` but not empty, since `null` means "use
the fallback" while `""` would render `user ;`. A typo'd key is an error too
(`extra="forbid"` plus `resolve_vars`' binding), where Ansible would have ignored
it, and a rejected value raises `ValidationError` — a `ValueError` — before any
host is contacted.

## 5. Run it

The role is library code; `examples/roles/passenger.py` is the runnable artifact
— a standalone program with its own `main()`, no shared runner. It loads and
validates `inventory.json` from the current working directory, resolves the role's
variables, builds the deploy from the `passenger` factory and drives it with
`run_waves` — a `dry=True` one-wave preview, then the real apply — printing the
wave tree each time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import PassengerVars, passenger

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(
        PassengerVars, "passenger", inventory,
        overrides={"server_name": "passenger.example.com",
                   "app_root": "/var/www/example/public"},
    )
    deploy = passenger(vars_set)                                      # plain factory
    report, _hosts = await run_waves(inventory, deploy, dry=True)      # one-wave preview
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)                # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/passenger.py
```

The call-site overrides point the vhost at a real application directory and a
name clients actually resolve; `worker_processes` and `remove_default_vhost` are
left alone on purpose, so the CPU-count barrier supplies the directive and the
packaged default site goes away — which is what keeps the config valid, since the
role's vhost declares `listen 80 default_server` and Ubuntu's packaged site
declares the same. The `dry=True` pass is a one-wave preview — passenger's first
item is the `LinuxDistribution` `fact` barrier, so the run parks there
(`barrier: LinuxDistribution → unknown until run`), reads no further state and
applies nothing: without the release neither the repository's suite nor a template
arm can be chosen.

**Run the program twice.** The second run must report no change and fire no
handler: the keyring, the sources file and both packages are in place, the module
and vhost symlinks exist, the default site is gone, and both rendered files are
byte-identical with their `root:root 0644` metadata — so the `configure done`
checkpoint notifies nobody and the handler wave disappears. The two reads stay
unconditional while the writes are what converge: a converged host still reads the
release, still fetches the key body from the keyserver (the barrier line stays)
and still counts its CPUs, and then every request no-ops on its own gate. That is
the migration's idempotence claim, and the offline suite asserts it.

## 6. What it does

One deploy. Each barrier closes its own wave, and a wave with no records is not
appended — so the shape below is what the test pins:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `fact(LinuxDistribution)` | `name` picks which arm of both templates' `ansible_facts.distribution` gate renders, and `release_meta.VERSION_CODENAME` is the repository line's suite; everything after it is a pure function of the read plus the frozen vars |
| 1 | `control(files.fetch_url)` — the keyserver's `pks/lookup` body | `apt.key` takes key content, not a keyserver (D2), and the barrier returns **text**, so a journal can serialise it; the stream is built at the request, once per host (wave 2) |
| 2 | `repository` (the keyring, `apt-transport-https`, the `.list` file with its change-gated refresh), then `install` (both packages, then the module symlink) — closed by `fact(hardware.Cpus)` | no read sits between the five requests, so they share the wave the CPU read closes — which is what lets the vendor repository precede the package install inside a single wave, and the count is read *after* the packages land |
| 3 | `configure`: the two rendered files, the vhost symlink and the gated default-site removal, closed by `checkpoint("configure done")` | the checkpoint is the play's end-of-play handler flush, and the CPU count the plan needed is already in hand |
| 4 | `Restart nginx (handler)`, only where **this host** sits in the checkpoint's set | nobody notified on a converged host, so the wave disappears entirely |

Four rules are load-bearing:

* **Three notifying names, one of them conditional.** `tasks/main.yml` marks
  exactly the two `template` tasks and the default-vhost `file` task with
  `notify: restart nginx`, so `notifying_names(plan)` returns those three —
  or two, when `remove_default_vhost` is off and the removal request was never
  emitted. The keyring, the packages, the repository and both links can change
  nothing upstream, so their names stay out of the set; the suite rigs a
  link-only change to prove the restart does **not** fire for it.
* **The distribution read drives two different things.** The repository suite
  needs `VERSION_CODENAME` and fails the body if it is missing (D4), while
  `name` decides whether `nginx.conf` carries the
  `include /etc/nginx/modules-enabled/*.conf;` line (Ubuntu) or the inline
  `passenger_root`/`passenger_ruby` pair (Debian). Both are the *gathered* read,
  so a Debian machine declared `Ubuntu` in the inventory still gets Debian's
  file — upstream's rendering, not a normalised one.
* **The stream is built where it is consumed.** The key arrives as a barrier
  result and is wrapped in `io.BytesIO` immediately before the `apt.key` request
  that reads it. A stream is hashable but identity-compared, which is fine under
  `run_waves`' single pass per host and would not be as a module constant shared
  across hosts.
* **Nothing is gated on the config files' existence.** Upstream re-renders and
  re-copies on every play, and idempotence comes from the template module
  comparing bytes. Here it comes from `files.install` comparing content, so the
  second pass emits the same requests and changes nothing — no `fact(FileExists)`
  guard, unlike the docker role's RedHat branch.

A host whose `family` is not `"Ubuntu"` returns before its first `yield`: no
requests, no barriers, no report lines — an Alpine or CentOS entry in a shared
inventory is never contacted (D1).

## 7. Transcript

From `tests/roles/test_passenger.py`, against a simulated Ubuntu 24.04 host
(`cpus: 4`, the packaged default vhost present as a symlink) plus a RedHat host
the role never touches. The keyserver fetch is patched offline. Fresh host, first
pass:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': '24', 'minor': '04', 'release_meta': {… 'VERSION_CODENAME': 'noble', …}}
  wave 1
    barrier: fetch_url → -----BEGIN PGP PUBLIC KEY BLOCK-----
  wave 2
    ubuntu: Add Passenger apt key    [changed: install GPG key from <stream> to /etc/apt/trusted.gpg.d/passenger.gpg]
    ubuntu: Add apt HTTPS capabilities [changed: 1 package(s) to install]
    ubuntu: Add Phusion apt repo     [changed: apt repo "deb https://oss-binaries.phusionpassenger.com/apt/passenger noble main" missing, will be added to /etc/apt/sources.list.d/oss_binaries_phusionpassenger_com_apt_passenger.list; apt update]
    ubuntu: Install Nginx and Passenger [changed: 1 package(s) to install]
    ubuntu: Ensure passenger module is enabled [changed: /etc/nginx/modules-enabled/50-mod-http-passenger.conf missing, will create]
    barrier: Cpus → 4
  wave 3
    ubuntu: Copy Nginx configuration into place [changed: content /etc/nginx/nginx.conf differs, will install]
    ubuntu: Configure passenger virtual host [changed: content /etc/nginx/sites-available/passenger is absent, will install]
    ubuntu: Ensure passenger virtual host is enabled [changed: /etc/nginx/sites-enabled/passenger missing, will create]
    ubuntu: Ensure default virtual host is removed [changed: /etc/nginx/sites-enabled/default is not a file, will remove first; file /etc/nginx/sites-enabled/default does not exist]
    barrier: configure done → 1 host notified
  wave 4
    ubuntu: Restart nginx (handler)  [changed: nginx.service already running; nginx.service will restart]
        $ sudo systemctl restart nginx.service
```

Two lines are worth reading twice. `Install Nginx and Passenger` reports one
package because `nginx` is already installed on the simulated host — the module
package is the only one missing, and it comes from the repository the same wave
just added. And the default-vhost removal reports *"is not a file, will remove
first"*: Ubuntu ships that path as a **symlink**, which the `File` fact reads as
"exists, not a file", so the task only converges because of `force=True` (D5).

The rerun — every barrier re-runs (they are reads, not cached plan values), the
checkpoint finds nothing, and the **handler wave disappears entirely**:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {…}
  wave 1
    barrier: fetch_url → -----BEGIN PGP PUBLIC KEY BLOCK-----
  wave 2
    ubuntu: Add Passenger apt key    [no change: GPG key D870AB033FB45BD1 already in an apt keyring]
    ubuntu: Add apt HTTPS capabilities [no change: all packages present]
    ubuntu: Add Phusion apt repo     [no change: apt repo "deb … noble main" exists]
    ubuntu: Install Nginx and Passenger [no change: all packages present]
    ubuntu: Ensure passenger module is enabled [no change: link /etc/nginx/modules-enabled/50-mod-http-passenger.conf already exists]
    barrier: Cpus → 4
  wave 3
    ubuntu: Copy Nginx configuration into place [no change: content already up to date (/etc/nginx/nginx.conf)]
    ubuntu: Configure passenger virtual host [no change: content already up to date (/etc/nginx/sites-available/passenger)]
    ubuntu: Ensure passenger virtual host is enabled [no change: link /etc/nginx/sites-enabled/passenger already exists]
    ubuntu: Ensure default virtual host is removed [no change: file /etc/nginx/sites-enabled/default does not exist]
    barrier: configure done → 0 hosts notified
```

The RedHat host appears in neither tree: no barrier record, no request line.

Both pinned trees carry the fetched PGP block's bytes verbatim, which is what
`report.tree()` does with a `control` barrier whose result is a multi-line
`string` — the `repo_epel`/`zabbix_agent` precedent, a reporting question rather
than a role one.

The suite also pins the two renders themselves: `UBUNTU_CONF`, `DEBIAN_CONF` and
the vhost text are transcribed line-by-line from an ansible-core 2.17 run of the
upstream templates, and a test asserts each constant's `sha256` and length against
the probe's recorded values (`7a78a27a5aa3`/1152, `63887d88a392`/1332 and
`21b917718c01`/154) before asserting that the role renders the same bytes for a
host on each arm. The transcription and the migration's fidelity are therefore both
checked, and a Debian host's tree differs from Ubuntu's in exactly the one
directive block — no `modules-enabled` include, inline `passenger_root` and
`passenger_ruby`.

### Live verification

The example program, run twice for real against the demo Ubuntu host
(`supervisor@192.168.0.181`, Ubuntu 24.04.5 `noble`, nginx 1.24.0-2ubuntu7.21
already installed, active and enabled and owning `:80`, an empty
`/etc/nginx/modules-enabled`, `sites-enabled/default` a symlink to
`sites-available/default`, no Passenger package, keyring or source file). Its
`dry=True` preview is the one-wave park
(`barrier: LinuxDistribution → unknown until run`); the apply pass — command
lines and the fetched key body elided, both verbatim in the transcript:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 4, 'release_meta': {… 'VERSION_CODENAME': 'noble', 'ID': 'ubuntu', …}}
  wave 1
    barrier: fetch_url → -----BEGIN PGP PUBLIC KEY BLOCK----- … -----END PGP PUBLIC KEY BLOCK-----
  wave 2
    ubuntu: Add Passenger apt key    [changed: install GPG key from <stream> to /etc/apt/trusted.gpg.d/passenger.gpg]
    ubuntu: Add apt HTTPS capabilities [no change: all packages present]
    ubuntu: Add Phusion apt repo     [changed: apt repo "deb https://oss-binaries.phusionpassenger.com/apt/passenger noble main" missing, will be added to /etc/apt/sources.list.d/oss_binaries_phusionpassenger_com_apt_passenger.list; apt update]
    ubuntu: Install Nginx and Passenger [changed: 1 package(s) to install]
    ubuntu: Ensure passenger module is enabled [no change: link /etc/nginx/modules-enabled/50-mod-http-passenger.conf already exists]
    barrier: Cpus → 4
  wave 3
    ubuntu: Copy Nginx configuration into place [changed: content /etc/nginx/nginx.conf differs, will install]
    ubuntu: Configure passenger virtual host [changed: content /etc/nginx/sites-available/passenger is absent, will install]
    ubuntu: Ensure passenger virtual host is enabled [changed: /etc/nginx/sites-enabled/passenger missing, will create]
    ubuntu: Ensure default virtual host is removed [changed: /etc/nginx/sites-enabled/default is not a file, will remove first; file /etc/nginx/sites-enabled/default does not exist]
    barrier: configure done → 1 host notified
  wave 4
    ubuntu: Restart nginx (handler)  [changed: nginx.service already running; nginx.service will restart]
```

Five waves, exactly the pinned fresh shape — and two lines read differently from
the offline tree. `Ensure passenger module is enabled` is a **no-op on the first
pass**: `libnginx-mod-http-passenger`'s postinst ships and enables
`50-mod-http-passenger.conf` itself, so the link upstream's task creates already
existed. `SimulatedHost` has no postinst, so the same request reports `changed`
in §7 — the wave *count* is unaffected either way, since a no-change request still
records a line. The removal line is D5 proven load-bearing: `files.file` reports
the symlink as "not a file, will remove first" and then takes it, where the
default `force=False` would have raised.

That `apt update` inside the repository request is also where D11 was found.
With upstream's pinned `561F9B9CAC40B2F7` the key imported fine — the keyserver
still serves it — and this same request then killed the run:
`command failed on ubuntu (exit 100): sudo apt-get update`,
`W: … NO_PUBKEY D870AB033FB45BD1`, `E: The repository
«https://oss-binaries.phusionpassenger.com/apt/passenger noble Release» is not
signed`. Nothing downstream installed. Re-pointing the one constant at the key
that actually signs the repository is what the tree above shows.

The second invocation:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {…}
  wave 1
    barrier: fetch_url → -----BEGIN PGP PUBLIC KEY BLOCK----- … -----END PGP PUBLIC KEY BLOCK-----
  wave 2
    ubuntu: Add Passenger apt key    [no change: GPG key D870AB033FB45BD1 already in an apt keyring]
    ubuntu: Add apt HTTPS capabilities [no change: all packages present]
    ubuntu: Add Phusion apt repo     [no change: apt repo "deb https://oss-binaries.phusionpassenger.com/apt/passenger noble main" exists]
    ubuntu: Install Nginx and Passenger [no change: all packages present]
    ubuntu: Ensure passenger module is enabled [no change: link /etc/nginx/modules-enabled/50-mod-http-passenger.conf already exists]
    barrier: Cpus → 4
  wave 3
    ubuntu: Copy Nginx configuration into place [no change: content already up to date (/etc/nginx/nginx.conf)]
    ubuntu: Configure passenger virtual host [no change: content already up to date (/etc/nginx/sites-available/passenger)]
    ubuntu: Ensure passenger virtual host is enabled [no change: link /etc/nginx/sites-enabled/passenger already exists]
    ubuntu: Ensure default virtual host is removed [no change: file /etc/nginx/sites-enabled/default does not exist]
    barrier: configure done → 0 hosts notified
```

Four waves, every request no-change, `0 hosts notified` and therefore no handler
wave — the pinned converged shape (5 fresh / 4 converged) reproduced on real
hardware, including the `keyid` gate converging on the installed keyring rather
than re-dearmoring the fetch. The key fetch itself stays unconditional (a
`control` barrier re-reads the URL every pass), which is the `apt.key`/`dnf.key`
behaviour recorded in D2.

`/etc/nginx/nginx.conf` grew from 883 to 1152 bytes on pass 1 (the rendered
`worker_processes 4;`, the `modules-enabled` include and the two `passenger_`
directives) and hashed identically afterwards. The host was then restored: `apt
history` showed exactly one transaction — `libnginx-mod-http-passenger` plus the
four packages apt marked `automatic` (`passenger`, `passenger-dev`,
`passenger-doc`, `ruby-rack`) — so `purge --auto-remove` removed all five, the
directory that package's postinst created, `/usr/share/nginx/passenger_temp`
(unowned by any package), went with a `rmdir`, and the keyring, the `.list`, the
module snippet and both Passenger vhost paths were deleted. `nginx.conf` came
back byte-identical to the snapshot (`883` bytes, `sha256 e9ae40a7ba2d…`),
`sites-enabled/default` was relinked, `apt-get update` runs with the two original
ubuntu-keyring files and no Phusion source, `nginx -t` passes, the unit is active
and enabled and `http://127.0.0.1/` serves the packaged welcome page (200). No
`/tmp/reemote-*` spool residue.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | The family parity set is **`"Ubuntu"` only**, and the guard is the body's opening `if` | every task is `apt`/`apt_key`/`apt_repository`, `meta/main.yml` declares Debian and Ubuntu and nothing else, the README promises RedHat/CentOS "(soon)", `vars/RedHat.yml` feeds one variable (`__nginx_user`) that no apt-free task ever reads, and the CI matrix is `ubuntu2404` alone. Debian hosts are *declared* `Ubuntu` (the inventory `family` field has three labels) but keep their own template arm via the **gathered** name, so the parity is the upstream role's real reach, not a scope cut |
| D2 | `apt_key: keyserver=… id=…` becomes a controller-side `control(files.fetch_url)` of the keyserver's `pks/lookup` URL plus one `apt.key(src=<stream>, dest=…, keyid=…)` | `apt.key` takes key content, not a keyserver (the `dnf.key` #25 case), and the `keyid` is what makes the import converge (issue #53). The keyring path is explicit because upstream relied on `apt-key adv`'s deprecated default: the key lands dearmored at `/etc/apt/trusted.gpg.d/passenger.gpg`, `0644` |
| D3 | `apt_repository` names its own file | no `filename` is set upstream, so `APT_FILENAME` reproduces ansible-core's `_suggest_filename` output for that exact repo line — `oss_binaries_phusionpassenger_com_apt_passenger` — and `update_cache: true` becomes the operation's own `update_cache=True`, yielded only after a real sources change (issue #14) |
| D4 | `include_vars: "{{ ansible_facts.os_family }}.yml"` **freezes**, and a missing codename is a hard error | the dispatch feeds one value on the Ubuntu path (`www-data`), so it becomes a module constant; a host whose release file carries no `VERSION_CODENAME` raises `ValueError` at the barrier rather than writing a repository line with an empty suite that `apt-get update` would fail on |
| D5 | `file: state=absent` maps to `files.file(present=False, force=True)` | Ubuntu's default vhost is a **symlink**, and reemote's `File` fact reads a symlink as "exists and is not a file", so the default `force=False` would raise; `force=True` is Ansible's type-agnostic removal and takes only the link |
| D6 | `files.link` creates the link's parent directory when missing (`create_remote_dir=True`, the operation's default) | upstream's `file: state=link` would fail on a host with no `/etc/nginx/modules-enabled`; neither package leaves it absent on Ubuntu, so the difference never shows on a supported host |
| D7 | `nginx_worker_processes`' fact-fed default becomes a `fact(hardware.Cpus)` barrier, rendered **unquoted** | the play resolved `{{ ansible_processor_vcpus \| default(ansible_processor_count) }}` between tasks, so the read lives at that point in the body; this role's default is a plain `{{ }}` expression, unlike the nginx role's quoted folded scalar |
| D8 | The play's `become` is spelled per-request as `sudo=True` | reemote has no play, and the run-as user comes from the inventory `privilege` section |
| D9 | `notify: restart nginx` + `handlers/main.yml` is the in-stream `checkpoint("configure done")` | `changed_hosts(report, notifying_names(plan))` then `service_handler(..., action="restarted")` — no second `run()`. Only the two template tasks and the flag-gated removal notify, so the repository and package tasks carry no name in the set |
| D10 | No service assertion and no `validate: nginx -t` are invented | the role has no task ensuring nginx is running or enabled (the packaged postinst starts it) and the handler is its only service verb; the `nginx` role in this corpus is where config validation lives |
| D11 | `APT_KEY_ID` is Phusion's **current** repository key `D870AB033FB45BD1`, not upstream's `561F9B9CAC40B2F7` | the role pins the 2013 key, which Phusion retired when it rotated the linux-repo signing keys for Passenger 6.1.2; importing it succeeds — the keyserver still serves it — but verifies nothing, so `apt-get update` fails with `NO_PUBKEY D870AB033FB45BD1` and the module package never installs (live-verified on Ubuntu 24.04). The current key's full fingerprint is `C6F448ED4BC80A4E95257250D870AB033FB45BD1`, and `KEYSERVER_URL` is derived from the id, so one constant carries the choice |
| — | Variable gates become **pydantic** validation | every template-interpolated string is non-empty, `user` is a name or `None`, and a bad value raises `ValidationError` (a `ValueError`) in `resolve_vars` before any host is contacted, where Ansible would have rendered `user ;` or failed mid-play |

## 9. Scoped out

* **RedHat and Alpine.** Upstream's README says RedHat/CentOS "(soon)" and ships
  `vars/RedHat.yml` for a family no task actually supports — there is no
  `setup-RedHat.yml`, no yum task and no RedHat CI entry, and Passenger's own
  repository is apt-only. Alpine appears nowhere. Both are excluded by the guard
  as parity, not scope (D1).
* **Managing nginx itself.** The role owns `nginx.conf` and one vhost; the
  `nginx` role in this corpus owns the PPA, the vhost *list*, `nginx -t`
  validation and the two handler channels. A host that needs both should run
  `passenger` and the `nginx` role's variables apart — the two roles write the
  same file, so a deployment picks one owner.
* **The `passenger_` directives beyond the two upstream renders.** `passenger_app_group_name`,
  `passenger_min_instances` and the rest are nginx-config territory; upstream
  ships one `server` block, so this migration renders exactly that. Add them with
  your own `files.install` request or a composing role.
* **`nginx_user` as a registered fact.** Upstream lets a play predefine
  `nginx_user`; here it is a model field whose `null` reproduces the `set_fact`
  fallback, so there is no fact channel to shadow.

--->
