# Task environments

Scripts under `examples/core/environment/` — scenarios that cross
module boundaries to show the [`op`][reemote.core.op] meta-parameter
`env`, the operation counterpart of the `env` keyword the
[actions](../../actions.md) take and the equivalent of Ansible's
task-level `environment:`. Where the
[privilege demonstrations](privilege.md) control *who* runs a command, these
control *what the command sees*: variables set in the environment of the
process the operation starts on the target.

The value is normalized to a sorted tuple of `(key, value)` pairs on the
request — so a plain dict stays hashable and `compose(dedupe=True)` can key on
it — and rendered by the same helper the actions use, so the quoting cannot
drift between the two paths. It is placed *innermost*, inside the
`doas`/`sudo`/`su` wrappers, because `sudo` resets the caller's environment: a
prefix applied outside the escalation would be dropped before the command ran.
Only the two non-shell descriptor kinds ignore it — a
[`TransferCommand`][reemote.commands.TransferCommand] rides the scp channel and
a [`WaitCommand`][reemote.commands.WaitCommand] polls a fact, so neither starts
a process — and the values appear in the log, since an environment entry is
command text rather than a credential. See
[Core: `op`](../../core.md) for the meta-parameter and
[Drivers](../../drivers.md) for the rendering.

The directory's `provision_environment.py` is the standalone, non-rendered
bookend a sweep calls before and after the examples: a required
`--inventory`/`-i` (help "inventory file", no default) and a required boolean
`--present`/`-p` (`True` provisions, `False` uninstalls and restores). It
installs nothing — the `env` meta-parameter is request state, not software,
and every scenario drives operations reemote already ships — so both
directions are explicit no-ops that contact no host. The examples assume that
state, import only its `inventory_parser`, and undo their own changes; every
script here takes `--inventory inventory.json`.

## Installing a package through a proxy

An nginx package that has to come from a third-party repository on a host that
reaches the internet only through a proxy: `apt.repo` adds the sources entry
and refreshes the index, `apt.packages` installs nginx, and each request
carries the proxy variables. The scenario shows all three shapes of the rule at
once — the request's spool upload takes no prefix (it is a transfer), its
install and refresh do (they are shells), and the following unguarded request
installs `curl` with no environment at all.

The script runs **entirely in memory**: it injects the test framework's
`SimulatedHost` through `run`'s `host_factory`, so it needs no reachable host,
and it asserts the rendered command text — which is the same `command_shell`
output the real transport sends — rather than any package state. Its `is_ubuntu`
(`host.family == "Ubuntu"`) guard keeps the `apt` work on Ubuntu hosts, and the
host list it reads from the inventory file named by `--inventory` (validated up
front) is narrowed to one host per family, so the command count it asserts
holds however many servers that file lists. See the
[Examples overview](../../examples.md) for the shared error-reporting contract
every script follows.

::: environment_apt_proxy
    options:
      members: []

## Setting one environment for every family's package manager

The same meta-parameter on all three OS families in one deploy: the script
branches on `host.family` — static inventory data, so the prepare and apply
phases reach the same dispatch — and hands one environment to `apt.packages`
on Ubuntu, `dnf.packages` on the RedHat family and `apk.packages` on Alpine.
The value is `LC_ALL=C`, a genuinely effective pin (the package managers print
their messages in the C locale), plus a note whose value carries spaces, so
the rendered prefix shows the per-entry quoting every value goes through.
Every install command wears the prefix *inside* its escalator (`sudo env ...`,
`doas -n env ...`); each host's second request removes the package again with
no environment — the contrast the log shows, and the self-undo — and after the
run the script reads each family's installed-package fact on that family's
hosts alone (mixing families in one `gather_fact` would fail on the listing
command's absence) to assert the removal converged. Unlike the proxy
demonstration this one opens real SSH connections: it runs on every host the
inventory names and does not narrow the roster.

::: environment_family_env
    options:
      members: []
