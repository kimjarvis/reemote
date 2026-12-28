# caddy — Caddy web server role

Installs and runs the Caddy HTTP/2 web server from its GitHub release archives.

Adapted from Ansible role: [`caddy-ansible`](https://github.com/mholt/caddy-ansible)

Supported OSs: Ubuntu, RedHat

<!---
| Waves | 3 fresh + one per `setcap` read (Ubuntu) — arch fact, systemd-version + version probes + config `FileExists` (+ releases/checksum `control` fetches when resolving `latest`/downloading), request wave + checkpoint, two handlers, `getcap`/`setcap` |
| Outputs | none — the deploy returns `None` |
| Extra deps | **`reemote[templates]`** (jinja2 renders `caddy.service`; D11) |
| Offline test | [`tests/roles/test_caddy.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_caddy.py) |
| Factory | plain (non-`async`) — the runner calls `caddy(v)`; the control-side fetches ride the `files._fetch_url_bytes` seam the node_exporter tests stub |

`caddy` installs [Caddy](https://caddyserver.com), a Go-based HTTP/2 web server,
on Ubuntu and RedHat hosts **from the GitHub release archives**: the release
tarball fetched control-side, checksum-pinned by its `sha512` and unpacked under
`caddy_home`, the binary installed to `/usr/local/bin`, the service account, the
`/etc/caddy` and log directories and a `Caddyfile`, a rendered `caddy.service`
unit, the optional `cap_net_bind_service` file capability, the running/enabled
unit and the role's **two** handlers (`Restart caddy` and `Reload caddy`).

The custom-build branch (a non-empty `caddy_packages`, downloaded from
`caddyserver.com/api/download`) is **out of scope** — it is the upstream role's
own non-default path, and `CaddyVars` rejects it (D1).

Like `node_exporter`, this body carries **all four barrier types** and is where
the role stops being a request list and starts being a program that reads: an
`act` version probe that gates the download half, `control` fetches that resolve
`latest` and the checksum pin, a `fact(FileExists)` that honours
`caddy_config_update`, and a `checkpoint` that fans out to two distinct handlers.
The one genuinely new gap the migration hit — `community.general.capabilities` —
is worked around with an `act(Shell)` `getcap`/`setcap` pair (D6).

## 1. What it is, and where it came from

| Ansible task | reemote stage | Status |
| --- | --- | --- |
| `assert: caddy_packages == []` (`when: version != ''`) | `CaddyVars._github_only` model validator rejects non-empty `packages` | deviation (D1) |
| `assert: service_mgr == systemd` (preflight) | the `("Ubuntu", "RedHat")` family guard (both carry systemd) | deviation |
| `command: systemctl --version` + `set_fact: caddy_systemd_version` | `yield act(Shell, "systemctl --version")` + `parse_systemd_version` | barrier (D11) |
| `get_url: .../refs/tags` → `caddy_home/releases.txt`, `stat`, `copy: features.txt` | dropped — the version/checksum are read control-side every pass | deviation (D2) |
| `uri: .../releases/latest` + `set_fact` (github-url.yml, `when: version == ''`) | `yield control(files.fetch_url, LATEST_RELEASE_API_URL)` + `parse_release_tag` | deviation (D9) |
| `set_fact: caddy_url` / `caddy_checksum_url` | `download_url` / `checksum_url` (local names) | deviation |
| `get_url: caddy.tar.gz` + `unarchive: .../caddy.tar.gz creates=caddy_home/caddy` + `copy: caddy remote_src` | `files.unarchive(src=url, dest=home, creates, checksum="sha512:…")` then `files.copy(..., mode="0755", overwrite=True)` (`COPY_NAME`, a notifier) | deviation (D3, D4, D5) |
| `user: name={{ caddy_user }} system: true createhome: true home={{ caddy_home }}` | `server.user(user=hv.user, system=True, create_home=True, home=hv.home, sudo=True)` | covered |
| `file: state=directory owner mode` (conf/certs `0770`, log `0775`) | three `files.directory(user=hv.user, group=hv.user, mode=…)` | covered |
| `stat: caddy_config` + `copy: content=caddy_config when: caddy_config_update or not exists` + `notify` | `yield fact(FileExists, path=config_path)` gate → `files.install(content, …, mode="0640")` (`CONFIG_NAME`, a notifier) | barrier (D8) |
| `template: caddy.service … notify` | control-side `render_unit(hv, systemd_version)` → `files.install(content, dest=unit_path, mode="0644")` (`UNIT_NAME`, a notifier) | deviation (D11) |
| `community.general.capabilities: cap_net_bind_service+eip` | `act(Shell, "getcap …")` then, only when absent, `act(Shell, "setcap cap_net_bind_service+eip …", sudo=True)` | **gap workaround** (D6) |
| `packages-apt.yml` (cache refresh + `libcap2-bin`) | `apt.update(cache_valid_time=43200)` + `apt.packages(("libcap2-bin",))` | covered (D7) |
| `packages-dnf.yml` (empty upstream) | `dnf.packages(("libcap",))` so `setcap` has a binary source on RHEL | deviation (D7) |
| `handlers/main.yml`: `Restart caddy` (`daemon_reload: true, state: restarted`) | `changed_hosts(report, (COPY_NAME, UNIT_NAME))` → `service_handler(…, action="restarted", daemon_reload=True, name=RESTART_HANDLER)` | barrier + recipe (D8) |
| `handlers/main.yml`: `Reload caddy` (`state: reloaded`) | `changed_hosts(report, (CONFIG_NAME,))` → `service_handler(…, action="reloaded", name=RELOAD_HANDLER)` | barrier + recipe (D8) |
| `meta: flush_handlers` then `systemd: name=caddy state=started enabled=true` | folded: the last configure-wave `systemd.service(running=True, enabled=True, daemon_reload=True)` request, then the handler flush | deviation (D8) |

One **genuine library gap** surfaced: reemote ships no file-capability operation
(the `community.general.capabilities` module). It is worked around in-stream with
the `getcap`/`setcap` `act` pair rather than dropped, and a tracking issue is
filed for a first-class operation.

## 2. Install

```bash
pip install "reemote[templates]"     # or: uv add "reemote[templates]"
```

`jinja2` is the only extra. The base library imports neither `jinja2` nor
`pyyaml` — they enter through `reemote/roles/_render.py`, and `caddy` imports
that module *inside* `render_unit`, so `import reemote.roles` stays clean without
the extra and a missing `jinja2` surfaces at render time.

SSH access to each target-family host with passwordless sudo (or a `privilege`
section): every request carries `sudo=True`, because reemote has no play-level
`become`. The tarball and the two `act`/`control` reads need outbound HTTPS from
the **controller** to `api.github.com` and `github.com`; the host downloads
nothing (D4).

--->

::: reemote.roles.caddy
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - caddy

**Variables:**

| Field | Type | Default | Upstream name |
| --- | --- | --- | --- |
| `version` | `str` | `""` — empty means `latest`, resolved through the releases API (D3) | `caddy_version` |
| `user` | `str` | `www-data` — the service account and primary group | `caddy_user` |
| `home` | `str` | `/home/caddy` — account home and tarball extract dir | `caddy_home` |
| `bin_dir` | `str` | `/usr/local/bin` — the binary is installed at `<bin_dir>/caddy` | `caddy_bin_dir` |
| `conf_dir` | `str` | `/etc/caddy` | `caddy_conf_dir` |
| `conf_filename` | `str` | `Caddyfile` | `caddy_conf_filename` |
| `certs_dir` | `str` | `/etc/ssl/caddy` | `caddy_certs_dir` |
| `log_dir` | `str` | `/var/log/caddy` | `caddy_log_dir` |
| `config` | `str` | the `http://localhost:2020` two-line default | `caddy_config` |
| `config_update` | `bool` | `true` — when false, an existing `Caddyfile` is left alone | `caddy_config_update` |
| `service_name` | `str` | `caddy.service` | `caddy_service_name` |
| `os` | `str` | `linux` — the platform token in the archive name | `caddy_os` |
| `setcap` | `bool` | `true` — manage `cap_net_bind_service` (D6/D7) | `caddy_setcap` |
| `additional_args` | `str` | `""` — extra flags on `ExecStart` | `caddy_additional_args` |
| `systemd_network_dependency` | `bool` | `true` | `caddy_systemd_network_dependency` |
| `systemd_capabilities` | `str` | `CAP_NET_BIND_SERVICE` | `caddy_systemd_capabilities` |
| `systemd_capabilities_enabled` | `bool` | `true` | `caddy_systemd_capabilities_enabled` |
| `systemd_nproc_limit` | `int` | `0` — emit `LimitNPROC` only when greater than 0 | `caddy_systemd_nproc_limit` |
| `systemd_private_devices` | `str` | `true` | `caddy_systemd_private_devices` |
| `systemd_private_tmp` | `str` | `true` | `caddy_systemd_private_tmp` |
| `systemd_protect_home` | `str` | `false` | `caddy_systemd_protect_home` |
| `systemd_protect_system` | `str` | `full` | `caddy_systemd_protect_system` |
| `systemd_restart` | `str` | `on-failure` — the unit's `Restart=` policy | `caddy_systemd_restart` |
| `systemd_restart_startlimitburst` | `str` | `5` | `caddy_systemd_restart_startlimitburst` |
| `systemd_restart_startlimitinterval` | `str` | `86400` | `caddy_systemd_restart_startlimitinterval` |
| `environment_files` | `tuple[str, …]` | `()` — extra `EnvironmentFile=` lines | `caddy_environment_files` |
| `environment_variables` | `tuple[EnvironmentVariable, …]` | `()` — extra `Environment=` lines (D11) | `caddy_environment_variables` |
| `packages` | `tuple[str, …]` | `()` — **must** stay empty; non-empty is rejected (D1) | `caddy_packages` |
| `update` | `bool` | `true` — **inert** (the host cache is dropped, D2) | `caddy_update` |
| `url_base` | `str` | `https://caddyserver.com/api/download` — **inert** (D1) | `caddy_url_base` |
| `github_token` | `str` | `""` — **inert** (no header channel, D10) | `caddy_github_token` |
| `download_timeout` | `int` | `300` — **inert** (D10) | `caddy_download_timeout` |
| `log_file` | `str` | `stdout` — **inert** (D10) | `caddy_log_file` |

<!---

Precedence is `model defaults < inventory role mapping < overrides`. Sequences
are `tuple`, never `list`: the model is frozen and hashable, and a value that
reaches `op()` must hash. The inert knobs (`update`, `url_base`,
`github_token`, `download_timeout`, `log_file`) are carried so an existing
inventory still binds; the offline suite pins that they change no request.

## 5. Run it

The role is library code; `examples/roles/caddy.py` is the runnable artifact — a
standalone program with its own `main()`, no shared runner. It loads and
validates `inventory.json`, resolves the role's variables, builds the deploy from
the `caddy` factory and drives it with `run_waves` — a `dry=True` preview, the
apply, then the converged rerun — printing the wave tree each time, and finishes
with an undo pass in a `finally`:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import CaddyVars, caddy

CADDY_OVERRIDES = {
    "version": "2.8.4",
    "service_name": "reemote-caddy-demo.service",
    "conf_dir": "/etc/reemote-caddy-demo",
}

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(CaddyVars, "caddy", inventory, overrides=CADDY_OVERRIDES)
    deploy = caddy(vars_set)                                    # plain factory
    report, _hosts = await run_waves(inventory, deploy, dry=True)
    print(report.tree())                                        # parks at the arch barrier
    report, _hosts = await run_waves(inventory, deploy)
    print(report.tree())                                        # install + both handlers
    report, _hosts = await run_waves(inventory, deploy)
    print(report.tree())                                        # convergence
```

From the repository root:

```bash
uv run python examples/roles/caddy.py
```

**Run the program twice.** The second pass must report no change: the version
probe answers the installed release, so the download pair is skipped and the
checksum file is never fetched; every directory, the `Caddyfile` and the unit
read back as written; neither handler is queued; and `getcap` now names the
capability, so `setcap` never runs again. That is the migration's idempotence
claim, and the offline suite asserts it on both families.

## 6. What it does

One deploy; the wave count is host-dependent:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `fact(server.Arch)` | the `vars/main.yml` `go_arch_map` read that names the tarball |
| 0′ | `act(Shell, "systemctl --version")` | preflight — picks the `>= 230` vs `< 230` unit-template branch (D11) |
| 0″ | *(only when `version == ""`)* `control(files.fetch_url, LATEST_RELEASE_API_URL)` | resolve `latest` (github-url.yml) |
| 0‴ | `act(Shell, "{bin} version")` | the update probe (D3) — gates the whole download half |
| 0⁗ | `fact(FileExists, config_path)` | the `caddy_config_update or not exists` gate (D8) |
| 0⁖ | *(only when downloading)* `control(files.fetch_url, CHECKSUMS_URL)` | the `sha512` pin, fetched before the tarball (D4) |
| 1 | `prerequisites` (Ubuntu `apt.update` + `apt.packages`, RedHat `dnf.packages`; only when `setcap`), `server.user`, then `files.unarchive` + `files.copy` (`COPY_NAME`) when downloading, then three `files.directory`, `files.install` (`CONFIG_NAME`, when permitted), `files.install` (`UNIT_NAME`), `systemd.service(running=True, enabled=True, daemon_reload=True)`, then `checkpoint("configure done")` | the task list in order; the checkpoint closes the wave holding all three notifying requests |
| 2 | `service_handler(changed_hosts(report, RESTART_NOTIFYING), action="restarted", daemon_reload=True)`, then `service_handler(changed_hosts(report, RELOAD_NOTIFYING), action="reloaded")` — each a request only on its notified hosts | the two handlers (D8) |
| 3 | `act(Shell, "getcap {bin}")`, then `act(Shell, "setcap cap_net_bind_service+eip {bin}", sudo=True)` only when the capability is absent (only when `setcap`) | the capabilities workaround (D6) |

Four rules are load-bearing:

* **The probe carries the download half's idempotence** (D3): the tarball
  extraction has no content read-back, so the pair is gated by
  `if version not in probe["stdout"]`, not by an operation's convergence.
* **The checkpoint immediately follows the notifying requests** (rule 4), and a
  single report fans out to **two** `changed_hosts` sets —
  `RESTART_NOTIFYING = (COPY_NAME, UNIT_NAME)` and
  `RELOAD_NOTIFYING = (CONFIG_NAME,)` — so a drifted `Caddyfile` reloads without
  restarting, while a new unit or binary restarts (D8).
* **`setcap`/`getcap` are `act` barriers after the handlers**, not requests in
  the change wave (rule 4 forbids interleaving them), and the final
  `systemd.service` already carries the state-gated `daemon_reload` (D6, D8).
* **An off-target family returns before the first `yield`** — no requests, no
  barriers, no log lines (the preflight `assert: service_mgr == systemd` is a
  guard, not a dispatch).

## 7. Transcript

Captured from `tests/roles/test_caddy.py`'s harness against the simulated
Ubuntu host (`version` pinned, so no releases lookup) plus an Alpine host the
role never touches. The fetches are stubbed at the control-side seam; the
simulation starts no daemon. Fresh host, first pass (elided bodies marked `…`):

```text
(root)
  wave 0
    barrier: Arch → x86_64
  wave 1
    barrier: Get the systemd version. → {'exit_status': 0, 'stdout': 'systemd 255 (255.4-1ubuntu8)\n…'}
  wave 2
    barrier: Check the current Caddy version. → {'exit_status': 127, 'stdout': '', 'stderr': 'command not found'}
  wave 3
    barrier: <FileExists /etc/caddy/Caddyfile> → False
  wave 4
    barrier: fetch_url → "<sha512>  caddy_2.8.4_linux_amd64.tar.gz…"
  wave 5
    ubuntu: Update the apt cache. [changed: …]
    ubuntu: Install libcap2-bin (setcap prerequisite). [changed: …]
    ubuntu: Create the Caddy service account. [changed: user www-data absent, will create]
    ubuntu: Download and unarchive the Caddy release. [changed: will extract …/caddy_2.8.4_linux_amd64.tar.gz into /home/caddy]
    ubuntu: Copy Caddy binary into place. [changed: will copy /home/caddy/caddy to /usr/local/bin/caddy]
    ubuntu: Ensure /etc/caddy exists. [changed: …]
    ubuntu: Ensure /etc/ssl/caddy exists. [changed: …]
    ubuntu: Ensure /var/log/caddy exists. [changed: …]
    ubuntu: Create Caddy configuration. [changed: content /etc/caddy/Caddyfile is absent, will install]
    ubuntu: Template Caddy systemd unit. [changed: content /etc/systemd/system/caddy.service is absent, will install]
    ubuntu: Ensure Caddy is running and enabled at boot. [changed: daemon-reload; will start; will enable]
    barrier: configure done → hosts notified
  wave 6
    ubuntu: Restart Caddy (handler) [changed: will restart]
    ubuntu: Reload Caddy (handler) [changed: will reload]
  wave 7
    barrier: Read Caddy capabilities. → {'stdout': ''}
  wave 8
    barrier: Grant Caddy the net-bind capability. → {'exit_status': 0, 'stdout': ''}
```

The rerun: the probe answers the installed version, the download pair and the
checksum fetch are absent, nothing is notified, and `getcap` names the
capability so `setcap` never runs.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | The `caddy_packages`-non-empty custom-build branch is scoped out; a non-empty `packages` is rejected at resolve time | the migration implements the role's default GitHub path; silently downloading the wrong artefact is worse than a fail-fast |
| D2 | The `releases.txt` / `version.txt` / `features.txt` host cache under `caddy_home` is dropped; `caddy_update` becomes inert | the version and checksum are read control-side every pass, so no state file is left on the host |
| D3 | The download gate is an `act(Shell, "caddy version")` probe, not the cache files' changed-state | a missing binary is exit 127 with empty stdout — data, the role's `failed_when: false` reading — and the probe carries idempotence an extraction cannot |
| D4 | The tarball is fetched **control-side** by `files.unarchive` (spooled to a URL-derived `/tmp` path), and `checksum=` carries a `sha512:<hex>` parsed from a control-side fetch of the checksums file | reemote URL operations fetch on the controller; the `sha512:<url>` form has no reemote equivalent, so the digest is fetched and parsed separately |
| D5 | `unarchive`'s `mode: 0644 owner: caddy_user` is not carried over; the binary's `0755` comes from the `files.copy` | `files.unarchive`'s `mode` is a recursive `chmod -R` of `dest` (`caddy_home`) |
| D6 | `community.general.capabilities` becomes an idempotent `act` pair (`getcap`, then `setcap` only when absent), run **after** the handlers | reemote ships no file-capability operation (the one new gap); the unit's `AmbientCapabilities=` already grants the binding, so the reordering is not a start-up regression |
| D7 | RedHat installs `libcap` (upstream `packages-dnf.yml` is empty) | otherwise a setcap-enabled RHEL host has no `setcap` binary for D6 to call |
| D8 | Two handlers keep distinct notification sets (restart on binary+unit, reload on config), and the post-`flush_handlers` start+enable folds into the change wave's `systemd.service` | the checkpoint is one report; `changed_hosts` selects each handler's hosts from it; the model (`node_exporter`) proves the folded service request converges |
| D9 | The releases-API and checksums-file fetches carry no `retries: 3` | an unreachable endpoint raises `OSError` out of the deploy rather than retrying |
| D10 | `caddy_github_token`, `caddy_download_timeout` and `caddy_log_file` are inert | `files.fetch_url` exposes no header or timeout channel, and the log file names no task on the GitHub path |
| D11 | The unit is real Jinja2 (`reemote[templates]`); the Ansible-only `\| int` filter on `caddy_systemd_version` is dropped (parsed to `int` in the body) and `ansible_managed` is a frozen static banner | a timestamped banner would re-render (and re-notify the restart handler) on every run of unchanged inputs |

## 9. Scoped out

* **The custom-build path** (`caddy_packages` non-empty, `caddyserver.com/api/download`,
  the per-feature `p=` query): D1.
* **Non-systemd init and non-target families**: the preflight asserts systemd;
  the family guard keeps Ubuntu and RedHat only.
* **The `caddy_github_token` header** (D10) and the **retries loop** (D9).
* **A first-class capabilities operation.** Until it exists, D6's `act` pair is
  the mapping; the tracking issue records the gap.
* **The `molecule/` suite.** Replaced by the offline test, which pins both
  families, the two-handler fan-out, the config-update gate, the checksum pin,
  the setcap workaround and the vars validation.

--->
