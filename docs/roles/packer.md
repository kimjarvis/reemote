# packer — packer role

| | |
| --- | --- |
| Role | [`geerlingguy.packer`](https://github.com/geerlingguy/ansible-role-packer) |
| Module | [`reemote.roles.packer`](https://github.com/kimjarvis/reemote/blob/main/src/reemote/roles/packer.py) |
| Runner | [`examples/roles/packer.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/packer.py) |
| Target | **Ubuntu** — hosts in that OS family, which is the inventory's apt-family name and covers upstream's Debian platform (RedHat was retired upstream, Alpine is never declared) |
| Variables | the entry's `packer` role mapping → `PackerVars` |

<!---
| Waves | exactly 1, on every pass — the two requests, with no barrier anywhere (a dry pass plans that same wave) |
| Outputs | none — the deploy returns `None` |
| Extra deps | none (`reemote[templates]` is not needed — nothing is templated; the role ships no `templates/`) |
| Offline test | [`tests/roles/test_packer.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_packer.py) |
| Factory | plain (non-`async`) — the runner calls `packer(v)`; the zip fetch lives *inside* `files.unarchive`, not in a `control` barrier |

`packer` installs [Packer](https://www.packer.io), HashiCorp's machine-image
and box builder, on Ubuntu hosts: the `unzip` prerequisite, then the release zip
extracted into a directory on the system `$PATH`.

It is a **library role**, not a script: one factory that returns a resumable
deploy, so a program composes it with
`yield from scoped("packer", packer(v))(host)` and a run is one `run_waves`
pass. The Ansible role's whole task list is that single deploy — two tasks, in
two lines of YAML — and its `defaults/main.yml` is `PackerVars`.

## 1. What it is, and where it came from

The role's tasks map onto reemote operations:

| Ansible task | reemote stage | Status |
| --- | --- | --- |
| *(no upstream task-level OS dispatch; `meta/main.yml` declares Ubuntu and Debian)* | frozen Linux constants + the `TARGET_FAMILIES` guard (Ubuntu) (D1); the URL/path formulas become `packer_url` and `binary_path` | deviation (D1) |
| `apt: update_cache=true cache_valid_time=600 changed_when=false` (molecule converge pre_task, itself `when: os_family == 'Debian'`) | folded into the package request as `update=True, cache_valid_time=600` | deviation (D2) |
| `package: name=unzip state=present` | `apt.packages(packages=("unzip",), sudo=True)` | deviation (D3) |
| `unarchive: src=https://releases.hashicorp.com/packer/….zip remote_src: true dest={{ packer_bin_path }} creates={{ packer_bin_path }}/packer mode: 0755` | `files.unarchive(src=url, dest=hv.bin_path, creates=binary_path(hv.bin_path), sudo=True)` — control-side fetch (D4), `mode` deliberately dropped (D5) | deviation |
| `handlers/main.yml` | absent upstream — no checkpoint, no handler; Packer is a command you run, not a daemon | n/a |

The migration surfaced **no new library gaps**: `files.unarchive` is the
`unarchive`-with-a-URL equivalent (fetch control-side, spool, extract, clean up),
its `creates` argument is Ansible's `creates:` gate of the same name, and
`apt.packages` covers both the generic `package` task and the pre_task's cache
refresh. No `fact`, `act`, `checkpoint` or `control` barrier is needed — nothing
between the two tasks reads remote state, which makes this the shortest stream a
role can have.

## 2. Install

```bash
pip install reemote          # or: uv add reemote
```

No `reemote[templates]` — the role renders nothing; the URL, the extraction
target and the `creates` path are plain f-strings.

The zip is fetched **control-side** by `files.unarchive`, so the control machine
needs outbound HTTPS to `releases.hashicorp.com` (or to whatever mirror
`bin_path`/URL rewriting you route through); the host downloads nothing. SSH
access to each target host with passwordless sudo (or a `privilege` section in
the inventory): both requests carry `sudo=True`, because `/usr/local/bin` is
root-owned and reemote has no play-level `become` (D6). The spool transfer itself
stays unprivileged — transfers never elevate — so it lands under `/tmp` and the
`unzip`/`rm` run elevated.

## 3. Variables

`PackerVars` is a frozen pydantic model whose fields carry bare names; the role
name passed to `resolve_vars` binds the entry's `packer` role mapping.

--->

::: reemote.roles.packer
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - packer

**Variables:**

| Field | Type | Default | Ansible name |
| --- | --- | --- | --- |
| `version` | `str` | `1.0.0` | `packer_version` |
| `arch` | `str` | `amd64` | `packer_arch` |
| `bin_path` | `str` | `/usr/local/bin` | `packer_bin_path` |

<!---

Precedence is `model defaults < inventory role mapping < overrides`. Validation
is fail-fast, before any host is contacted: `version` and `arch` must be plain
name components (non-empty, no `/`, no leading `.`, surrounding whitespace
stripped) because both are interpolated into the download URL *and* the
extraction target — one `../` would otherwise corrupt the pair together;
`bin_path` must be absolute (a trailing `/` is stripped), since a relative one
would land beside the connecting user's working directory; and `extra="forbid"`
plus `resolve_vars`' binding report a key that names no field.

`arch` is a **plain default**, not a fact-derived value: the role reads no
`ansible_architecture`, and its URL hard-codes the `linux` platform (there is no
`packer_platform` variable to carry), so the migration freezes both into
`PLATFORM` and the default rather than inventing an architecture barrier. The
default `version` is upstream's own 2017 pin, kept verbatim — pass `version`
(e.g. `"1.16.3"`) to install a supported release, as the runner does.

## 5. Run it

The role is library code; `examples/roles/packer.py` is the runnable artifact —
a standalone program with its own `main()`, no shared runner. It loads and
validates `inventory.json` from the current working directory, resolves the
role's variables, builds the deploy from the `packer` factory and drives it with
`run_waves` — a `dry=True` preview, then the apply, then a converged rerun —
printing the wave tree each time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import PackerVars, packer

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(PackerVars, "packer", inventory, overrides={"version": "1.16.3"})
    deploy = packer(vars_set)                                      # plain factory
    report, _hosts = await run_waves(inventory, deploy, dry=True)   # whole wave planned
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)             # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/packer.py
```

The `dry=True` pass plans the **entire** wave. Unlike `helm` or `mailhog`, which
park at their first `fact` barrier and preview nothing, this role has no barrier:
the reads that decide whether to act live *inside* the operations, so a preview
fires the control-side fetch, reads the apt and `FileExists` state, and lists both
requests — while applying none of them.

**Run the program twice.** The second run must report no change: `unzip` is
installed and the apt cache is younger than `cache_valid_time`, and the
extraction's `creates` gate short-circuits *before* the fetch, so the zip is not
downloaded a second time and no command runs at all. That is the migration's
idempotence claim, and the offline suite asserts it — including that a host which
starts with `<bin_path>/packer` present fetches nothing on its very first pass.

## 6. What it does

One deploy, one wave, on every pass:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `apt.packages` + `files.unarchive` requests | the role's two tasks in task order; there is no barrier, so the body ends and the wave closes with the stream |

The wave count does not move with the host: fresh and converged passes both run
one wave, and a dry pass plans that same wave rather than parking. Convergence is
carried inside the operations — `apt.packages` compares `AptPackages` (and the
`AptUpdateStamp` for the refresh), `files.unarchive` tests its `creates` path —
so a converged host still logs two lines, both `no change`, having issued zero
commands. There is **no checkpoint and no handler**: the role ships no
`handlers/main.yml`, and replacing the binary restarts nothing because Packer is
a command-line tool, not a service. A host outside `TARGET_FAMILIES = ("Ubuntu",)`
returns before its first `yield`, so it emits no requests, no barriers and no
report lines at all.

## 7. Transcript

From `tests/roles/test_packer.py`, against the simulated Ubuntu target plus a
declared RedHat (`web1`) and Alpine (`db1`) host the role never touches. Fresh
host, first pass (the release zip is fetched control-side, spooled unprivileged,
then extracted and cleaned up elevated):

```text
(root)
  wave 0
    ubuntu: Ensure unzip is installed. [changed: apt update; 1 package(s) to install]
        $ sudo apt-get update
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install unzip
    ubuntu: Download and unarchive Packer. [changed: will extract https://releases.hashicorp.com/packer/1.0.0/packer_1.0.0_linux_amd64.zip into /usr/local/bin]
        $ scp <files unarchive> -> /tmp/reemote-unarchive-…-packer_1.0.0_linux_amd64.zip
        $ sudo unzip -o /tmp/reemote-unarchive-…-packer_1.0.0_linux_amd64.zip -d /usr/local/bin
        $ sudo rm -rf /tmp/reemote-unarchive-…-packer_1.0.0_linux_amd64.zip
```

The rerun — the same wave, the same two names, nothing done:

```text
(root)
  wave 0
    ubuntu: Ensure unzip is installed. [no change: apt update skipped, cache is fresh; all packages present]
    ubuntu: Download and unarchive Packer. [no change: archive already extracted (/usr/local/bin/packer exists)]
```

The dry pass plans the whole wave instead of parking, and writes nothing:

```text
(root)
  wave 0
    ubuntu: Ensure unzip is installed. [changed: apt update; 1 package(s) to install]
    ubuntu: Download and unarchive Packer. [changed: will extract https://releases.hashicorp.com/packer/1.0.0/packer_1.0.0_linux_amd64.zip into /usr/local/bin]
```

`web1` and `db1` appear in none of the trees: no barrier record, no request line,
and the canned fetch is never called for them.

The runner's live transcript on the demo Ubuntu 24.04 host (x86_64, `unzip`
already installed at `6.0-28ubuntu4.1`, no Packer) matches the simulation line for
line, with one difference the host's own clock causes: the apt index was older
than `cache_valid_time`, so pass 1 issued `sudo apt-get update` and reported
changed (D2) while `unzip` itself reported "all packages present". Pass 2 was the
converged tree above — no `apt-get update`, no second fetch, and
`/usr/local/bin/packer version` answered `Packer v1.16.3`.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | The `meta` platform list (Ubuntu, Debian) freezes to the `"Ubuntu"` family guard, and RedHat is excluded | the inventory has no `"Debian"` family — Ubuntu is its apt-family name, so the declared platform is covered. RedHat is dropped on parity, not on inability: `meta` names no RHEL platform, the CI matrix runs only `ubuntu2404` and `debian12`, and upstream removed the family deliberately ("Remove official support for RHEL. Rocky/Alma/Stream support is best-effort", "Drop RHEL from tests on this role, been a while"). Only the `unzip` task is family-specific at all, so a RedHat arm would be one `dnf.packages` call — but parity follows what upstream supports |
| D2 | The molecule converge playbook's apt-index refresh pre_task (`apt: update_cache=true cache_valid_time=600`, `when: os_family == 'Debian'`) is folded into the package request | the role's own tasks do not refresh the index, so on a bare host the `package` task would fail on a stale or empty list; carrying the CI provisioner makes the role self-contained (the `java` precedent). The refresh is gated on `AptUpdateStamp` against the controller's clock, so a stale-cache refresh reports `changed=True` where the pre_task forced `changed_when: false` |
| D3 | `package: name=unzip state=present` becomes `apt.packages` | Ansible's generic `package` dispatcher resolves to apt for this role's one target family |
| D4 | `remote_src: true` with a URL `src` downloads on the target in Ansible; `files.unarchive` fetches **control-side** and spools to a URL-derived `/tmp` name | reemote's URL operations are control-side by design (the `kubectl`/`helm`/`node_exporter` stance): the controller needs egress, the host downloads nothing, and the same bytes are reused across a fan-out |
| D5 | The task's `mode: 0755` is **not** passed as `mode=` | `files.unarchive` renders it as `chmod -R 755 <dest>`, and `<dest>` here is the shared `packer_bin_path` — `/usr/local/bin` — so applying it would re-mode every other executable on the host (the issue #58 warning in the operation's own docstring). The bit the task asked for is what the extraction already yields: Packer's zips store `packer` as `-rwxr-xr-x`, and the operation's `unzip -o` restores stored unix modes — the live run shows the binary landing `0755 root:root` while its neighbours keep their own modes. No staging directory, `files.copy` or `files.file` companion is invented to restate a permission that is already correct. Extracting the whole archive at `bin_path` does put the zip's other member, `LICENSE.txt`, beside the binary — which is exactly what the role's single task leaves there |
| D6 | Both requests are flagged `sudo=True`, though the role's tasks carry no `become` (molecule even comments `#become: true` out, because its container runs as root) | reemote has no play-level `become`, and `/usr/local/bin` is root-owned. The run-as identity comes from the inventory `privilege` section, never from an operation argument; the fetch and the spool transfer stay unprivileged regardless |
| D7 | Idempotence is the `creates` gate and nothing else, so **raising `version` does not upgrade** an installed binary | that is literally what the role wrote (`creates: "{{ packer_bin_path }}/packer"`). Unlike `helm`/`node_exporter`, no `packer version` probe is added — it was never in the task list. Remove `<bin_path>/packer`, or point `bin_path` elsewhere, to re-extract |
| D8 | The download is unchecked — no `checksum` | the role's `unarchive` passes none. `files.unarchive` accepts a `sha256:`-style pin and Packer publishes `_SHA256SUMS` per release, but shipping a digest table upstream does not have would be an invention; pin via your own mirror and the caller's `checksum` if you want it |

## 9. Scoped out

* **The RedHat and Alpine arms.** See D1 — parity follows upstream, which retired
  RHEL and never claimed Alpine. Off-family hosts are dropped by the guard rather
  than served by a second path.
* **Version-aware upgrades.** The role's `creates:` semantics mean one install per
  absent binary and no awareness of which release is there (D7). A `packer version`
  probe would be an improvement, not a migration; `helm` and `node_exporter` show
  what that shape looks like if you want to copy it into your own deploy.
* **Checksum pinning** (D8) and **digest tables** per release: expressible today
  by wrapping the request with your own `checksum=` in a parent deploy.
* **Ownership and mode normalization.** The extracted binary belongs to `root` and
  keeps the archive's stored `0755`; `user=`/`group=`/`mode=` on `files.unarchive`
  would recursively re-chown/re-chmod a shared bin directory, so none is used (D5).
* **Service management.** Packer is a build tool you invoke; the role starts,
  enables or watches nothing, and ships no `handlers/main.yml`.

--->
