# github_users — GitHub users role

| | |
| --- | --- |
| Role | [`geerlingguy.github-users`](https://github.com/geerlingguy/ansible-role-github-users) |
| Module | [`reemote.roles.github_users`](https://github.com/kimjarvis/reemote/blob/main/src/reemote/roles/github_users.py) |
| Runner | [`examples/roles/github_users.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/github_users.py) |
| Target | **Ubuntu, RedHat, Alpine** — hosts in any family the inventory schema allows |
| Variables | the entry's `github_users` role mapping → `GithubUsersVars` |

<!---
| Waves | 2 with a non-empty `users` list (the creations, then the `control` fetch barrier closes that wave, then the key writes and the removals) · 1 when `users` is empty, because there is nothing to fetch · 0 on an off-family or unconfigured host |
| Outputs | none — the deploy returns `None` |
| Extra deps | none (`reemote[templates]` is not needed — nothing is templated) |
| Offline test | [`tests/roles/test_github_users.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_github_users.py) |
| Factory | plain (non-`async`) — the runner calls `github_users(v)`; the `.keys` bodies arrive through a `control` barrier, since the URL is built from per-host variables and reemote has no target-side fetch |

`github_users` creates the accounts named in `github_users`, fills each one's
`~/.ssh/authorized_keys` with the public keys that account publishes on GitHub
(`<github_url>/<user>.keys`), and removes the accounts named in
`github_users_absent`. It is the whole three-task list of
[`geerlingguy.github-users`](https://github.com/geerlingguy/ansible-role-github-users),
and `defaults/main.yml` is `GithubUsersVars`.

It is a **library role**, not a script: one factory that returns a resumable
deploy, so a program composes it with
`yield from scoped("github_users", github_users(v))(host)` and a run is one
`run_waves` pass. The upstream play is three `with_items` tasks and nothing
else — no package module, no service, no `include_vars`, no `handlers/` — so
Ubuntu, RedHat and Alpine all run the identical stream, and the one read the
role took between tasks (the URL body) is the one barrier the body needs.

## 1. What it is, and where it came from

The three tasks map onto reemote operations and one barrier:

| Ansible task | reemote stage | Status |
| --- | --- | --- |
| `user: name={{ item.name \| default(item) }} shell=… createhome=true home=/home/{{ item }} groups={{ item.groups \| default(omit) }} state=present` with `with_items: github_users` | `create_users(plan)` — one `op(server.user, user=…, shell=…, home=…, groups=…, create_home=True, **privilege_kwargs(plan.become))` per entry, the loop unrolled into the plan | covered |
| the `item.name \| default(item)` / `item.groups \| default(omit)` Jinja (bare string or mapping, comma-separated groups) | `GithubUserSpec`'s `mode="before"` normalizer: a bare name becomes `{"name": …}`, a comma string or list becomes a tuple, an omitted `groups` stays `None` (leave alone) | deviation (D2) |
| `authorized_key: user=… key="{{ github_url }}/{{ item }}.keys" manage_dir=true exclusive={{ github_users_authorized_keys_exclusive }}` | `yield control(fetch_github_keys, plan.key_urls)` → `authorize_keys(plan, bundles)` — one `op(server.user_authorized_keys, public_keys=…, delete_keys=…, authorized_key_directory=…, **privilege_kwargs(plan.become))` per account | barrier + deviation (D3/D4/D5) |
| `user: name=… state=absent` with `with_items: github_users_absent` | `remove_absent(plan)` — `op(server.user, present=False, **privilege_kwargs(plan.become))`, last in the stream | covered |
| the play's `become: true` | one escalation meta-parameter on every request, chosen per family (`sudo` on Ubuntu and RedHat, `doas` on Alpine) and overridable with `become_method` | deviation (D7/D9) |
| `meta/main.yml` platforms (Ubuntu, Debian, Fedora, openSUSE, SLES, GenericUNIX/BSD/Linux, FreeBSD) | `TARGET_FAMILIES` = the three families the inventory schema allows | deviation (D1) |
| `molecule/default/converge.yml` pre_tasks (the `apt` cache update, the per-family `github_users` fixtures, the throwaway accounts to delete) | outside `tasks/main.yml` upstream, so outside the role body here | scoped out |

The migration surfaced **two new library gaps**, both Alpine-only, and both
have since landed: `server.user` now detects BusyBox's own `adduser`/`deluser`
by resolving the `addgroup` applet to the `busybox` binary and renders them
there (issues #77, #89, deviation D8), so a stock Alpine target needs no
`shadow` package while an Ubuntu host carrying `busybox-static` keeps `useradd`;
and every
fact's elevated fallback *read* now picks its escalation tool per host — an
inventory `privilege.method`, else a `sudo`/`doas`/`su` probe — instead of
asking for `sudo` whatever the request asked for (issue #78, surfaced by the
live run and recorded as deviation D10), so a sudo-less host re-verifies itself
on a repeat run instead of aborting it. Everything else the role does was
already shipped.

## 2. Install

```bash
pip install reemote          # or: uv add reemote
```

No `reemote[templates]` — the role renders nothing; the home, the key path and
the `.keys` URL are plain f-strings.

The `.keys` bodies are fetched **control-side** by the `control` barrier, so the
control machine needs outbound HTTPS to `github.com` (or to whatever `url`
names); the target downloads nothing. SSH access to each target-family host is
required, plus a way to become root: `sudo` on Ubuntu and RedHat, `doas` on
Alpine — which ships no sudo at all, so a `permit nopass` rule is what makes the
Alpine run work (D9; `become_method` overrides the tool, and `none` runs the
whole stream unprivileged). Every request carries it, because
`useradd`/`userdel` — or BusyBox's `adduser`/`deluser` — and any write into
another user's `~/.ssh` are privileged —
the key transfer itself stays unprivileged, since the spool-and-install pair
elevates only the final `cp`. The run-as identity and its password come from the
inventory `privilege` section, never from the role.

On **Alpine** nothing has to be installed: the account tooling is detected, not
assumed. Because BusyBox ships `adduser`/`deluser` on every stock image,
`server.user` renders those applets when `addgroup` resolves to the `busybox`
binary and the shadow tools otherwise (issues #77, #89, D8). `bash` is not
needed either, because
the role's per-family default shell is `/bin/sh` there (D2). Neither is `sudo`:
the account tool leaves the key file `0600` inside a home the login user cannot
read (`useradd -m` mode `0750`, BusyBox `adduser -D` mode `2755`), so from the
second pass on the re-probe needs root — and that read chooses its own tool,
probing `sudo` then `doas` then `su` unless the inventory names one with
`privilege.method` (issue #78, D10). On a stock image that is the same
`permit nopass` `doas` rule the write side already needed, and nothing more.

Convergence reads back through the elevated probes, so a home `useradd` created
`0750` is no obstacle: `server.user_authorized_keys` re-probes with root when
the unprivileged read comes up empty (the fix to issue #71, which the `users`
role's live run had surfaced).

## 3. Variables

`GithubUsersVars` is a frozen pydantic model whose fields carry bare names; the
role name passed to `resolve_vars` binds the entry's `github_users` role mapping.

--->

::: reemote.roles.github_users
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - github_users

**Variables:**

| Field | Type | Default | Ansible name |
| --- | --- | --- | --- |
| `users` | `tuple[GithubUserSpec, ...]` | `()` | `github_users` |
| `absent` | `tuple[GithubUserSpec, ...]` | `()` | `github_users_absent` |
| `authorized_keys_exclusive` | `bool` | `true` | `github_users_authorized_keys_exclusive` |
| `url` | `str` | `https://github.com` | `github_url` |
| `become_method` | `str \| None` | `null` → `DEFAULT_BECOME_METHODS` for the family | `ansible_become_method` (inventory) |

<!---

Each `users` (or `absent`) entry is either a bare GitHub login string or a
`GithubUserSpec` row:

| Field | Type | Meaning |
| --- | --- | --- |
| `name` | `str` | the account name — required, non-blank |
| `shell` | `str \| None` | the login shell; `None` takes `DEFAULT_SHELLS` for the host's family (D2) |
| `groups` | `tuple[str, ...] \| None` | secondary groups, from a comma-separated string or a list. `None` (key omitted) leaves an existing user's membership alone — upstream's `default(omit)`; an explicit `()` reconciles it to *no* secondary groups |

Only `name` is read for an `absent` entry; a `shell` or `groups` key there is
accepted and ignored, exactly as the role's deletion task ignores it.

Precedence is `model defaults < inventory role mapping < overrides`. Validation
is fail-fast, before any host is contacted: `url` must be an http(s) base (a
trailing `/` is stripped, because the key URL is built by joining it with
`<name>.keys`), `become_method` must be one of `sudo`, `doas`, `su` or `none`,
every name and every explicit shell must be non-blank, and a name may not appear
twice within one list — the role silently ran such an entry twice. `extra="forbid"`
plus `resolve_vars` report a key that names no field.

## 5. Run it

The role is library code; `examples/roles/github_users.py` is the runnable
artifact — a standalone program with its own `main()`, no shared runner. It
loads and validates `inventory.json` from the current working directory,
resolves the role's variables, builds the deploy from the `github_users` factory
and drives it with `run_waves` — a `dry=True` preview, then the apply — printing
the wave tree each time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import GithubUsersVars, github_users

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(
        GithubUsersVars, "github_users", inventory,
        overrides={"users": ("kimjarvis",), "absent": ("reemote-gone",)},
    )
    deploy = github_users(vars_set)                                 # plain factory
    report, _hosts = await run_waves(inventory, deploy, dry=True)   # parks at the barrier
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)             # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/github_users.py
```

**This example creates a real account and rewrites its key file.** The overrides
name a GitHub login that has to exist (GitHub serves its keys at
`https://github.com/<login>.keys`), and the deletion entry is a namespaced
account no demo host has, so it plans nothing. Edit the login before running it
anywhere. The `dry=True` pass plans wave 0 — every `useradd` — and parks at the
`control` barrier (`barrier: Fetch GitHub public keys → unknown until run`),
because the key requests take the fetched bodies as their input.

**Run the program twice.** The second run must report no change: each account
exists with its shell, home and groups, each key file already holds exactly the
published keys, and the deleted account is already gone. That is the
migration's idempotence claim, and the offline suite asserts it — including that
the converged pass fetches every body again to make the comparison (D3), and
including it on the **sudo-less** Alpine host, whose re-verification rides
`doas` because the elevated read picks the tool per host (D10).

## 6. What it does

One deploy. With a non-empty `users` list it is two request waves around one
barrier; the role's task order survives without a third wave, because
`run_waves` applies each request before it pulls the next one:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | one `server.user` present request per account, in list order | task 1: the home (`/home/<name>`), the per-family shell (D2) and `groups` are all decided in the plan, so no host read is needed |
| 0 (closing) | `control(fetch_github_keys, key_urls)` | task 2's URL read — the role's only read of anything outside the inventory, control-side because the URL comes from per-host variables (D3) |
| 1 | one `server.user_authorized_keys` request per account, then the `present=False` removals | tasks 2 and 3 in task order: every creation has applied, so every home exists before its key file is written, and the removals still run last |

An empty `users` list means nothing to fetch, so the barrier is skipped and the
removals move up into wave 0 — one wave, fully planned by a `dry` preview. A
configuration with neither `users` nor `absent` entries emits no record at all.
There is **no checkpoint and no handler**: the upstream role ships no
`handlers/main.yml` and nothing reads an outcome. A host whose `host.family` is
outside the three target families returns before its first `yield`, so it emits
no requests, no barriers and no report lines — but the inventory schema admits
only those three families, so the guard is defensive and fires only for a
`Host` built by hand.

## 7. Transcript

From `tests/roles/test_github_users.py`, against the simulated Ubuntu host
(`ubuntu`), with `users: ["alice", {"name": "bob", "groups": "sudo,dev"}]` and
`absent: ["carol"]` and the `.keys` bodies canned in the test (so the
`barrier:` line prints exactly what a real GitHub answer would). Fresh host,
first pass:

```text
(root)
  wave 0
    ubuntu: GitHub user present (alice) [changed: user alice absent, will create; home /home/alice missing, will create]
        $ sudo useradd -d /home/alice -s /bin/bash -m alice
        $ sudo mkdir -p /home/alice
        $ sudo chown alice:alice /home/alice
    ubuntu: GitHub user present (bob) [changed: user bob absent, will create; home /home/bob missing, will create]
        $ sudo useradd -d /home/bob -s /bin/bash -G sudo,dev -m bob
        $ sudo mkdir -p /home/bob
        $ sudo chown bob:bob /home/bob
    barrier: Fetch GitHub public keys → (('ssh-ed25519 AAAAAalice alice@laptop',), ('ssh-rsa AAAAAbob1 bob@desktop', 'ssh-ed25519 AAAAAbob2 bob@laptop'))
  wave 1
    ubuntu: GitHub authorized keys (alice) [changed: /home/alice/.ssh missing, will create; /home/alice/.ssh/authorized_keys missing, will create; keys differ, will rewrite /home/alice/.ssh/authorized_keys]
        $ sudo mkdir -p /home/alice/.ssh
        $ sudo chmod 700 /home/alice/.ssh
        $ sudo chown alice:alice /home/alice/.ssh
        $ sudo touch /home/alice/.ssh/authorized_keys
        $ sudo chmod 600 /home/alice/.ssh/authorized_keys
        $ sudo chown alice:alice /home/alice/.ssh/authorized_keys
        $ scp <authorized keys> -> /tmp/reemote-server-user-authorized-keys-…/authorized_keys
        $ sudo sh -c 'mkdir -p /home/alice/.ssh && cp /tmp/…/authorized_keys /home/alice/.ssh/authorized_keys && chown alice:alice /home/alice/.ssh/authorized_keys && chmod 600 /home/alice/.ssh/authorized_keys && rm -rf /tmp/…'
    ubuntu: GitHub authorized keys (bob) [changed: …]
        $ … the same six-command pair for /home/bob
    ubuntu: GitHub user absent (carol) [changed: user carol present, will remove]
        $ sudo userdel carol
```

The rerun — the barrier still closes wave 0 (the bodies are fetched to be
compared), and every request reports no change:

```text
(root)
  wave 0
    ubuntu: GitHub user present (alice) [no change: user alice already as requested; directory /home/alice already exists]
    ubuntu: GitHub user present (bob) [no change: user bob already as requested; directory /home/bob already exists]
    barrier: Fetch GitHub public keys → (('ssh-ed25519 AAAAAalice alice@laptop',), ('ssh-rsa AAAAAbob1 bob@desktop', 'ssh-ed25519 AAAAAbob2 bob@laptop'))
  wave 1
    ubuntu: GitHub authorized keys (alice) [no change: directory /home/alice/.ssh already exists; file /home/alice/.ssh/authorized_keys already exists]
    ubuntu: GitHub authorized keys (bob) [no change: directory /home/bob/.ssh already exists; file /home/bob/.ssh/authorized_keys already exists]
    ubuntu: GitHub user absent (carol) [no change: user carol already absent]
```

The dry pass parks at the barrier — wave 0 planned, no `$` lines, nothing
fetched, wave 1 never reached:

```text
(root)
  wave 0
    ubuntu: GitHub user present (alice) [changed: user alice absent, will create; home /home/alice missing, will create]
    ubuntu: GitHub user present (bob) [changed: user bob absent, will create; home /home/bob missing, will create]
    barrier: Fetch GitHub public keys → unknown until run
```

A `RedHat` and an `Alpine` host print the same two-wave tree with their own name
in place of `ubuntu`; two things differ there, both from the family — the default
shell line (`-s /bin/sh`, D2) and the escalation prefix (`$ doas -n useradd …`,
D9, while Ubuntu and RedHat print `$ sudo useradd …`). The offline suite drives
each family and pins all three prefixes. An off-family host appears in neither
tree: no barrier record, no request line.

The live run against the demo inventory printed exactly that split — `alpine:
GitHub user present (kimjarvis)` under `$ doas -n useradd -d /home/kimjarvis -s
/bin/sh -m kimjarvis`, the same request prefixed `$ sudo` on `web1`, `web2` and
`ubuntu`, and `$ scp <authorized keys> -> /tmp/reemote-server-user-authorized-
keys-…` unprivileged on all four. Rerunning against the three `sudo` hosts
reported every line as `no change` with no `$` line at all. The Alpine rerun
first aborted with `exit 127 / sh: sudo: not found` from that read-back, which
is what surfaced issue #78; the read now probes the host and takes `doas` there
(D10), a choice `tests/test_privilege_auto.py` pins offline.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | The target set is the three families the inventory schema allows (`Ubuntu`, `RedHat`, `Alpine` via `TARGET_FAMILIES`). Upstream `meta/main.yml` names Ubuntu/Debian/Fedora/openSUSE/SLES/FreeBSD plus `GenericLinux`/`GenericUNIX` and never names Alpine, but its tasks carry no OS branch and Ansible's own `user` module ships a BusyBox (Alpine) backend, so Alpine is supported upstream in fact — and the BSD/Windows side of `GenericUNIX` is not reachable from reemote's inventory | reemote drives Linux hosts only, and the parity question is what the *tasks* run on, not what the metadata advertises |
| D2 | The default login shell is per-family (`DEFAULT_SHELLS`: `/bin/bash` on Ubuntu and RedHat, `/bin/sh` on Alpine) instead of the role's one hard-coded `/bin/bash`. An entry's own `shell` still always wins | a stock Alpine image ships no bash, so the upstream default records an unusable shell there |
| D3 | The `.keys` bodies are read **control-side**, in one `control` barrier per host, and parsed into literal key strings. The controller needs egress to `url`; a failure (a 404 for an unknown account, no route) raises `OSError` after the creations have applied and before any key file is written; a converged host re-fetches every body to compare it | Ansible's `authorized_key` fetches the URL on the target, for which reemote has no transport; the URL is built from per-host variables, which is exactly the barrier's remit |
| D4 | `manage_dir: true` plus the module's default path become the explicit `authorized_key_directory`/`authorized_key_filename` pair derived from the plan's `/home/<name>` | the home task 1 pinned is the same string by construction, so the operation never resolves the `Home` fact for a user this very run created |
| D5 | `exclusive` maps to `delete_keys`: the file is rewritten to exactly the published keys, and an empty `.keys` answer **clears** it. Blank and `#` comment lines of the body are dropped, every remaining line is forwarded verbatim (option prefixes included) | `server.user_authorized_keys` compares keys as whole strings, which is the `authorized_key` semantics; "no published keys" is a state, not missing data |
| D6 | `createhome: true` maps to `create_home=True`, and reemote's `ensure_home` (on by default) additionally re-creates and re-owns a *missing* home for an already existing user | the operation's contract is to reconcile the home, not only to create it at account creation |
| D7 | The play's `become: true` becomes an escalation meta-parameter on every request | reemote has no play-level privilege; the run-as identity comes from the inventory `privilege` section, never from an operation argument. *Which* tool is asked for is D9 |
| D8 | Alpine account management runs BusyBox's own tools (`adduser -D`/`deluser`, membership through the two-argument `adduser`/`delgroup`) when the `addgroup` applet resolves to the `busybox` binary, and the shadow tools otherwise | issue #77 gave `server.user`/`server.group` a BusyBox backend, overridable with `busybox=`; issue #89 made the probe resolve the applet to the binary instead of just looking for the binary, since Ubuntu ships `busybox-static` beside its Perl `adduser` — the same switch Ansible's `user` module makes, so a stock Alpine host needs no `shadow` package. Changes BusyBox cannot express (`usermod`-style edits, a drifted gid, `force`) raise `OperationError`; the role's tasks never ask for them |
| D9 | The escalation tool defaults **per family** (`DEFAULT_BECOME_METHODS`: `sudo` on Ubuntu and RedHat, `doas` on Alpine) and is overridable with the `become_method` variable (`sudo`, `doas`, `su` or `none`) | Ansible picked the tool with the inventory's `ansible_become_method`; a stock Alpine image ships no sudo at all, only a passwordless `doas`, so a sudo-only spelling cannot elevate there. reemote's inventory `privilege` section carries users and passwords, and its `method` key reaches only the host-chosen elevated *reads* (D10), so the role supplies the method as `privilege_kwargs` flags — exactly one per request, since `op` combines them in the fixed order doas, sudo, su |
| D10 | The elevated *read* an operation falls back to when the login user cannot see a path picks its own escalation tool per host — an explicit inventory `privilege.method`, else a `sudo` → `doas` → `su` probe — instead of inheriting the request's `become_method` | `useradd -m`'s `0750` home (BusyBox `adduser -D`'s `2755`) hides `~/.ssh/authorized_keys` from the login user from pass 2 on, so the read-back needs root, and a fact's `process()` has no request to read a flag from — `op`'s meta-parameters deliberately provide no channel into it. Issue #78 gave every elevated read that host-side choice, so a sudo-less Alpine re-verifies through `doas` and converges on a repeat run, and a host that can elevate with nothing reads the path as absent rather than aborting. The two choices agree on a stock Alpine image, which ships only `doas`, and can differ on a host carrying both tools: there the write takes the family default and the read takes sudo, the preference order's first usable answer |

## 9. Scoped out

* **The non-Linux half of `meta/main.yml`** — `GenericBSD`, `FreeBSD`, and
  `GenericUNIX`'s BSD reading. reemote's inventory has no family for them, so
  the guard is the family list rather than a `user`-module dialect (D1). Debian,
  Fedora, openSUSE and SLES hosts are reached through the families the schema
  does allow, running the identical stream.
* **Removing the home and mail spool with a deleted account.** The role passes
  no `remove`, so `remove_home=False` and `carol`'s `~/.ssh/authorized_keys`
  stays behind as an orphan file — upstream's exact behavior. A program that
  wants the home gone calls `server.user(..., present=False, remove_home=True)`
  itself.
* **Molecule's pre-task fixtures** — the `apt` cache update, the per-family
  `github_users`/`github_users_absent` sets and the throwaway accounts the
  converge playbook creates so the deletion task has something to do. They live
  outside `tasks/main.yml` upstream, so they have no place in the role body.
* **Anything SSH beyond the one key file.** The role manages
  `~/.ssh/authorized_keys` and the account; `~/.ssh/config`, host keys,
  `sshd_config` and group membership of *primary* groups are out of its scope
  and out of this role's.

--->
