# elasticsearch_curator — Elasticsearch Curator role

Installs and configures Elasticsearch Curator for managing Elasticsearch indices.

Adapted from Ansible role: [`geerlingguy.elasticsearch-curator`](https://github.com/geerlingguy/ansible-role-elasticsearch-curator)

Supported OSs: Ubuntu, RedHat

<!---
| Waves | exactly 3, on either family and on every pass |
| Outputs | none — the deploy returns `None` |
| Extra deps | **yes** — `reemote[templates]` (`curator.yml` is Jinja2 text) |
| Offline test | [`tests/roles/test_elasticsearch_curator.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_elasticsearch_curator.py) |
| Factory | plain (non-`async`) — the runner calls `elasticsearch_curator(v)`; both reads are per-host barriers inside the body |

`elasticsearch_curator` installs [Elasticsearch
Curator](https://www.elastic.co/guide/en/elasticsearch/client/curator/current/index.html),
the index-management CLI, and schedules its actions: the distribution's pip
package, the `elasticsearch-curator` and `argparse` pip installs, the
configuration directory holding `curator.yml` (the connection block) and
`action.yml` (the delete-indices recipe), and one cron entry per configured job.

It is a **library role**, not a script: one factory that returns a resumable
deploy, so a program composes it with
`yield from scoped("elasticsearch_curator", elasticsearch_curator(v))(host)` and a
run is one `run_waves` pass. The Ansible role's whole task list is that single
deploy, and its `defaults/main.yml` is `ElasticsearchCuratorVars`.

## 1. What it is, and where it came from

The role's six tasks map onto reemote operations and two barriers:

| Ansible task | reemote stage | Status |
| --- | --- | --- |
| `include_tasks: setup-Debian.yml` / `setup-RedHat.yml` | the family guard plus `host.family`, dispatching `apt.packages` / `dnf.packages` | covered |
| `apt: name=python3-wheel` (`when:` Ubuntu **and** major `20`) | `yield fact(LinuxDistribution)` then a gated `apt.packages` request | barrier (D6) |
| `yum: name=… enablerepo: epel` | `dnf.packages(packages=…, enable_repos=("epel",))` | covered |
| `pip: name=elasticsearch-curator version=… executable=… extra_args=…` | `pip.packages(packages=(spec,), pip=…, extra_install_args=…)` | covered (D7) |
| `pip: name=argparse` | the second `pip.packages` request | covered (D8) |
| `file: path={{ …config_directory }} state=directory mode=0755` | `files.directory(path, mode="0755")` | covered |
| `~/.curator` tilde expansion in the become context | `yield fact(server.Home, user=<elevated account>)` + `resolve_directory` | barrier (D2) |
| `copy: content='{{ elasticsearch_curator_yaml }}' mode=0644` ×2 | `render_curator_yaml` + `files.install` + a `files.file` mode companion | deviation (D3, D9) |
| `cron: name= job= state= minute= hour= day= weekday= month=` ×N | one `crontab.crontab` request per job | covered (D5) |
| the play's `become:` | `sudo=True` on every request, the run-as user from the inventory `privilege` section | deviation (D1) |

The migration surfaced **one new library gap**, found by the live Ubuntu run: an
elevated `crontab` request wrote root's table while *reading* the connecting
user's, so this role's cron request never converged and copied the login user's
entries into root's table. [Issue #86](https://github.com/kimjarvis/reemote/issues/86)
records it; the fix threads the request's resolved privilege through
`OpContext` so the fact read follows the write, and this role converges on the
fixed library. Everything else the role needed was already there: the `pip`
namespace (issue #26) carries the two installs with their executable and
`extra_args`, the `crontab` module writes the elevated account's table, and both
reads the play took between its tasks — the distribution probe and the home
lookup — are barriers in the one stream.

## 2. Install

```bash
pip install "reemote[templates]"   # or: uv add "reemote[templates]"
```

The role renders `curator.yml` from the upstream template text with Jinja2 and
PyYAML, which reemote does not ship; both arrive through
[`reemote.roles._render`](https://github.com/kimjarvis/reemote/blob/main/src/reemote/roles/_render.py),
the corpus's single jinja2/pyyaml import site, and are imported *inside* the
render function so importing the role stays clean without the extra.

The target needs a working pip: the role installs the distribution's
`python3-pip` package and then drives `pip3` (derived from the package name, as
`defaults/main.yml`'s own Jinja default derived it). Upstream installs into the
system interpreter, and this role is faithful to that, so on a PEP 668 host
(Ubuntu 23.04+, Debian 12+) the system pip refuses the unmanaged install exactly
as the play would — point `pip_executable` at a virtualenv's pip, or
`pip_extra_args` at `--break-system-packages`, to install there anyway. SSH access
to each host with passwordless sudo (or a `privilege` section in the inventory)
is required: every elevated request carries `sudo=True`, because reemote has no
play-level `become`.

## 3. Variables

`ElasticsearchCuratorVars` is a frozen pydantic model whose fields carry bare
names; the role name passed to `resolve_vars` binds the entry's
`elasticsearch_curator` role mapping, so Ansible's
`elasticsearch_curator_http_auth` is `http_auth` here.

--->

::: reemote.roles.elasticsearch_curator
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - elasticsearch_curator

**Variables:**

| Field | Type | Default | Ansible name |
| --- | --- | --- | --- |
| `version` | `str` | `""` | `elasticsearch_curator_version` |
| `cron_jobs` | `tuple[CuratorCronJob, ...]` | the one nightly job | `elasticsearch_curator_cron_jobs` |
| `config_directory` | `str` | `~/.curator` | `elasticsearch_curator_config_directory` |
| `hosts` | `tuple[str, ...]` | `("localhost:9200",)` | `elasticsearch_curator_hosts` |
| `http_auth` | `str` | `""` | `elasticsearch_curator_http_auth` |
| `yaml` | `str` | the upstream template text | `elasticsearch_curator_yaml` |
| `action_yaml` | `str` | the upstream delete-indices recipe | `elasticsearch_curator_action_yaml` |
| `pip_package` | `str` | `python3-pip` | `elasticsearch_curator_pip_package` |
| `pip_executable` | `str` | `""` (derived) | `elasticsearch_curator_pip_executable` |
| `pip_extra_args` | `str` | `""` | `elasticsearch_curator_pip_extra_args` |

<!---

### 3.1 `CuratorCronJob`

One `elasticsearch_curator_cron_jobs` list entry — the role's own `item`.

| Field | Type | Default | Ansible key |
| --- | --- | --- | --- |
| `name` | `str` | required | `item.name` |
| `job` | `str` | required | `item.job` |
| `minute` | `str \| int \| tuple \| None` | `None` (`*`) | `item.minute` |
| `hour` | `str \| int \| tuple \| None` | `None` (`*`) | `item.hour` |
| `day` | `str \| int \| tuple \| None` | `None` (`*`) | `item.day` |
| `weekday` | `str \| int \| tuple \| None` | `None` (`*`) | `item.weekday` |
| `month` | `str \| int \| tuple \| None` | `None` (`*`) | `item.month` |
| `state` | `"present" \| "absent"` | `present` | `item.state` |

Precedence is `model defaults < inventory role mapping < overrides`. Every
sequence arrives as a tuple — a `before` validator converts a JSON list — so the
frozen model stays hashable through the deploy body. Validation is fail-fast:
`config_directory` must be non-empty (an empty one would address the file names
themselves), every `hosts` entry must be a non-empty `host:port` string, `state`
is a `Literal`, and `extra="forbid"` plus `resolve_vars`' binding report a key
that names no field (`http_uth` raises `RoleVarsError` rather than silently
defaulting). An unset schedule field is `None`, which `crontab.crontab` renders
as `*` — the same answer the role's `| default('*')` gave. `pip_extra_args` is a
variable the task reads with `default(omit)` that `defaults/main.yml` never
defines; it is carried as an empty default rather than dropped (D7).

## 5. Run it

The role is library code; `examples/roles/elasticsearch_curator.py` is the
runnable artifact — a standalone program with its own `main()`, no shared runner.
It loads and validates `inventory.json` from the current working directory,
resolves the role's variables, builds the deploy from the
`elasticsearch_curator` factory and drives it with `run_waves` — a `dry=True`
one-wave preview, then the real apply — printing the wave tree each time:

```python
from reemote import resolve_vars, run_waves, scoped, validate_inventory
from reemote.roles import (ElasticsearchCuratorVars, EpelVars,
                           elasticsearch_curator, repo_epel)


def is_redhat(host) -> bool:                       # static: only host.family
    return host.family == "RedHat"

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(
        ElasticsearchCuratorVars, "elasticsearch_curator", inventory,
        overrides={"hosts": ("localhost:9200", "search.example.com:9200"),
                   "pip_extra_args": "--ignore-installed"},
    )
    epel_vars = resolve_vars(EpelVars, "epel", inventory)             # the prerequisite

    def deploy(host):
        if is_redhat(host):                                          # repo_epel raises elsewhere
            yield from scoped("epel", repo_epel(epel_vars))(host)
        yield from scoped("curator", elasticsearch_curator(vars_set))(host)

    report, _hosts = await run_waves(inventory, deploy, dry=True)     # one-wave preview
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)               # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/elasticsearch_curator.py
```

The runner passes two call-site `overrides` — two cluster endpoints, so the
rendered `hosts:` line is visibly the template's own flow-style list rather than
the default's single entry, and `pip_extra_args="--ignore-installed"`, which is
what lets the pip install overwrite a distro-owned `PyYAML` that has no `RECORD`
file. It is *not* the answer to PEP 668: the marker refuses the install before
pip looks at any dependency, which is why the runner also gates on it (below).
It also composes the EPEL prerequisite: on a RHEL-family host
`scoped("epel", repo_epel(epel_vars))` runs ahead of the role, because the role's
`--enablerepo=epel` package request needs the repository to exist. The
`dry=True` pass is a one-wave preview: the role's
first item is the distribution read that gates the Ubuntu wheel request (and on
RedHat `repo_epel`'s own distribution read comes first), so the
run parks there (`barrier: distribution → unknown until run`) and applies no
request.

Before either pass runs, `curator_supported` asks each Ubuntu and RedHat host's own
interpreter whether its stdlib carries the `EXTERNALLY-MANAGED` marker — through
`sysconfig`, since Enterprise Linux keeps its stdlib under `/usr/lib64` where an
`/usr/lib` glob finds nothing either way — and drops the hosts that do, unless the
entry's `elasticsearch_curator` mapping or the overrides give one of the two
channels §2 names. A declined host is out of the inventory before the deploy is
built, so it emits no wave and no error, only a
`== Skipped (PEP 668, no pip channel): … ==` line. The undo pass carries the
matching courtesy: a `server.Which` read of the derived pip executable sits
between the cron entry and the two distributions, so a host that never received
pip hands back no `pip3` command rather than raising *command not found* from
inside the teardown — which is how one host's aborted install used to publish a
second fault host.

**Run the program twice.** The live Ubuntu 24.04 run converged on every request
but one: the pip package, the directory, both files at their modes and the cron
entry all reported *no change* on the rerun — and the entry landed in the
**elevated** account's table while the connecting user's kept only its own
entries (issue #86; before that fix the cron request reported *changed* on every
pass and copied the login user's table into root's). The exception is the role's
own `argparse` task (D8): `pip freeze` — what the `PipPackages` fact consults —
does not list that backport even once it is installed (`pip show argparse` finds
it), so `Install required dependency.` re-runs on every pass; it is upstream's
task kept verbatim, not a migration artifact.

The offline suite asserts the same convergence, plus the two
drift cases the shape implies: a hand-chmodded `curator.yml` is converged by the
`files.file` companion, and edited `action.yml` bytes are re-installed.

## 6. What it does

One deploy, **three waves on either family**, none of them empty but wave 0:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `fact(LinuxDistribution, name="distribution")` | the Ubuntu 20.04 `python3-wheel` gate (D6) — a barrier-only wave, because nothing can be built before it answers |
| 1 | `setup`: the gated wheel request, then the apt/dnf pip package; `install`: the two `pip.packages` requests — closed by `fact(server.Home, user=<elevated account>)` | the driver applies each request before pulling the next, so `pip3` exists when the pip wave runs it; the home read ends the wave and feeds D2's expansion |
| 2 | `configure`: `files.directory`, then per file a `files.install` plus its `files.file` companion, then one `crontab.crontab` per job | the directory exists before the files land in it, and the cron loop is the role's last task |

There is **no checkpoint and no handler**: the role ships no
`handlers/main.yml` and nothing reads an outcome, so a barrier-only wave would
report nothing. The wave count never moves — unlike the corpus's loop-dependent
roles, `cron_jobs` adds requests to wave 2, not waves. A host whose `host.family`
is neither `"Ubuntu"` nor `"RedHat"` returns before its first `yield`, so it emits
no requests, no barriers and no report lines at all.

## 7. Transcript

From `tests/roles/test_elasticsearch_curator.py`, against the simulated Ubuntu
20.04 host (`ubuntu`) with everything at the role's defaults, plus an Alpine host
the role never touches. Fresh host, first pass:

```text
(root)
  wave 0
    barrier: distribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 20, 'minor': 4, 'release_meta': {'VERSION_ID': '20.04', 'VERSION_CODENAME': 'focal'}}
  wave 1
    ubuntu: Ensure wheel is installed (Ubuntu 20.04). [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install python3-wheel
    ubuntu: Ensure pip is installed. [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install python3-pip
    ubuntu: Install Elasticsearch Curator via pip. [changed: 1 package(s) to install]
        $ sudo pip3 install elasticsearch-curator
    ubuntu: Install required dependency. [changed: 1 package(s) to install]
        $ sudo pip3 install argparse
    barrier: elevated home → /root
  wave 2
    ubuntu: Ensure configuration directory exists. [changed: /root/.curator missing, will create]
        $ sudo mkdir -p /root/.curator
        $ sudo chmod 755 /root/.curator
    ubuntu: Write curator.yml and action.yml to configuration directory (curator.yml). [changed: content /root/.curator/curator.yml is absent, will install]
        $ scp <files install> → /tmp/reemote-install-83714963cd2bb037/content
        $ sudo sh -c 'mkdir -p /root/.curator && cp /tmp/reemote-install-83714963cd2bb037/content /root/.curator/curator.yml && chmod 644 /root/.curator/curator.yml && rm -rf /tmp/reemote-install-83714963cd2bb037'
    ubuntu: Set curator.yml attributes. [no change: file /root/.curator/curator.yml already exists]
    ubuntu: Write curator.yml and action.yml to configuration directory (action.yml). [changed: content /root/.curator/action.yml is absent, will install]
        $ scp <files install> → /tmp/reemote-install-5c4a732d1abb09a1/content
        $ sudo sh -c 'mkdir -p /root/.curator && cp /tmp/reemote-install-5c4a732d1abb09a1/content /root/.curator/action.yml && chmod 644 /root/.curator/action.yml && rm -rf /tmp/reemote-install-5c4a732d1abb09a1'
    ubuntu: Set action.yml attributes. [no change: file /root/.curator/action.yml already exists]
    ubuntu: Configure cron jobs for Elasticsearch Curator (Run elasticsearch curator actions.) [changed: crontab entry /usr/local/bin/curator ~/.curator/action.yml absent, will add]
        $ scp <crontab> → /tmp/reemote-crontab-c51d8a264e81581d/crontab
        $ sudo sh -c 'crontab /tmp/reemote-crontab-c51d8a264e81581d/crontab && rm -rf /tmp/reemote-crontab-c51d8a264e81581d'
```

The rerun — same three waves, both reads still answered, every status flipped:

```text
(root)
  wave 0
    barrier: distribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 20, 'minor': 4, 'release_meta': {'VERSION_ID': '20.04', 'VERSION_CODENAME': 'focal'}}
  wave 1
    ubuntu: Ensure wheel is installed (Ubuntu 20.04). [no change: all packages present]
    ubuntu: Ensure pip is installed. [no change: all packages present]
    ubuntu: Install Elasticsearch Curator via pip. [no change: all packages present]
    ubuntu: Install required dependency. [no change: all packages present]
    barrier: elevated home → /root
  wave 2
    ubuntu: Ensure configuration directory exists. [no change: directory /root/.curator already exists]
    ubuntu: Write curator.yml and action.yml to configuration directory (curator.yml). [no change: content already up to date (/root/.curator/curator.yml)]
    ubuntu: Set curator.yml attributes. [no change: file /root/.curator/curator.yml already exists]
    ubuntu: Write curator.yml and action.yml to configuration directory (action.yml). [no change: content already up to date (/root/.curator/action.yml)]
    ubuntu: Set action.yml attributes. [no change: file /root/.curator/action.yml already exists]
    ubuntu: Configure cron jobs for Elasticsearch Curator (Run elasticsearch curator actions.) [no change: crontab entry /usr/local/bin/curator ~/.curator/action.yml already up to date]
```

On `RedHat` the two apt lines become one dnf line carrying the additive
`--enablerepo=epel`, and the wheel request never appears:

```text
    rocky: Ensure pip is installed. [changed: 1 package(s) to install]
        $ sudo dnf install -y --enablerepo=epel python3-pip
```

On a Ubuntu **24.04** host the distribution barrier answers major `24`, so wave 1
opens straight with `Ensure pip is installed.` — the gate is the role's own
`when:` pair, string-compared like Ansible's `distribution_major_version == '20'`.

The rendered `curator.yml` is the upstream template's bytes, probed against
ansible-core's own `Templar` — the flow-style one-line list, the blank line after
`hosts:` that the filter's trailing newline leaves, and the trailing space of the
empty `http_auth`:

```yaml
---
client:
  hosts: ['localhost:9200']

  url_prefix:
  use_ssl: False
  certificate:
  client_cert:
  client_key:
  ssl_no_validate: False
  http_auth: 
  timeout: 30
  master_only: False
logging:
  loglevel: INFO
  logfile:
  logformat: default
  blacklist: ['elasticsearch', 'urllib3']
```

The Alpine host appears in neither tree: no barrier record, no request line.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | Every elevated request carries `sudo=True` explicitly, and the account is the inventory's `privilege` run-as user (`sudo_user`, or `su_user` under `su`, root when neither is set) | the tasks carry no `become:` — upstream relies on the play's, and reemote has no play-level become. That account is also what the `~` of D2 expands against and whose crontab D5 writes, which is how one become-scoped play behaved |
| D2 | `config_directory`'s `~/.curator` is expanded control-side, from a `fact(server.Home, user=elevated_user)` barrier (the `composer` precedent) | Ansible tilde-expanded it in the become context; an absolute value is used as-is, and an unresolvable account raises *after* the read and *before* the first request of the configuration wave is built, so nothing is half-written |
| D3 | `copy: content=` becomes the spool-and-install pair — an unprivileged transfer plus an elevated `mkdir -p`/`cp`/`chmod`/`rm` — each followed by a `files.file` request converging the `0644` mode | transfers never elevate, and `files.install` is idempotent on content alone while Ansible's `copy` enforces `mode=` on every run (the `elasticsearch` precedent). Neither task sets an owner upstream, so neither passes `user`/`group` |
| D4 | The one `copy` task's two `with_items` become two requests, in item order | a request carries one `dest`; the shared task name is suffixed with the file name so the pair stays distinct in the report |
| D5 | `cron` maps onto `crontab.crontab`: `name` → `cron_name` (reemote's own `# reemote-name=` marker), `job` → `command`, `state: absent` → `present=False`, `day`/`weekday` → `day_of_month`/`day_of_week`, an omitted field → `None` (reemote's `*`) | there is no `user=` argument: which table is edited follows the request's privilege (issue #46), so the elevated request lands in the D1 account's table and the job's literal `~` keeps resolving to the same home D2 expanded. The idempotence read follows the same privilege — see issue #86 |
| D6 | `setup-Debian.yml`'s Ubuntu-20.04-only `python3-wheel` task becomes a `fact(LinuxDistribution)` barrier plus a gated request (the `apache`/`certbot` precedent), compared as text like Ansible's `distribution_major_version == '20'`; `enablerepo: epel` becomes the additive `enable_repos` spelling (the `git` precedent) | neither the distribution nor its major version is declared in the inventory, so the gate needs a read; a host reporting no version never matches. The EPEL repository itself stays the [`repo_epel`](repo_epel.md) role's job, as upstream's README says |
| D7 | `pip_executable`'s Jinja default (`pip3 if pip_package.startswith('python3') else pip`) is the `derive_executable` helper, consulted when the field is empty; the empty `version` and `pip_extra_args` reproduce the tasks' `default(omit)` | a role variable has to be a value, not a template; `pip_extra_args` is a variable the task reads that `defaults/main.yml` never defines, so it is migrated as an empty default rather than dropped |
| D8 | The `argparse` pip install is kept verbatim, and nothing removes the PEP 668 `EXTERNALLY-MANAGED` marker | every Python 3 interpreter has `argparse` in its standard library, but it is a task of the role and dropping it would silently change what lands in site-packages. Live-verified caveat: `pip freeze` — the `PipPackages` fact's source — does not report the backport even once installed, so this request reports *changed* on every pass. Upstream has no marker task either, so on a PEP 668 host the pip requests fail exactly as the play would; `pip_extra_args` (`--break-system-packages`) or `pip_executable` (a virtualenv's pip) are the levers |
| D9 | `curator.yml` is rendered from the role's own template text with Ansible's whitespace settings and a role-local `to_yaml` filter (PyYAML's flow-style dump) | reemote ships no Ansible filters: `_render.jinja2_environment()` supplies `trim_blocks`/`keep_trailing_newline`/`StrictUndefined` and each role registers what it needs (the `kubernetes` precedent). The result is byte-identical to what `copy: content=` wrote, verified against ansible-core's `Templar`; a custom `yaml` is rendered the same way, on an environment that defines `to_yaml` and nothing else |

## 9. Scoped out

* **Alpine.** The upstream role has no apk task, no `vars/Alpine.yml` and no
  Alpine platform in `meta/main.yml`, and its CI converges `rockylinux9`,
  `ubuntu2404` and `debian12` — so an Alpine host is skipped by the guard rather
  than mapped onto a package manager the role never named.
* **The EPEL repository itself.** `enablerepo: epel` is carried; installing the
  repo package is the [`repo_epel`](repo_epel.md) role's job, as upstream's README
  says — the role does not bundle it, though
  `examples/roles/elasticsearch_curator.py` composes it ahead of itself on
  RHEL-family hosts.
* **`become_user` per task.** The run-as account is the inventory's
  `privilege.sudo_user` for the whole deploy (D1); the role has no task that
  elevated to a *different* user, so nothing needs a per-request owner.
* **A venv-managed Curator.** Not an upstream option — the role drives whatever
  `executable` says. Pointing `pip_executable` at a virtualenv's pip installs
  there, but the cron job's `/usr/local/bin/curator` stays the role's default and
  is the caller's to change.

--->
