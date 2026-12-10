# datadog — Datadog Agent role

Installs and configures the Datadog Agent.

Adapted from Ansible role: [`datadog.datadog`](https://github.com/DataDog/ansible-datadog)

Supported OSs: Ubuntu, RedHat

<!---
| Waves | up to 10 (fewer once converged; the conditional FindFiles barrier and handler wave disappear) |
| Outputs | none — the deploy returns `None` |
| Extra deps | `reemote[templates]` (PyYAML renders the four YAML templates) |
| Offline test | [`tests/roles/test_datadog.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_datadog.py) |
| Factory | **`async def`** — the first in the corpus; the runner must `await datadog(v)` |

`datadog` installs and configures the Datadog Agent on Ubuntu and RedHat hosts:
the signing keys and repository (the apt keyring plus `apt.repo` on Ubuntu, the
rpm keyring plus `dnf.repo` on RedHat), the agent package (`apt.packages` or
`dnf.packages`), `/etc/datadog-agent`
configuration, check configs under `conf.d`, custom Python checks under
`checks.d`, the `install_info` stamp, the systemd units, and the role's two
restart handlers. There is no Alpine path upstream, so an off-family host is
skipped whole by the family guard.

It is a **library role**, not a script: one async factory that fetches the nine
signing keys (five apt, four rpm) control-side and returns a resumable deploy, so
a program composes
it with `yield from scoped("datadog", await datadog(v))(host)` and a run is one
`run_waves` pass.

## 1. What it is, and where it came from

The role's task files map onto reemote operations and barriers:

| Ansible task file | reemote stage | Status |
| --- | --- | --- |
| `main.yml` pre-tasks (`__pycache__`, `remove-legacy-installer.yml`) | `pre_cleanup` (gated on AptPackages/DnfPackages + SystemdUnitFiles facts) | covered |
| `pkg-debian.yml` bootstrap (apt-transport-https, gnupg) | `bootstrap` (Ubuntu only; `pkg-redhat.yml` has no dependency task) | covered |
| `pkg-debian.yml` keys + repo (5× `_apt-key-import.yml`, 6× legacy `apt_repository`, 2× agent repo) | `repository` (gpg.import_key dest=, apt.repo) | covered |
| `pkg-redhat.yml` keys + repo (4× `rpm_key`, 3× legacy `yum_repository`, 1× agent repo) | `repository` (dnf.key keyid=, dnf.repo) | covered |
| `pkg-debian.yml` agent install (pinned or latest) + signing-keys | `agent` (apt.packages) | covered |
| `pkg-redhat/install-{latest,pinned}.yml` agent install (`disablerepo: appstream`) | `agent` (dnf.packages) | covered |
| `_agent-linux-macos-shared.yml` + `agent-linux.yml` config | `configure` (files.install, files.directory, server.user, systemd.service) | covered |
| `agent-linux.yml` conf.d cleanup (3 loops) | `cleanup_conf_d` (gated on FindFiles fact) | covered |
| `handlers/main.yml` (restart agent, restart sysprobe) | two `restart_handler` channels, checkpoint-union | covered |

Five genuine library gaps were proven during the original migration. All five
are closed: #11 (additive multi-key import), #12 (elevated read-back of 0640
files), #13 (non-idempotent `latest`), #14 (`apt.repo` had no `update_cache`),
#15 (`apt.repo` removal was file-scoped with no source provenance).

## 2. Install

```bash
pip install "reemote[templates]"    # or: uv add "reemote[templates]"
```

The `templates` extra pulls PyYAML, which the four YAML renderers need. The
control machine needs outbound HTTPS to `s3.amazonaws.com` (the signing keys);
the target needs egress to its own repository host -- `apt.datadoghq.com` on
Ubuntu, `yum.datadoghq.com` on RedHat.

SSH access to each Ubuntu or RedHat host with passwordless sudo: every request
carries `sudo=True`.

## 3. Variables

`DatadogVars` is a frozen pydantic model whose fields carry bare names; the role
name passed to `resolve_vars` binds the entry's `datadog` role mapping.

--->

::: reemote.roles.datadog
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - datadog

**Variables:**

| Field | Type | Default | Ansible name |
| --- | --- | --- | --- |
| `api_key` | `str` | `""` | `datadog_api_key` |
| `site` | `str` | `""` | `datadog_site` |
| `url` | `str` | `""` | `datadog_url` |
| `infrastructure_mode` | `str` | `""` | `datadog_infrastructure_mode` |
| `remote_updates` | `bool` | `true` | `datadog_remote_updates` |
| `config` | `dict` | `{}` | `datadog_config` |
| `checks` | `dict` | `{}` | `datadog_checks` |
| `custom_checks` | `dict[str, str]` | `{}` | `datadog_custom_checks` |
| `additional_checks` | `tuple[str, ...]` | `()` | `datadog_additional_checks` |
| `disable_untracked_checks` | `bool` | `false` | `datadog_disable_untracked_checks` |
| `disable_default_checks` | `bool` | `false` | `datadog_disable_default_checks` |
| `disable_example_checks` | `bool` | `false` | `datadog_disable_example_checks` |
| `manage_config` | `bool` | `true` | `datadog_manage_config` |
| `enabled` | `bool` | `true` | `datadog_enabled` |
| `skip_running_check` | `bool` | `false` | `datadog_skip_running_check` |
| `user` | `str` | `"dd-agent"` | `datadog_user` |
| `group` | `str` | `"dd-agent"` | `datadog_group` |
| `additional_groups` | `dict` | `{}` | `datadog_additional_groups` |
| `agent_major_version` | `str` | `""` | `datadog_agent_major_version` |
| `agent_version` | `str` | `""` | `datadog_agent_version` |
| `agent_flavor` | `str` | `"datadog-agent"` | `datadog_agent_flavor` |
| `agent_allow_downgrade` | `bool` | `false` | `datadog_agent_allow_downgrade` |
| `apt_repo` | `str` | `""` | `datadog_apt_repo` |
| `apt_cache_valid_time` | `int` | `3600` | `datadog_apt_cache_valid_time` |

<!---

Six further variables are unprefixed top-level inventory keys upstream, not
`datadog` role variables, and are read raw from `host.extra`, preserving the
existing inventory contract:

| Inventory key | Type | Default |
| --- | --- | --- |
| `system_probe_config` | `dict` | `{}` |
| `network_config` | `dict` | `{}` |
| `service_monitoring_config` | `dict` | `{}` |
| `runtime_security_config` | `dict` | `{}` (absent by default) |
| `system_probe_other_config` | `dict` | `{}` |
| `compliance_config` | `dict` | `{}` (absent by default) |

## 5. Run it

The role is library code; `examples/roles/datadog.py` is the runnable artifact —
a standalone program with its own `main()`. It loads and validates
`inventory.json`, resolves the role's variables (call-site `overrides` below),
**awaits** the async factory
(which fetches the nine signing keys), and drives the deploy with `run_waves`:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import DatadogVars, datadog

DATADOG_API_KEY = os.environ.get("DATADOG_API_KEY", "")
DATADOG_OVERRIDES = (
    {"api_key": DATADOG_API_KEY}
    if DATADOG_API_KEY
    else {"manage_config": False, "enabled": False}
)

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(DatadogVars, "datadog", inventory, overrides=DATADOG_OVERRIDES)
    deploy = await datadog(vars_set)            # async factory
    report, _hosts = await run_waves(inventory, deploy, dry=True)
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/datadog.py
```

**Prerequisite: an API key, or the install-only path.** The shipped
`inventory.json` carries no `datadog` role mapping, and the role fails on a
missing key while `manage_config` is true (the default, and the Ansible role's
own `sanitize-checks` gate). Instead of stopping there, the example takes the key
from the environment and otherwise runs the role's install-only path —
`manage_config: False` plus `enabled: False`. With no key set the run still
converges: the repository and agent package are managed, all agent units are
left stopped and disabled, and no config, check or `conf.d` request is emitted.
Supplying a key manages configuration and starts the agent:

```bash
DATADOG_API_KEY=your_key uv run python examples/roles/datadog.py
```

**The async factory's IO runs even under `dry`** (§6.3): nine key downloads
(five apt, four rpm) happen for a preview. This is the one role where `--dry`
touches the network.

## 6. What it does

One deploy, up to ten waves — one per barrier, then the requests between them:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `fact(AptPackages)` (Ubuntu) / `fact(DnfPackages)` (RedHat) | the installed-package list the pre-cleanup gate reads |
| 1 | `fact(SystemdUnitFiles)` | the unit list the legacy-installer cleanup needs |
| 2 | `pre_cleanup` + `bootstrap` + `repository` + `agent` | four stages, no barrier between them |
| 3 | `fact(SystemdUnitFiles)` | post-install unit list for the configure plan |
| 4 | `fact(SystemdServiceState, "datadog-agent-exp.service")` | the experimental agent's state |
| 5 | `configure` → `checkpoint("configure done")` | config files, checks, units |
| 6 | `fact(FindFiles, CONF_D, ...)` | conditional: only when manage_config and a disable flag |
| 7 | `cleanup_conf_d` → `checkpoint("conf.d cleanup done")` | the untracked/default/example sweep |
| 8 | two `restart_handler` channels | gated on the checkpoint union |

Two checkpoints, unioned in the body — the same shape as php (§18.6). The
notification split: requests whose name is in `PROBE_NOTIFY_NAMES` on a
`before_7180` host notify `datadog-agent-sysprobe`; everything else notifies
`datadog-agent`.

## 7. Transcript

From `tests/roles/test_datadog.py`, against the simulated Ubuntu and RedHat
hosts (and a skipped Alpine host). The tree
is too large to reproduce in full here; run the test suite to see it. The
converged second pass reports no change and queues no handler on both families.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | A host outside the `"Ubuntu"`/`"RedHat"` families emits **nothing at all** | the family guard is the body's opening `if`, not a `when=` on each request; there is no Alpine or SUSE install path |
| D2 | The nine signing keys (five apt, four rpm) are fetched **control-side** (`files.fetch_url`) | the role fetches host-side into a tempdir; reemote's URL operations are control-side by design; the VarsSet carries no OS family, so both sets are always fetched to keep one delivery mechanism and equal wave counts |
| D3 | `CURRENT` is fingerprint-pinned (apt) / short-id-pinned (rpm) | the role leaves the apt one unpinned; pinning makes a rotation a one-line constant update |
| D4 | `install_info` stamps `tool: reemote` | the role stamps `tool: ansible`; lying about the installer defeats the file's purpose |
| D5 | `datadog_apt_repo` / `datadog_yum_repo` (custom repositories) are **rejected** | the apt block's stat/slurp/compare needs a per-host remote content read this module does not carry; the yum one is scoped out to match |
| D6 | `datadog_yum_gpgkey` / `datadog_zypper_gpgkey` are **rejected** | removed from the role upstream |
| D7 | The `conf.d` sweep runs after the whole configure stage | the two never touch the same file, so the order is immaterial |
| D8 | The six probe-config variables stay top-level inventory keys read raw from `host.extra` | they are unprefixed upstream, and moving them into the `datadog` role mapping would break every existing inventory |
| D9 | `failed_when: false` tolerance becomes preconditions on gathered facts | reemote is fail-fast; on either family the removals are no-ops when the legacy installer is absent |
| D10 | **`async def` factory** — `--dry` touches the network | the nine URLs are inventory-wide constants (§16.3); the IO is unconditional |
| D11 | The RedHat `dnf.repo` baseurl uses `$basearch` and the section id equals the file basename | upstream builds the url from the architecture fact; keying on dnf's own `$basearch` drops an architecture barrier, and `dnf.repo` couples `src` to the `/etc/yum.repos.d/<src>.repo` basename |
| D12 | The pre-6.36 `DATADOG_RPM_KEY_E09422B3` key is **not** imported | the role only pulls it for an `agent_datadog_minor < 36` install, which the demo fleet (EL9/EL10, Agent 7) never hits |
| D13 | The 8.1 `repo_gpgcheck` carve-out is not modeled | the demo fleet is EL9/EL10, so repository metadata checking stays always-on |
| D14 | `dnf.packages` omits upstream's `update_cache: true` on the agent install | `dnf.packages(update_cache=True)` is stateless (always emits a makecache and reports a change), which would break the role's two-pass convergence; the `dnf.repo` write makes the metadata available to dnf's on-demand refresh (the elasticsearch precedent) |
| D15 | the RedHat `dnf.repo` `gpgkey` names **exactly the four keys this role imports** (`CURRENT`/`B01082D3`/`FD4BF915`/`4F09D16B`), not upstream's repo-file list | upstream's `gpgkey` swaps `4F09D16B` for the pre-6.36 `E09422B3` key it only pulls conditionally (D12); naming what is actually imported keeps the repo's `gpgkey` and the rpm keyring in agreement |
| D16 | upstream's post-repo `dnf clean metadata` and `dnf -y makecache --enablerepo=datadog` are **not** emitted | both are gated on the repository task's own `changed` flag, which reemote cannot read same-deploy without tripping the determinism guard, and an unconditional stateless emit breaks two-pass convergence; the `dnf.repo` write lets dnf refresh the metadata on demand (the D14 rationale) |

## 9. Scoped out

* **Alpine and SUSE families.** `pkg-redhat.yml` (RHEL/CentOS/Rocky/AlmaLinux)
  and `pkg-debian.yml` (Debian/Ubuntu) are both migrated; there is no Alpine
  path upstream (`os-check.yml` excludes it) and no SUSE/zypper branch here, so a
  host in either family is skipped silently by the family guard.
* **`datadog_apt_repo` / `datadog_yum_repo`** (custom repositories). See D5.
* **Windows / macOS agents.** Entirely different task files.
* **The experimental agent installer** (`datadog-installer`). Only its legacy
  removal is covered; installing it is out of scope.
* **Agent downgrade.** `agent_allow_downgrade` is carried as a variable and
  forwarded to `apt.packages`/`dnf.packages`, but the role does not orchestrate a
  downgrade sequence (stop agent, downgrade, restart).

--->
