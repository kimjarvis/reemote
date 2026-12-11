# step_ca — Smallstep certificate authority role

Installs and runs a `step-ca` Smallstep certificate authority server.

Adapted from Ansible role: [`maxhoesel.smallstep.step_ca`](https://github.com/maxhoesel-ansible/ansible-collection-smallstep)

Supported OSs: Ubuntu, RedHat

<!---
| Waves | 4 fresh / 3 converged (5 fresh / 4 converged when `version: "latest"` resolves) — `control` fetches, one request wave + `checkpoint`, handler wave |
| Outputs | `StepCaOutputs(version=…)` — the concrete resolved release, `None` on a skipped host |
| Extra deps | none — the systemd unit is rendered inside the `step_ca` operation module, so the role never imports Jinja2/PyYAML and needs no `reemote[templates]` |
| Offline test | [`tests/roles/test_step_ca.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_step_ca.py) |
| Factory | plain (non-`async`) — the three control-side fetches (the releases API behind `latest`, the two `checksums.txt` files) ride `control` barriers, and the `step_ca` operations self-probe their own state, so the body needs no `act`/`fact` barrier of its own |

`step_ca` runs a [Smallstep](https://smallstep.com) certificate authority on
Ubuntu and RedHat hosts: it installs the download prerequisites, creates the
`step` service account, fetches a `step`/`step-ca` release verified against each
repository's published `checksums.txt`, writes the CA password file, reconciles
the `STEPPATH` directory layout and the `.step` symlink, runs a one-time
`step ca init`, and installs and starts the `step-ca.service` unit — restarting
it through the role's handler when a fresh binary lands.

It is a **library role**, not a script: one factory that returns a resumable
deploy, so a program composes it with
`yield from scoped("step_ca", step_ca(v))(host)` and a run is one `run_waves`
pass. The factory is the whole task list, and `StepCaVars` is
`defaults/main.yml`. Because it wraps the already-complete
:mod:`reemote.modules.step_ca` operations rather than reimplementing them, the
role's only job is the wave ordering, the control-side version/digest
resolution and the handler.

## 1. What it is, and where it came from

The role's `main.yml`/`install.yml`/`init.yml`/`service.yml`/`check.yml` tasks
and its one handler map onto reemote operations and barriers:

| Ansible task | reemote stage | Status |
| --- | --- | --- |
| `include_tasks: check.yml` (assert `step_ca_name`, `step_ca_root_password` set) | `StepCaVars`' required `ca_name`/`root_password` fields — a missing value fails `resolve_vars` before any host is contacted | recipe |
| `apt`/`dnf` install of the download tools | `op(apt.packages if Ubuntu else dnf.packages, packages=("ca-certificates", "curl"), sudo=True)` (the operation `curl`s the archives, so it needs them present) | covered |
| `user`/`group` for `step_ca_user` | `op(step_ca.ensure_user, user=hv.user, group=hv.user, sudo=True)` | covered |
| `uri: api.github.com/…/certificates/releases/latest` with `delegate_to: localhost`, `run_once`, `retries: 3` (only when `version == "latest"`) | `version = yield control(files.fetch_url, CA_RELEASE_API_URL)` + `parse_release_tag` | deviation (D2) |
| `set_fact: step_ca_version` / the download URLs | ordinary locals in the body + `ca_source_url`/`cli_source_url` templates (the operation expands `{version}`) | deviation (D3) |
| *(the collection shipped no digests — its `unarchive` verified nothing)* | `yield control(files.fetch_url, ca_checksums_url(version))` (and the CLI one) + `parse_checksums` derive the two `install_binaries` `sha256` digests | deviation (D3) |
| `unarchive` + version-gated `mv` of the `step`/`step-ca` binaries | `op(step_ca.install_binaries, version=…, cli/ca_source_url, cli/ca_sha256, bin_dir=…, sudo=True)`, named `INSTALL_NAME` — the sole notifier, self-gated on the installed-version facts | deviation (D4) |
| `restorecon` on RedHat (SELinux, version-gated) | *not reproduced* | deviation (D5) |
| `copy`/`template` of the root & intermediate password files + `always` temp cleanup | one `op(files.install, dest=password_file, mode="0400", sudo=True)`; `install_binaries`/`initialize_ca` stage in their own `mktemp` | deviation (D6, D12) |
| `file` tasks for the `STEPPATH` layout | `op(step_ca.ensure_directories, user, group, config_dir, secrets_dir, data_dir, password_file, sudo=True)` | covered |
| the `.step` convenience symlink | `op(files.link, path=f"{path}/.step", target=path, symbolic=True, sudo=True)` | covered |
| `command: step ca init` + `change-pass` + remove `tmp_provisioner` | `op(step_ca.initialize_ca, ca_name, dns_names, address, provisioner_name, password_file, config_path, deployment_type, sudo=True)` — seeds the real provisioner once, guarded by `ca.json` | deviation (D7, D8) |
| `template: step-ca.service.j2` + `systemd: started`/`enabled` | `op(step_ca.configure_service, user, service, unit_path, …, running, enabled, bind_capability, sudo=True)` — the module's hardened render | deviation (D9) |
| `handlers/main.yml`: `systemd: state: restarted` | `changed_hosts(yield checkpoint("configure done"), (INSTALL_NAME,))` → `service_handler(notified, ("step-ca",), action="restarted")` | barrier + recipe |
| the collection's platform support list | the `("Ubuntu", "RedHat")` family guard's early return | deviation (D1) |
| the collection's molecule suite | `tests/roles/test_step_ca.py`, offline | scoped out |

The migration surfaced **no new library gaps**: the `control` barrier carries the
`delegate_to: localhost` fetch and the digest derivation, the `checkpoint` is the
`notify`, and the `step_ca` operations already self-probe (so no `act`/`fact`
barrier was needed).

## 2. Install

```bash
pip install reemote          # or: uv add reemote
```

No `reemote[templates]` — the unit file is rendered by `step_ca.configure_service`
inside the operation module, so the role imports neither Jinja2 nor PyYAML.

Two different network roles. The **controller** reaches `api.github.com` and
`github.com` for the `control` fetches (the releases API behind `latest`, and the
two published `checksums.txt`). The **host** reaches `github.com`'s release
download URLs, because `install_binaries` runs `curl` on the target. SSH access
to each target-family host with passwordless sudo (or a `privilege` section in the
inventory): every request carries `sudo=True`, because reemote has no play-level
`become`.

## 3. Variables

`StepCaVars` is a frozen pydantic model whose fields carry bare names; the role
name passed to `resolve_vars` binds the entry's `step_ca` role mapping.
`ca_name` and `root_password` are **required** (the role's `check.yml` asserted
both), so an inventory that names neither fails at resolution rather than
mid-play — including an off-target host, which `resolve_vars` still validates.

--->

::: reemote.roles.step_ca
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - step_ca

**Variables:**

| Field | Type | Default | Ansible name |
| --- | --- | --- | --- |
| `ca_name` | `str` | **required** — the CA name `step ca init` records | `step_ca_name` |
| `root_password` | `str` | **required** — the passphrase written to the single password file | `step_ca_root_password` |
| `version` | `str` | `latest` — resolved through the certificates releases API (D2/D3) | `step_ca_version` |
| `arch` | `str` | `amd64` — GitHub's spelling (`arm64`, …) | `step_ca_arch` |
| `user` | `str` | `step` — the service account, group and file owner | `step_ca_user` |
| `path` | `str` | `/etc/step-ca` — `STEPPATH`, every derived config/secret/db/cert root | `step_ca_path` |
| `bin_dir` | `str` | `/usr/local/bin` — where the two binaries land | `step_ca_executable` (dir) |
| `dns_names` | `tuple[str, …]` | `("localhost",)` — the SAN set a composing role builds from host facts (D7) | `step_ca_dns` |
| `address` | `str` | `:443` — the CA listen address | `step_ca_address` |
| `provisioner_name` | `str` | `admin` — the initial JWK provisioner `initialize_ca` seeds (D8) | *(was the throwaway `tmp_provisioner`)* |
| `deployment_type` | `str` | `standalone` — one of `standalone`, `linked`, `hosted` | *(fixed `standalone` upstream)* |
| `running` | `bool` | `true` — whether `step-ca.service` should run | `systemd: state: started` |
| `enabled` | `bool` | `true` — whether the unit starts at boot | `systemd: enabled: true` |
| `bind_capability` | `bool` | `false` — grant `CAP_NET_BIND_SERVICE` for a privileged port | *(none; the only unit knob the role exposes)* |
| `ssh` | `bool` | `false` — carried inert; the `--ssh` PKI is scoped out (D10) | `step_ca_ssh` |
| `cli_install` | `bool` | `true` — carried inert; the CLI always ships alongside the CA (D4) | `step_cli_install` |

<!---

Precedence is `model defaults < inventory role mapping < overrides`. Validation
is fail-fast, before any host is contacted: `version` must be a non-empty plain
release name (no `/`, no leading `.`), `arch` a plain architecture name — both
reach a URL and a checksum row; `ca_name` and `root_password` non-empty; `user`
a plain account name; `path`/`bin_dir` absolute (their trailing slash is
stripped); `dns_names` a non-empty tuple of non-empty names; `address`,
`provisioner_name` non-empty; `deployment_type` one of the three policies;
`extra="forbid"` plus `resolve_vars`' binding report a key that names no field.
Outcomes that used to fail mid-play now fail at resolution or at the body's
first barrier: the releases API answering with no usable `tag_name`, or a
`checksums.txt` lacking a well-formed digest row for the wanted archive, raises
`ValueError`; an unreachable fetch raises `OSError` rather than retrying (D2).

## 5. Run it

The role is library code; `examples/roles/step_ca.py` is the runnable
artifact — a standalone program with its own `main()`, no shared runner. It
loads and validates `inventory.json`, resolves the role's variables (with the
required `ca_name`/`root_password` supplied as call-site overrides), builds the
deploy from the `step_ca` factory and drives it with `run_waves` — a `dry=True`
preview, then the apply, then the converged rerun — printing the wave tree each
time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import StepCaVars, step_ca

STEP_CA_OVERRIDES = {
    "ca_name": "Reemote Lab CA",
    "root_password": "change-me-in-your-vault",
    "version": "0.28.2",
    "dns_names": ("ca.example.internal", "localhost"),
}

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text())
    validate_inventory(inventory)
    vars_set = resolve_vars(
        StepCaVars, "step_ca", inventory, overrides=STEP_CA_OVERRIDES
    )
    deploy = step_ca(vars_set)                                 # plain factory
    report, _hosts = await run_waves(inventory, deploy, dry=True)   # parks at the first control fetch
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)             # the real apply
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)             # convergence
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/step_ca.py
```

The example needs no external prerequisite request: unlike `node_exporter`, whose
service account had to exist ahead of the unit, `step_ca` creates its own `step`
account as the second request in wave 0, before `initialize_ca` and
`configure_service` need it.

The `dry=True` pass plans the prerequisite and account requests and no more: the
body's next item is a `control` fetch (the CA `checksums.txt`, or the releases
API on a `latest` run), and a dry run cannot answer it, so it parks there
(`barrier: fetch_url → unknown until run`). The converged second apply is the
honest preview.

**Run the program twice.** The second pass must report no change: `install_binaries`
probes both installed versions and self-silences, `initialize_ca` sees the
existing `ca.json` and does nothing, and the password file, directories, symlink
and unit all read back their own state — so the install reports no change, the
checkpoint notifies nobody, and the handler wave does not exist. That is the
migration's idempotence claim, and the offline suite asserts it — including that
a converged `latest` host still asks the API who is latest (D3).

## 6. What it does

One deploy, and the wave count is host-dependent (a pinned version skips the
releases lookup; a converged host collapses the handler wave):

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `apt.packages`/`dnf.packages` (prereqs) + `step_ca.ensure_user`, then the first `control` fetch — the releases API when `version == "latest"`, otherwise the CA `checksums.txt` | the download tools and account come first; the fetch closes the wave because the digests must exist before any URL is built (D2) |
| 0′–1 | the remaining `control` checksum fetches (`certificates`, then `cli`) — **each fetch is a wave of its own**, so `latest` costs one extra wave over a pin | back-to-back barriers each close a wave; an empty request wave is simply not appended |
| 2 | `install`: `step_ca.install_binaries`; then `configure`: `files.install` (password), `step_ca.ensure_directories`, `files.link` (`.step`), `step_ca.initialize_ca`, `step_ca.configure_service`; then `checkpoint("configure done")` | the task list in dependency order (account → binaries → password → dirs → link → init → unit); the checkpoint closes the wave that holds the notifying install |
| 3 | `service_handler(notified, ("step-ca",), action="restarted")` — a request **only** on hosts whose install changed | the `restart step-ca` handler (D11); nothing is yielded between the service request and the checkpoint (rule 4) |

Five rules are load-bearing:

* **The digests are derived, never pinned.** `install_binaries` requires two
  `sha256` values, but the collection verified nothing; the body fetches each
  repository's published `checksums.txt` control-side and `parse_checksums`
  pulls the `<sha>  <filename>` row (D3). A malformed or absent row is a hard
  `ValueError` — an unverified archive is never installed.
* **CLI and CA share one version.** `install_binaries` expands a literal
  `{version}` in both archive URLs, so `step` and `step-ca` are pinned to the one
  release resolved from the `certificates` repo (D4).
* **`checkpoint` immediately follows the service request** (rule 4): the install
  name is the single notifier, mirroring the role's binary-install `notify`;
  `configure_service` restarts on a unit change on its own, kept distinct (D11).
* **A converged host simply has no handler wave.** `install_binaries`
  self-silences when both `StepCaVersion`/`StepCliVersion` facts already equal
  the version, so `changed_hosts` selects nobody, `service_handler` yields no
  request, and the stream returns without opening wave 3.
* **The version is an input, not remembered state.** Even a converged `latest`
  host re-asks the releases API and re-fetches both checksum files; shipping a
  CA state fact to avoid that would blur the role's own upgrade path (D3).

A host whose `host.family` sits outside `TARGET_FAMILIES` (`"Ubuntu"`,
`"RedHat"`) returns before its first `yield`, so it emits no requests, no
barriers and no report lines at all — the platform list is a guard, not a
dispatch (D1). Alpine's OpenRC has no `systemctl` for `configure_service`.

## 7. Transcript

Captured from `tests/roles/test_step_ca.py`'s harness, against the simulated
Ubuntu host (`version` pinned to `0.28.2`, so no releases lookup). The three
`fetch_url` reads are stubbed at the control-side seam; the very long `install`
and `configure_service` shell lines are elided to `…` for legibility (the unit
body and the multi-`&&` download line are shown in full below the fold in the
test). Fresh host, first pass:

```text
(root)
  wave 0
    ca01: Install step download prerequisites [changed: 2 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get … install ca-certificates curl
    ca01: Create the step service account [changed: group will be created; user will be created]
        $ sudo groupadd --system step
        $ sudo useradd --system --gid step --shell /usr/sbin/nologin --no-create-home step
    barrier: fetch_url → f9e82682d2c58506a34b32fba25ffa0f863384dc569b735e810e1da9cdef5772  step-ca_linux_0.28.2_amd64.tar.gz
  wave 1
    barrier: fetch_url → 68369994315234eaedd97d62d32457e608d705f01d810a19dbe6797ad88bfb2b  step_linux_0.28.2_amd64.tar.gz
  wave 2
    ca01: Install pinned Smallstep binaries [changed: step and step-ca will be installed at 0.28.2]
        $ sudo sh -c 'set -eu; tmp=$(mktemp -d); … curl … | sha256sum -c -; tar -xzf …; install -m 0755 …/step /usr/local/bin/step; install -m 0755 …/step-ca /usr/local/bin/step-ca'
    ca01: Write the CA password file [changed: content /etc/step-ca/secrets/password.txt is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-b3fa0ef2d82cd46a/content
        $ sudo sh -c 'mkdir -p /etc/step-ca/secrets && cp …/content /etc/step-ca/secrets/password.txt && chown step:step … && chmod 400 … && rm -rf …'
    ca01: Reconcile the CA directories [changed: /etc/step-ca/config will be reconciled; /etc/step-ca/secrets will be reconciled; /etc/step-ca/db will be reconciled]
        $ sudo sh -c 'mkdir -p /etc/step-ca/config && chown step:step /etc/step-ca/config && chmod 750 /etc/step-ca/config'
        $ sudo sh -c 'mkdir -p /etc/step-ca/secrets && chown step:step /etc/step-ca/secrets && chmod 750 /etc/step-ca/secrets'
        $ sudo sh -c 'mkdir -p /etc/step-ca/db && chown step:step /etc/step-ca/db && chmod 700 /etc/step-ca/db'
    ca01: Link the .step path into STEPPATH [changed: /etc/step-ca/.step missing, will create]
        $ sudo mkdir -p /etc/step-ca
        $ sudo chown step:step /etc/step-ca
        $ sudo ln -s /etc/step-ca /etc/step-ca/.step
        $ sudo chown -h step:step /etc/step-ca/.step
    ca01: Initialize the certificate authority [changed: CA will be initialized]
        $ sudo sh -c 'set -eu; if test -e /etc/step-ca/config/ca.json; then exit 0; fi; export STEPPATH=/etc/step-ca; /usr/local/bin/step ca init --name=Reemote Lab CA --dns=localhost --address=:443 --provisioner=admin --password-file=/etc/step-ca/secrets/password.txt --deployment-type=standalone </dev/null; chown -R step:step /etc/step-ca'
    ca01: Run the CA under systemd [changed: step-ca.service configuration will be reconciled]
        $ sudo sh -c 'set -eu; … install -o root -g root -m 0644 "$tmp" /etc/systemd/system/step-ca.service'
        $ sudo sh -c 'systemctl daemon-reload && systemctl restart step-ca.service && systemctl enable step-ca.service'
    barrier: configure done → 1 host notified
  wave 3
    ca01: Restart step-ca (handler) [changed: step-ca.service already running; step-ca.service will restart]
        $ sudo systemctl restart step-ca.service
```

The rerun — every request reads back its own state, `install_binaries`
self-silences on the matching version facts, and the checkpoint notifies nobody,
so there is no wave 3 at all:

```text
(root)
  wave 0
    ca01: Install step download prerequisites [no change: all packages present]
    ca01: Create the step service account [no change: user step and group step already exist]
    barrier: fetch_url → f9e82682d2c58506a34b32fba25ffa0f863384dc569b735e810e1da9cdef5772  step-ca_linux_0.28.2_amd64.tar.gz
  wave 1
    barrier: fetch_url → 68369994315234eaedd97d62d32457e608d705f01d810a19dbe6797ad88bfb2b  step_linux_0.28.2_amd64.tar.gz
  wave 2
    ca01: Install pinned Smallstep binaries [no change: step and step-ca are already 0.28.2]
    ca01: Write the CA password file [no change: content already up to date (/etc/step-ca/secrets/password.txt)]
    ca01: Reconcile the CA directories [no change: CA directories and password permissions are already reconciled]
    ca01: Link the .step path into STEPPATH [no change: link /etc/step-ca/.step already exists]
    ca01: Initialize the certificate authority [no change: CA is already initialized]
    ca01: Run the CA under systemd [no change: step-ca.service and its unit are already configured]
    barrier: configure done → 0 hosts notified
```

The dry pass parks at the first control fetch — one wave, no digest, nothing
written:

```text
(root)
  wave 0
    ca01: Install step download prerequisites [changed: 2 package(s) to install]
    ca01: Create the step service account [changed: group will be created; user will be created]
    barrier: fetch_url → unknown until run
```

`latest` costs one extra wave at the front: the releases API closes wave 0's
barrier slot (its `tag_name` shown), the two checksum fetches follow, and the
task list is wave 3 with the handler in wave 4:

```text
(root)
  wave 0
    …prerequisites + account…
    barrier: fetch_url → {"tag_name": "v0.28.2"}
  wave 1
    barrier: fetch_url → …step-ca_linux_0.28.2_amd64.tar.gz
  wave 2
    barrier: fetch_url → …step_linux_0.28.2_amd64.tar.gz
  wave 3
    ca01: Install pinned Smallstep binaries [changed: step and step-ca will be installed at 0.28.2]
```

The Alpine host appears in no tree: no barrier record, no request line.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | The collection's platform support list freezes to the `("Ubuntu", "RedHat")` family guard; there is no OS dispatch to replace | reemote drives Linux hosts only, and the role ships no `vars/<OS>.yml` — `defaults/main.yml` is its only variable file, so the defaults *are* the frozen constants; Alpine's OpenRC has no `systemctl` for `configure_service` |
| D2 | `run_once: true` + `delegate_to: localhost` becomes a per-host `control` barrier, and the `retries: 3`/`delay: 5` loop is dropped | the barrier model has no play-wide run_once; an unreachable API raises `OSError` out of the deploy instead of retrying |
| D3 | The role verified nothing; `install_binaries` requires two `sha256` digests, so they are fetched control-side from each repo's published `checksums.txt` and parsed by `parse_checksums` | a version is derived, not hand-pinned; the version-resolution precedent (D2) extended to digests; an absent or malformed row is a hard `ValueError`, never an unverified install |
| D4 | `step` and `step-ca` are coupled to ONE version resolved from the `certificates` repo, and `step_cli_install` is carried inert | `install_binaries` expands `{version}` in both archive URLs; the collection let its included `step_cli` role resolve the CLI's own latest, but the operation always installs both binaries |
| D5 | The `restorecon` task (RedHat, SELinux-enabled, version-gated) is **not** reproduced | reemote's `selinux.restorecon` is deliberately stateless (it always reports a change), so an unconditional call inside the self-gating install wave would break idempotence, and the operation installs into `/usr/local/bin` (not `/usr/bin`) via `install -m 0755` |
| D6 | A single CA password file written once, never removed | the role writes a root password and a separate intermediate password (defaulted from the root one); `step_ca` models one `password_file` used by both `initialize_ca` and `configure_service` |
| D7 | DNS SANs are a plain `dns_names` tuple (default `("localhost",)`), not fact-interpolated | the role interpolated `ansible_facts.fqdn`/`default_ipv4`/`default_ipv6`; a composing role builds the tuple from host facts, so the role needs no fact barrier |
| D8 | The initial provisioner is seeded directly (`provisioner_name`, default `admin`); there is no `tmp_provisioner` create-then-remove dance | the role inits a throwaway provisioner and deletes it after changing key passwords; `initialize_ca` seeds the real one once, guarded by `ca.json` |
| D9 | The unit file is `step_ca.configure_service`'s hardened render, not the collection's `step-ca.service.j2` | different `ExecStart`/`STEPPATH`, the `ConditionFileNotEmpty` lines and the sandbox set; `bind_capability` is the only unit knob the role exposes |
| D10 | The opt-in branches — existing root/key import, `--ssh`, and the RA `--ra`/`--issuer`/`--credentials-file` trio — are scoped out; `ssh` is carried inert so an existing inventory still binds | Phase-0 scope fixes the default path; `ssh` defaults `False` |
| D11 | The handler is modelled in-stream: `changed_hosts(yield checkpoint("configure done"), (INSTALL_NAME,))` then `service_handler(…, ("step-ca",), action="restarted")` | `INSTALL_NAME` is the single notifier, mirroring the role's binary-install `notify`; `configure_service` still restarts on a unit-file change on its own, kept distinct |
| D12 | The `tempfile` download directory and the `always` cleanup of the unpacked archive vanish | `install_binaries` stages in its own `mktemp -d` with an `EXIT` trap that removes it |

## 9. Scoped out

* **Non-target families.** See D1 — an off-target host is skipped silently by the
  family guard rather than mapped. Alpine's OpenRC has no systemd unit to install.
* **The releases-API retry loop** (`retries: 3`, D2). A program that wants it
  wraps the deploy in its own retry; the role body fails loudly.
* **Remembering the resolved version and digests.** A converged `latest` host
  re-asks the API and re-fetches both `checksums.txt` on every run (D3). Shipping
  a `step_ca` state fact to avoid that would make the role's upgrade path
  ambiguous.
* **The existing-CA import, `--ssh` and the RA trio** (D10). These default-false
  opt-in branches were fixed out of scope in Phase 0; `ssh`/`cli_install` ride the
  vars model inert so an existing inventory still binds.
* **The `molecule`/CI suite.** Replaced by the offline test, which pins both
  trees, the notification re-fire, the `latest` extra wave, the dry park and the
  vars validation.

--->
