# dotfiles — user dotfiles role

| | |
| --- | --- |
| Role | [`geerlingguy.dotfiles`](https://github.com/geerlingguy/ansible-role-dotfiles) |
| Module | [`reemote.roles.dotfiles`](https://github.com/kimjarvis/reemote/blob/main/src/reemote/roles/dotfiles.py) |
| Example | [`examples/roles/dotfiles.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/dotfiles.py) |
| Target | **Ubuntu, RedHat** — hosts in the two families upstream's CI exercises |
| Variables | the entry's `dotfiles` role mapping → `DotfilesVars` |

<!---
| Waves | **2 fresh / 2 converged on both families** — the `Home` read closes wave 0, the clone and every link run in wave 1; there is no handler wave to drop |
| Outputs | none — the deploy returns `None` for every host, including on the family guard's and the unresolved-home early returns |
| Extra deps | none — the role renders nothing |
| Offline test | [`tests/roles/test_dotfiles.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_dotfiles.py) |

`dotfiles` manages a *user's own* configuration: it clones (or updates) a Git
repository of dotfiles into the login user's home, then symlinks each requested
name from that checkout into the home. It is the corpus's one completely
family-neutral role — no package, no template, no service, no `/etc` path, no
`setup-*.yml` split — and the only one that elevates nothing: every Ansible task
carries `become: false`, and every reemote request keeps `sudo` at its `False`
default.

It is a **library role**, not a script: one factory that returns a resumable
deploy, so a program composes it with
`yield from scoped("dotfiles", dotfiles(v))(host)` and a run is one `run_waves`
pass. The Ansible role's whole five-task list is that single deploy; its
`defaults/main.yml` is `DotfilesVars`.

The load-bearing shape claim is that **the play's four-step symlink dance
collapses into one request per name**. Upstream probed each dotfile with
`ls -F` (looking for the `@` symlink marker), removed any non-symlink standing
in the way, ensured the parent directory, and *then* wrote the link. reemote's
`files.link(path, target, force=True, create_remote_dir=True)` reads the
`Link` fact for its own idempotence, replaces a wrong-type file, and creates a
missing parent — the same sequence inside one operation (D3). The role's one
barrier is `fact(server.Home)`: `git.repo` shell-quotes its `dest`, so the
playbook's `~` defaults must resolve to an absolute home *before* any path is
built (D2).

## 1. What it is, and where it came from

Status vocabulary: **covered** (a direct operation), **barrier** (a read the
body parks on), **recipe** (a documented shape change), **deviation** (a
deliberate porting choice).

| Ansible task | reemote request | Status |
| --- | --- | --- |
| `git: repo=… version=… dest=… accept_hostkey=…` (`become: false`) | `op(git.repo, src=plan.repo, dest=plan.dest, branch=plan.repo_version)` under the upstream task name | covered (D5) |
| the same task's `accept_hostkey` | no equivalent — `git.repo` dropped the host-key helper; the field is carried inert | deviation (D4) |
| `command: ls -F {{ home }}/{{ item }}` + `register` (`failed_when: false`, `changed_when: false`) | the `Link` fact read *inside* `files.link` — no separate `act` exists to gate | recipe (D3) |
| `file: state=absent` (`when: 'not a symlink'`) | `files.link(force=True)` removes a non-link in place of the wanted one | covered (D3) |
| `file: state=directory, follow: true` (dirname of the link) | `files.link(create_remote_dir=True)` `mkdir -p`'s a missing parent | covered (D3) |
| `file: src=… dest=… state=link` (`become: false`) | the same one `files.link(path, target)` request | covered (D3) |
| `become: false` on every task | every request keeps `sudo=False` (D6) | covered |
| *(no `handlers/main.yml`)* | no `checkpoint`, no handler wave — a checkpoint would report to nobody | recipe |

No library gap blocks this migration: `git.repo` is the Ansible `git` module's
clone/switch/pull shape (branch-vs-`version` mapping in D5), and `files.link`
carries the whole symlink quartet. The role ships no OS dispatch at all — its
`meta` declares GenericUNIX/GenericBSD/GenericLinux — so the family guard is a
scope statement over the two CI-tested families, not a branch (D1).

## 2. Install

```bash
pip install reemote          # or: uv add reemote
```

No `reemote[templates]` — the role ships no templates and renders nothing.

SSH access to each target host with the key named in its `connection`. **No
sudo is needed or used**: the clone and every symlink land inside the login
user's own home, which is the point of the role (D6). The controller needs no
egress; the *host* needs reachability to `repo` (an `https` URL by default, or
an `ssh://` one the login user's own `known_hosts` can resolve — see D4).

## 3. Variables

`DotfilesVars` is a frozen pydantic model (`extra="forbid"`) whose fields carry
bare names; the role name passed to `resolve_vars` binds the entry's `dotfiles`
role mapping, so Ansible's `dotfiles_repo` is simply `repo` there, and every
default below is upstream's `defaults/main.yml` verbatim (prefix dropped).

--->

::: reemote.roles.dotfiles
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - dotfiles

**Variables:**

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `repo` | `str` | `https://github.com/geerlingguy/dotfiles.git` | `dotfiles_repo` |
| `repo_version` | `str` | `master` — the branch or tag (D5) | `dotfiles_repo_version` |
| `repo_accept_hostkey` | `bool` | `false` — carried, inert (D4) | `dotfiles_repo_accept_hostkey` |
| `repo_local_destination` | `str` | `~/Documents/dotfiles` — `~` expanded against the resolved home (D2) | `dotfiles_repo_local_destination` |
| `home` | `str` | `~` — likewise expanded | `dotfiles_home` |
| `files` | `tuple[str, …]` | `.zshrc`, `.gitignore`, `.inputrc`, `.vimrc` — checkout-relative names | `dotfiles_files` |

<!---

Precedence is `model defaults < inventory role mapping < overrides`, and
`extra="forbid"` plus `resolve_vars`' binding report a key that names no field,
so a typo (`repo_destinatzion`) fails before any host is contacted (D7).
Validation also rejects an empty `files` entry and one that *is* a path
(starting with `/` or `~`) rather than a checkout-relative name — upstream's
loop would have produced `/~/.vimrc`-shaped nonsense from either.

### 3.1 The path model

Only `~` and `~/…` expand, and only against the home the `Home` fact returned:
an absolute `repo_local_destination` (or `home`) passes through verbatim, so an
operator managing a shared account writes real paths and the barrier's value is
used for nothing but its `None` skip-check. A host whose login home cannot be
resolved is **skipped after the barrier** — the role would otherwise clone into
a literal `~/…` — and returns `None`, the same value the family guard returns.

## 5. Run it

The role is library code; `examples/roles/dotfiles.py` is the runnable
artifact — a standalone program with its own `main()`, no shared runner. It
loads and validates `inventory.json` from the current working directory,
resolves the role's variables (the defaults overlaid with the entry's
`dotfiles` role mapping, then the call-site `overrides`), builds the deploy
from the `dotfiles` factory and drives it with `run_waves` — a `dry=True`
one-wave preview, then the real apply — printing the wave tree each time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import DotfilesVars, dotfiles

DOTFILES_OVERRIDES = {
    "files": [".gitignore", ".vimrc"],
}

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(DotfilesVars, "dotfiles", inventory, overrides=DOTFILES_OVERRIDES)
    deploy = dotfiles(vars_set)                                   # plain factory
    report, _hosts = await run_waves(inventory, deploy, dry=True)  # one wave deep
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)            # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/dotfiles.py
```

The `dry=True` pass is one wave deep, and the role's **only** barrier *is* that
wave: the run parks on `barrier: Home → unknown until run`. Because the clone
destination and every link path are built from that read, the preview fakes no
request. A host outside `"Ubuntu"`/`"RedHat"` appears in no wave at all: the
family guard is the body's opening `if`.

**Run the program twice.** The second run must report no change anywhere: the
repository reads `already up to date` (no fetch, no pull) and every link reads
`already exists`. That is the migration's idempotence claim, and the offline
suite pins it on both families — with a documented bridge: the simulated clone
records no commit SHAs, so the tests seed equal local/remote tips before the
rerun; a real `git` resolves them on its own.

> **Shared demo host.** This role edits the *login user's own dotfiles*, and
> the link operation is `force=True`: a regular file standing where a symlink
> belongs is **replaced**. Check `ls -la ~` (and back up any real `~/.vimrc`)
> before running against a machine you use. To undo a real run:
>
> ```bash
> ssh <user>@<host> 'rm -f ~/.zshrc ~/.gitignore ~/.inputrc ~/.vimrc'
> ssh <user>@<host> 'rm -rf ~/Documents/dotfiles'
> ```
>
> Only remove links — restore any backup over a deleted real file afterwards.
> Nothing else on the host changes: no package, no service, no system file.

## 6. What it does

One deploy. Each barrier closes its own wave, and a wave with no records is not
appended — so the stream is **two waves on either pass and on either family**
(the role has no OS dispatch, so there is not even a per-family shape):

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `fact(server.Home)` | the role's one read: the login user's absolute home, which the `~` defaults are expanded against (D2). It leads, so a dry pass parks here, and a `None` answer skips the host |
| 1 | `git.repo` (clone, or switch/pull an existing checkout) → one `files.link(path, target, force=True, create_remote_dir=True)` per name, in `files` order | the whole task list (D3/D5). Applied in yield order within the wave, so the checkout lands before the links that point into it |

Two ordering facts are load-bearing:

* **There is no checkpoint.** Upstream ships no `handlers/main.yml`, so nothing
  notifies and a checkpoint would close an empty wave and report to nobody
  (design doc section 4.3). Converged and fresh runs have the *same* two waves —
  the shape never shrinks or grows.
* **The clone precedes the links inside one wave.** `run_waves` applies a wave's
  requests in yield order, so the `ln -s` targets exist by the time the links
  are made — no barrier is needed between them (unlike fluentd's D13 gate, whose
  follow-up *reads* a same-wave install; a symlink needs no target to exist at
  all, which is why even that does not force a split).

A host whose `host.family` is neither `"Ubuntu"` nor `"RedHat"` — Alpine, which
upstream's CI never exercises — returns before its first `yield`, so it emits no
requests, no barriers and no report lines at all.

## 7. Transcript

From `tests/roles/test_dotfiles.py::test_tree_snapshot_both_families`, against
a simulated Ubuntu host (and the Alpine skip host in the same inventory, absent
from every tree). Fresh host, first pass:

```text
(root)
  wave 0
    barrier: Home → /home/dev
  wave 1
    ubuntu: Ensure dotfiles repository is cloned locally [changed: /home/dev/Documents/dotfiles is not a repository, will clone from https://github.com/geerlingguy/dotfiles.git]
        $ git clone https://github.com/geerlingguy/dotfiles.git --branch master /home/dev/Documents/dotfiles
    ubuntu: Ensure .zshrc is linked  [changed: /home/dev/.zshrc missing, will create]
        $ ln -s /home/dev/Documents/dotfiles/.zshrc /home/dev/.zshrc
    ubuntu: Ensure .gitignore is linked [changed: /home/dev/.gitignore missing, will create]
        $ ln -s /home/dev/Documents/dotfiles/.gitignore /home/dev/.gitignore
    ubuntu: Ensure .inputrc is linked [changed: /home/dev/.inputrc missing, will create]
        $ ln -s /home/dev/Documents/dotfiles/.inputrc /home/dev/.inputrc
    ubuntu: Ensure .vimrc is linked  [changed: /home/dev/.vimrc missing, will create]
        $ ln -s /home/dev/Documents/dotfiles/.vimrc /home/dev/.vimrc
```

The rerun (after the commit-SHA bridge) — the same two waves, every status word
flipped, nothing else different:

```text
(root)
  wave 0
    barrier: Home → /home/dev
  wave 1
    ubuntu: Ensure dotfiles repository is cloned locally [no change: git repository /home/dev/Documents/dotfiles is already up to date]
    ubuntu: Ensure .zshrc is linked  [no change: link /home/dev/.zshrc already exists]
    ubuntu: Ensure .gitignore is linked [no change: link /home/dev/.gitignore already exists]
    ubuntu: Ensure .inputrc is linked [no change: link /home/dev/.inputrc already exists]
    ubuntu: Ensure .vimrc is linked  [no change: link /home/dev/.vimrc already exists]
```

The RedHat tree is the same modulo the host name — pinned separately in the
test, because that equality *is* the family-neutral claim.

> **Live-run note.** The example ran twice against the real Ubuntu demo host
> (`supervisor@192.168.0.181`, home `/home/supervisor`) with the
> `DOTFILES_OVERRIDES` narrowing. The dry pass parked exactly as pinned
> (`barrier: Home → unknown until run`); the first apply was the two-wave fresh
> shape verbatim — `git clone … --branch master ~/Documents/dotfiles` then the
> two `ln -s` links, every status `changed`, and no request needed root (D6).
> The rerun collapsed to the converged tree — `[no change: git repository … is
> already up to date]` (the clone's own tip matched the remote, so no pull) and
> `[no change: link … already exists]` on each name — with `readlink`
> confirming both symlinks and the checked-out branch `master` on the host.
> The home carried no regular file in place of any default name, so the
> force-replacement shape is proven only offline (the `rm -rf` + `ln -s` tree
> below). The host was restored fully afterwards: links removed, clone deleted.

Two more shapes are worth reading in the test file.
`test_regular_file_in_place_of_a_link_is_replaced`: a regular file at
`~/.vimrc` makes the one link request emit `rm -rf` then `ln -s` — the play's
probe + `state: absent` pair, living on as `force=True` (D3).
`test_unresolvable_home_skips_after_the_barrier`: with no home to resolve, the
barrier answers `None` and the stream ends there — wave 0 only, no clone, no
links, no error (D2).

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | The family guard is the body's opening `if` over `("Ubuntu", "RedHat")` — the CI matrix — even though the role has no OS dispatch and would run anywhere | reemote deploys branch on the declared inventory family, so an off-target host must emit nothing rather than run "anyway" unmodelled; Alpine is dropped rather than inventing an upstream path it never had |
| D2 | The `~` defaults are resolved against a `fact(server.Home)` read the play did not need | `git.repo` `shlex`-quotes its `dest`, so a literal `~/…` would not expand into a clone path; building every path from the resolved home keeps the destination and the link targets absolute and consistent. A host whose home cannot be resolved is skipped rather than linked against `~` |
| D3 | The `ls -F` probe + `state: absent` + `state: directory` + `state: link` quartet collapses into one `files.link(force=True, create_remote_dir=True)` per dotfile | the operation reads the `Link` fact, removes a non-symlink in place of the one it wants, and creates the parent — exactly the sequence the play spelled out, and idempotent by itself. The probe's `failed_when: false`/`changed_when: false` are subsumed: no separate `act` is emitted, so there is nothing to swallow |
| D4 | `repo_accept_hostkey` is carried but inert | reemote has no `known_hosts` primitive — `git.repo` dropped the `ssh-keyscan` host-key helper. The default is `false` and an `https` clone needs no host key; an `ssh://` repository relies on the login user's own `known_hosts` |
| D5 | `repo_version` maps onto `git.repo`'s `branch` | the operation clones when the destination is not yet a repository and switches/pulls when it is, which is what the Ansible `git` module's `version` does on the default path; `force: false` (upstream never discards local commits) matches `git.repo`'s default too |
| D6 | Every request stays unprivileged (`sudo=False`) | faithful to the play's `become: false` throughout; this is the rare role that elevates nothing, and the only one that needs no `privilege` story at all |
| D7 | Type validation moves to `DotfilesVars`, the family scope to the opening guard | a wrongly typed variable — or a `files` entry that is a path rather than a checkout-relative name — is a pydantic rejection at `resolve_vars` time, before any host is contacted |

## 9. Scoped out

* **Alpine and any other family.** Upstream ships no OS-specific code and its
  CI matrix is `ubuntu2204` + `rockylinux9`, so the migration targets exactly
  those two families; a generic role *could* run anywhere, but an untested
  family is guarded out rather than claimed (D1).
* **Host-key management.** No `known_hosts` entry is ever written for an
  `ssh://` repository — reemote has no primitive (D4). Operators pre-seed the
  login user's `known_hosts`, exactly as Ansible's default (`accept_hostkey:
  false`) required.
* **Discarding local changes.** Upstream passes no `force` to the `git` module;
  `git.repo` likewise never resets a dirty checkout — a conflicting local commit
  fails loudly rather than silently, in both tools.
* **Per-user loops.** The role manages *the connecting user's* home (or the
  `home` variable's). Distributing dotfiles to many users on one host is what
  the inventory — one entry per user/host — is for, exactly like upstream's
  `home` override.
* **The dotfiles themselves.** What lives in the checkout is the repository's
  business; the role clones it and links the named paths, dangling targets
  included (faithful to `file: state=link`).

--->
