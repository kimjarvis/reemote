# Action examples

Scripts under `examples/core/actions/` — runnable demonstrations of
[`action.Shell`][reemote.actions.Shell],
[`Script`][reemote.actions.Script] (also reachable as `server.script`),
[`WaitForConnection`][reemote.actions.WaitForConnection] and
`gather_action`, the escape hatch for acting
on servers outside the deploy model. Every script that reads the shared
inventory takes a required `--inventory` path (e.g.
`--inventory inventory.json`, validated up front with `validate_inventory`)
and runs on **every** family in it — Alpine, Ubuntu and RedHat alike. The
directory needs no supporting software, so `provision_actions.py` — the
standalone prerequisite/teardown program the examples import their
`--inventory` parser from — is a documented no-op: it loads and validates the
inventory and installs and removes nothing, because the examples undo their
own changes instead (see the capstone below). `action_shell`,
`action_shell_env` and `action_script` carry no guard at all: the commands are
POSIX and `files.put` rides the connection's scp channel, so there is nothing
to branch on (the de-guard-by-deletion case). Where a tool really is
family-specific the example picks it per family rather than skipping hosts —
`action_shell_sudo` sends `sudo` to Ubuntu/RedHat and passwordless `doas` to
Alpine, and `deploy_action_deploy` installs and hands back through
`dnf`/`apt`/`apk`. A static `when` guard does that for a deploy;
an action fan-out has no `when`, so those two scripts either group the host
list or carry one request per family. Two scripts contact
**no real host** — see [The in-deploy guard](#the-in-deploy-guard) and
[Waiting for connections after a reboot](#waiting-for-connections-after-a-reboot).
See the [Examples overview](../../examples.md)
for the shared "connects for real" warning and the error-reporting contract,
and the [Actions reference](../../actions.md) for the feature itself.

## Running a bespoke command

`action_shell` fans a command out across the whole inventory with
`gather_action` and inspects the [`Result`][reemote.actions.Result] dicts —
`exit_status`, `stdout`, `stderr`. Nothing about `uname -r` or `cat` is
family-specific, so no host-list filter is applied and no entry is reported as
skipped. It runs a command that succeeds
(`uname -r`) and one that fails (`cat` of an absent file, exit 1) to show that a
non-zero exit is **data in the Result, not an exception**: the caller decides
what a bespoke command's failure means.

::: action_shell
    options:
      members: []

## Elevating with sudo or doas

`action_shell_sudo` is the action analogue of the
[privilege demonstration](privilege.md): the same `privilege`
section — attached to the loaded entries per family, since the shared inventory
carries none — supplies the run-as user and, for sudo, the password, and the
call only asks to elevate. The escalator follows the host's family instead of
filtering the host list: `sudo=True` on the Ubuntu and RedHat hosts, the
passwordless `doas=True` the demo Alpine hosts ship on Alpine, since stock
Alpine has no `sudo` binary. Because one fan-out forwards one escalation flag,
`main` groups the hosts by escalator and gathers each elevated pass twice. It
runs `id` unprivileged (the login user) and elevated
(root), showing that the elevated path rides the raw-result privileged seam —
the command's own exit is data, but a *rejected credential* raises
[`PrivilegeError`][reemote.hosts.PrivilegeError]. A third pass runs
`printenv REEMOTE_ELEVATED` with an `env` mapping per group, proving the
prefix rides *inside* the elevation — `sudo env K=V cmd` and
`doas -n env K=V cmd` — where it is read back from the elevated process's
own environment.

::: action_shell_sudo
    options:
      members: []

## Running a staged script

`action_script` demonstrates `server.script` — the namespace alias of the
[`Script`][reemote.actions.Script] action — end to end: a deploy stages the
script with `files.put` (the action never transfers anything itself), then
`gather_action` runs it. The staged file has no executable bit, so the first
run falls back to `sh <path> <args>`; a `Shell` action adds `chmod +x` and the
same call then executes the file directly via its shebang. An explicit
`interpreter="sh"` with an `env` mapping overrides both branches — the
wrapper runs `<interpreter> <path> <args>` regardless of the bit, and the
staged script reads `SCRIPT_GREETING` from its environment. A final call
against an absent path shows that a missing file is an **error Result**
(exit 127 with a `server.script: no such file` message on stderr), not an
exception. Nothing here is family-specific — `files.put` rides the
connection's scp channel and `server.script`/`chmod` are plain POSIX — so
the deploy carries no `when` and the fan-out runs against the whole host
list, Alpine, Ubuntu and RedHat alike. A cleanup deploy in a `finally`
removes the staged script again, so the run leaves no residue.

::: action_script
    options:
      members: []

## Waiting for connections after a reboot

`action_wait_for_connection` demonstrates
[`WaitForConnection`][reemote.actions.WaitForConnection]: the wait that
re-establishes SSH connections after a reboot, so the next deploy starts only
once every selected host is reachable. It contacts **no real host** — an
example must not reboot the shared demo machines — and the wait needs only two
seams of a transport: `aclose` to drop the stale pre-reboot connection, then
`connect` as the attempt. So the script subclasses `Host`, overrides `connect`
to lose a fixed number of tries and then succeed, and waits on that stand-in
fleet, one host per family. The fan-out's own `tags` keyword selects among
them, `timeout`/`retry` bound the poll, and a stand-in that never comes back
shows the fatal `ConnectionTimeoutError` — no real host, and no routable
address, is involved in either pass. The full **deploy → reboot → wait →
deploy** recipe is in the script's docstring.

::: action_wait_for_connection
    options:
      members: []

## The in-deploy guard

`action_in_deploy_guard` demonstrates the rule that an
action cannot run inside a deploy: a generator that calls `gather_action` raises
`ActionInDeployError` at the call site. It reads the inventory named by
`--inventory` but carries no family guard — the in-deploy check fires while the
generator is
drained, before any `when` skip is considered, so a guard would only be
decoration and the outcome is the same on every family.
This script needs **no real host** — the guard fires during prepare, before any
fact is gathered or connection opened — so it runs offline and treats the error
as the expected outcome. With no host in the inventory at all it falls back to
one throwaway entry, which the guard reaches before the transport does.

The three reasons the guard gives are properties of `run()`'s two-phase model,
not of the deploy model: on the `run_waves` barrier path a body is pulled once,
so the re-invocation and plan-phase-pairing arguments fall away. The *behaviour*
still holds — the wave loop keeps the `ContextVar` set around every pull, so a
direct `gather_action` raises here too — but an action is no longer confined to
outside a deploy: its sanctioned in-body form is `yield act(Shell, ...)`,
demonstrated in
[An `act` probe whose result is data](waves.md#an-act-probe-whose-result-is-data).

::: action_in_deploy_guard
    options:
      members: []

## Deploy, action, deploy

`deploy_action_deploy` is the capstone, mirroring
[`two_deploy_split`](composition.md#splitting-a-fact-dependent-deploy-in-two): install
nginx (deploy 1), probe it with the bespoke action `nginx -v` (between deploys),
then configure it only where the probe succeeded (deploy 2). The install
deploy yields one request per family — `dnf` and `apt` elevated with `sudo`,
`apk` with the passwordless `doas` the demo Alpine hosts ship, each gated by its
own static `when` — so every host installs with the manager it has rather than
being skipped. The probe then fans out over the WHOLE host list (an action has no
`when`, and nginx is now everywhere), and the staged put runs on every host the
probe found nginx on. The second deploy
is built by a factory closing over the frozen `Result` dict, so its branch is a
pure function of static input and the determinism guard holds — the action
analogue of the two-deploy fact split. `--check` stops after a dry plan of the
install; without it the run is unchanged. A cleanup deploy in a `finally`
hands nginx back — unit stopped and disabled through
`systemd.service`/`openrc.service`, the staged config removed with
`files.file`, the package transaction reversed with `present=False` through
the same per-family guards — so the run leaves no residue.

On the barrier path the whole deploy/action/deploy sequence collapses to one
stream: the `nginx -v` probe becomes `result = yield act(Shell, command="nginx
-v")` inside the body and the configure branch reads `result["exit_status"]`
there — see
[An `act` probe whose result is data](waves.md#an-act-probe-whose-result-is-data)
(`examples/core/waves/barrier_act.py`). This script keeps the three-step
shape for the `run()` path, where a direct `gather_action` inside a body still
raises and running the action *between* cycles is the legitimate way to keep the
plan fully previewable.

::: deploy_action_deploy
    options:
      members: []
