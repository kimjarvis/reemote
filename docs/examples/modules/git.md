# Module examples: git

Scripts under `examples/modules/git/` — one per fact or operation of the
[`git`](../../modules/git.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The provisioning helper (`provision_git.py`) is not rendered here — it is the
standalone prerequisite and teardown program, not a per-fact demonstration. It
is run separately from the examples with a required inventory file
(`--inventory`, `-i`, help "inventory file", no default) and a boolean desired
state (`--present`, `-p`): `--present True` (also `-p=True`) provisions git,
and `--present False` (also `-p=False`) uninstalls it and returns the hosts to
their pre-provision state. The scripts below assume git is already present on
their hosts and do not provision it themselves; they only import utility
functions such as `inventory_parser()` from the helper.

Because no demo host ships a usable `git` binary and the module deliberately
drops pyinfra's `requires_command` gating, a missing `git` exits 127 and raises
`CommandNotFoundError` when a probe reaches it unmasked: the repo-scoped facts
guard on their directory first (a missing directory short-circuits to the
fact's empty answer), and `GitBranch`, `GitConfig`'s repo-local read,
`GitIsRepo`, `GitRemoteUrl`, `GitStatus`, `GitSubmodule`, `GitTag` and
`GitTrackingBranch` let that exit 127 reach `run_shell`. `GitHeadDetached` (an
`if` compound), `GitLocalCommit` (trailing `|| true`), `GitRemoteBranchCommit`
(pipeline into `head -n1`) and `GitConfig`'s global/system reads (`|| true`)
tolerate missing git as `None`/`[]`, and `GitSshKeyConfigured` probes `ssh`
rather than `git` (so a missing `ssh` is what raises). The helper
installs the `git`
package with each family's own package manager — `apt.packages` under
`sudo=True` on Ubuntu, `dnf.packages` under `sudo=True` on RedHat, and
`apk.packages` under `doas=True` on the sudo-less Alpine host — so all three
families are supported, no example filters them out, and every inventory host
is contacted. Each install request is idempotent on its family's
installed-packages fact: a host that already has git plans no change and sends
nothing. Deprovisioning (`--present False`) reverses exactly that
installation — purging the deb on Ubuntu, removing the RPM on RedHat and
deleting the apk on Alpine — fact-gated on the same installed-packages fact and
leaving repositories, checkouts, worktrees and config the examples created
alone.

The operation examples below are self-restoring: `main`
runs a `finally` cleanup deploy that removes the temporary repositories and
worktrees they create under `/tmp`, so a run leaves the hosts as the sweep
found them, and each takes `--check` to stop after the dry plan. A cleanup
failure never replaces the deploy's own error, and exits non-zero only when the
deploy itself succeeded. The read-only fact-gathering examples leave the hosts
unchanged.

The read-only fact-gathering examples (`git_git_branch.py` reading
`GitBranch`, `git_git_config.py` reading `GitConfig`,
`git_git_head_detached.py` reading `GitHeadDetached`, `git_git_is_repo.py`
reading `GitIsRepo`, `git_git_local_commit.py` reading `GitLocalCommit`,
`git_git_remote_branch_commit.py` reading `GitRemoteBranchCommit`,
`git_git_remote_url.py` reading `GitRemoteUrl`,
`git_git_ssh_key_configured.py` reading `GitSshKeyConfigured`,
`git_git_status.py` reading `GitStatus`, `git_git_submodule.py`
reading `GitSubmodule`, `git_git_tag.py` reading `GitTag`, and
`git_git_tracking_branch.py` reading `GitTrackingBranch`, each over
`gather_fact`) are not rendered here — they read a single fact, and the
facts themselves are documented on the
[`git` module page](../../modules/git.md). Each reads the inventory file named
by `--inventory` (for example `--inventory inventory.json`, validated up front
with `validate_inventory`). Several exercise the facts' optional arguments:
`git_git_config.py` gathers the login user's global scope (no `repo`),
`system=True` and a repository's `--local` scope with `repo=REPO`;
`git_git_local_commit.py` gathers the default `HEAD` ref and an explicit
`ref="master"`; `git_git_remote_branch_commit.py` gathers the remote `HEAD`
(branch omitted) and an explicit branch; `git_git_remote_url.py` reads both
the fetch URL and the push URL (`push=True`); and
`git_git_ssh_key_configured.py` probes once with defaults and once with
explicit `user="git"` and `timeout=10`.

## Managing a git config item

The configuration operation: `git.config` mirrors the baseline's `git.config`,
ensuring a git configuration item at the repository, user or system level.
It reads the [`GitConfig`][reemote.modules.git.git.GitConfig] fact for the
current value list of the key, so a single-valued key is written only when
its list is not exactly `[value]` and a `multi_value` key only when `value`
is absent from the list — otherwise the request is a no-op reporting
`git config <key> is set to <value>`. For a `repo` scope the baseline reads the
existing config only when `repo/.git` is a directory, so the operation probes
that gate first; with no `repo` it targets the login user's `--global` (or,
with `system=True`, `--system`) config. Setting a repository's `--local`
config or the `--system` config often needs root or the repository owner, so
the request can ride under `sudo`.

The script assumes git is already provisioned (run
`provision_git.py --inventory inventory.json --present True` first) and reads
its targets from `--inventory`. It clones the public
`https://github.com/octocat/Hello-World.git` demo repository into
`/tmp/reemote-git-config-repo` with `pull=False`, then works on that checkout's
`--local` scope: sets `user.name` to `Kim Jarvis` twice (the second is an
apply-phase no-op), rewrites it to `Reemote Example` (the differing-value
branch), and adds the checkout path to `safe.directory` with
`multi_value=True` twice (the second is a no-op because the value is already
present). The reads and writes are unprivileged because the clone lives under
the login user's own `/tmp`. `--check` prints the dry plan and stops; a
`finally` cleanup deploy deletes the temporary repository with
`files.directory(present=False)`, which also discards its local config, so the
host comes back as found.

::: git_config
    options:
      members: []

## Cloning or updating a repository

The repository operation: `git.repo` mirrors the baseline's `git.repo`, cloning a
fresh repository or reconciling an existing one. It branches on whether
`dest/.git` is a directory (read through a git-local directory probe), so an
absent repository yields one `git clone` command carrying `branch` and
`depth`, while an existing one reconciles `origin` against `src` (writing
`git remote set-url origin <src>` only when the current
[`GitConfig`][reemote.modules.git.git.GitConfig] URL differs), switches
branch when the requested one differs from
[`GitBranch`][reemote.modules.git.git.GitBranch] (a `git fetch` followed by
a `git checkout`) and — when `branch` names a tag
([`GitTag`][reemote.modules.git.git.GitTag]) — detaches HEAD onto it and
skips the pull. Otherwise `pull` (default `True`) compares
[`GitLocalCommit`][reemote.modules.git.git.GitLocalCommit] against
[`GitRemoteBranchCommit`][reemote.modules.git.git.GitRemoteBranchCommit] and
issues one `git pull` only when the two differ (the baseline's `skip_pull`); a
remote reset always pulls because the cached remote tip was gathered against
the old origin. `depth`, `rebase`, `fetch_tags` and `force` land on the verbs
they apply to, and `update_submodules` (with `recursive_submodules`) always
appends `git submodule update --init` at the end. Every command writes under
`dest`, so the request can ride under `sudo` when the login user cannot write
there. The baseline's `user`/`group` options, its `ssh_keyscan` preflight and its
leading `files.directory` ensure-directory step are deliberately dropped; the
clone therefore names `dest` itself instead of cloning into `.` from inside a
pre-created directory.

The script assumes git is already provisioned and reads its targets from
`--inventory`. Against the public
`https://github.com/octocat/Hello-World.git` demo repository it clones a full
checkout into `/tmp/reemote-deploy` on `master` with `pull=False` and repeats
it with default `pull=True` (an up-to-date no-op), switches to `test` with
`fetch_tags=True` and `force=True`, re-points `origin` to
`https://github.com/octocat/Hello-World` (without `.git`) and pulls with
`depth=1`, `rebase=True` and `force=True` then repeats as a no-op, runs both a
recursive and a non-recursive submodule update (`pull=False`), and clones a
second shallow checkout into `/tmp/reemote-deploy-shallow` with `depth=1` and
no branch followed by a converged repeat. That exercises every reconcile
branch — clone, no-op, branch switch, origin reconciliation with forced pull,
submodule variants and shallow default-branch clone. Every path is under the
login user's `/tmp`, so no request is elevated. `--check` prints the dry plan
and stops; a `finally` cleanup deploy removes both checkouts with
`files.directory(present=False)`.

::: git_repo
    options:
      members: []

## Requiring an existing checkout without remote updates

The guarded repository operation: `git_repo_local_update.py` first bootstraps
`/tmp/reemote-local-update` with a full clone on `master` (`pull=False`), then
yields `git.repo` requests with `clone=False` and `update=False`. `clone=False`
means the checkout must already exist; `update=False` means an existing checkout
is not reconciled with `src`, fetched or pulled, although an already-local
branch or tag can still be checked out. An explicitly requested submodule update
remains independent and still yields `git submodule update --init [--recursive]`.
Because the bootstrap has already created the `master` checkout with its
remote-tracking refs, the guarded requests require `master` twice as no-ops,
switch to the already-fetched local `test` branch and repeat it as a no-op,
switch back to `master`, and run a recursive submodule update without contacting
the remote. A missing destination with `clone=False` raises `OperationError`
during prepare. The script assumes git is already provisioned and reads its
targets from `--inventory` (validated up front with `validate_inventory`);
`--check` probes the bootstrap with a read-only dry plan, reports any host where
the checkout is not present at `master` and skips the guarded plan, and never
creates or removes the checkout. A `finally` cleanup deploy deletes
`/tmp/reemote-local-update` with `files.directory(present=False)`.

::: git_repo_local_update
    options:
      members: []

## Managing a linked git worktree

The worktree operation: `git.worktree` mirrors the baseline's `git.worktree`,
managing a linked working tree — creating it from a main repository, pulling
it, or removing it with `present=False`. It branches on the tree's existence
(read through a git-local directory probe), so an absent but wanted tree
yields one `git worktree add` command (carrying the `new_branch`/`detached`,
`force` and `commitish` options). When present and wanted, it pulls the tree
unless `pull=False`; a tree with neither a tracking branch nor an explicit
`from_remote_branch` reports that it is not linked to one, and one already at
its remote tip (the baseline's `skip_pull`) is an up-to-date no-op.
`assume_repo_exists` skips the `repo/.git` validity probe, and creating or
removing a tree writes under the repository's `.git`, so the request can ride
under `sudo` when the login user cannot write there. The script assumes git is
already provisioned and reads its targets from `--inventory`. Its deploy opens
with a `git.repo` request cloning the public
`https://github.com/octocat/Hello-World.git` demo repository into
`/tmp/reemote-app` on `master` (`pull=False`), and every subsequent
`git.worktree` request passes `assume_repo_exists=True` because that clone
opens the same deploy and creates the repository before the worktree commands
run; it then adds a `hotfix` worktree at
`/tmp/reemote-app-hotfix` on a new branch and repeats it (apply-phase no-op
`pull is disabled`), requires the existing tree with default `pull=True` (no
tracking branch, so not linked), pulls it from `("origin", "test")` with
`rebase=True` (`git pull --rebase origin test`) and repeats that as an
up-to-date no-op, and adds a detached worktree at `/tmp/reemote-app-detached`
pinned to `master` with `detached=True`, `force=True` and `pull=False` then
repeats it as a no-op — exercises add, no-op, not-linked, pull, skip-pull and
detached/force branches. `--check` prints the dry plan and stops; a `finally`
cleanup deploy removes both worktrees with `present=False, force=True` and then
deletes `/tmp/reemote-app` with `files.directory(present=False)`, leaving the
hosts as found.

::: git_worktree
    options:
      members: []
