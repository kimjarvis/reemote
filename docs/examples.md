# Examples

<!---

Runnable showcase scripts living in `examples/` — *usage* demonstrations
through the public API only, never part of the library. The tree is split in
three: `examples/modules/<namespace>/` holds one script per fact or operation
of a library module (currently `pip` and `postgresql`),
`examples/core/actions/` holds [action](actions.md) demonstrations (bespoke shell,
staged scripts, connection waits), and
`examples/core/<topic>/` holds scenario scripts — `composition/`,
`connectors/`, `environment/` and `privilege/` — that cross module boundaries.
Each explanation
on the pages below is the example module's **own docstring**, rendered with
mkdocstrings, so the script stays the single source of truth: update the
docstring and the page follows.

The documentation mirrors that directory layout — one page per examples
sub-directory. Pick a page from the navigation, or start from this table:

| Examples directory | Documentation page |
| --- | --- |
| `examples/core/actions/` | [Action examples](examples/core/actions.md) |
| `examples/core/privilege/` | [Privilege demonstrations](examples/core/privilege.md) |
| `examples/core/composition/` | [Composing deploys](examples/core/composition.md) |
| `examples/core/connectors/` | [Connector demonstrations](examples/core/connectors.md) |
| `examples/core/environment/` | [Task environments](examples/core/environment.md) |
| `examples/core/waves/` | [Wave demonstrations](examples/core/waves.md) |

!!! warning "The operation examples connect for real"

    Every script on these pages uses the *default* `Host.from_inventory`
    factory and an inventory of real machines. Examples that read the shared
    `inventory.json` parse it from the current working directory and validate it
    up front with `validate_inventory`; examples revised to the `--inventory`
    convention (such as the
    [action](examples/core/actions.md) demonstrations) take
    the inventory file named by `--inventory` (e.g. `inventory.json`) instead.
    The default guard for the shared-inventory scripts
    is `is_redhat` (`host.family == "RedHat"`), keeping every
    gather and request on the RedHat-family hosts and
    skipping hosts in other families with a visible reason. The
    [`composition` demonstrations](examples/core/composition.md)
    (which take their manager, escalator and init system from the static
    `host.family` — `dnf`/`apt`/`apk`, `sudo` versus `doas`, `systemd.service`
    versus `openrc.service` — so all three families do real work in every
    scenario and the guard that remains is a stable `is_supported` predicate
    over those families), the
    [`privilege` demonstrations](examples/core/privilege.md)
    (built on the standalone `provision_privilege.py --inventory inventory.json
    --present True` bracket, which installs sudo on the Alpine hosts whose image
    omits the binary — the login-user passwordless rule every single-flag demo
    elevates under is cloud-init's own, present on all three families, while
    the chained demo's middle `sudo` runs as root and gets the stock root
    grant back from a `sudoers.d` drop-in on Alpine — doas and its grant on
    Ubuntu, and the password-carrying `reemote_su_demo` account everywhere, with
    `--present False` removing exactly that again — the sudo one running on
    every family, the doas one guarded on `supports_doas`
    because no Enterprise Linux repository carries the package, the su one
    elevating to that account on every family and contrasting `su` with
    `sudo -u` under a non-root `sudo_user`, and `privilege_combined.py`
    chaining `sudo` around `su` and adding `doas` as the outermost link where a
    doas exists — each attaching its `privilege` section, a plain-text password
    for sudo, su and the combined chain and only a run-as user for doas, to the
    loaded entries it elevates on) and
    the [`action` examples](examples/core/actions.md) (which run on every family:
    the POSIX ones carry no guard at all, and the family-specific ones pick the
    tool each host has — sudo or doas, dnf, apt or apk — instead of filtering
    the host list) follow the same convention — so running one opens
    real asyncssh connections: first read-only for the `dry=True` plan,
    then executing the apply phase. Edit the inventory (or keep only the
    dry run) to point at your own machines before executing them. The
    pytest suite never touches the network: it injects the test
    framework's `SimulatedHost` via `run`'s `host_factory`.

    The one exception is
    [`composed_family_tag_roles`](examples/core/composition.md#family-and-tag-roles-from-inventory-data),
    which does the same injection — it runs entirely in memory against
    `SimulatedHost`, so it opens no connection and needs no real hosts. The
    [`environment_apt_proxy`](examples/core/environment.md#installing-a-package-through-a-proxy)
    demonstration does too, for the same reason: its point is the rendered
    command text, which the in-memory path produces unchanged. Its directory
    also holds
    [`environment_family_env`](examples/core/environment.md#setting-one-environment-for-every-familys-package-manager),
    a real-transport demonstration that hands one environment to every
    family's package manager over SSH. Every
    [`wave` demonstration](examples/core/waves.md) used to run in
    memory the same way; they now drive the real inventory hosts over SSH
    like the rest of the corpus — each installs its own demo packages
    (`nginx` or `jq`) with the family's own manager, escalator and init
    system, a cleanup deploy in a `finally` undoes every change it made, and
    the directory's `provision_waves.py` brackets the sweep as a read-only
    preflight and residue check (`--present True` before the examples,
    `--present False` after; the examples need no supporting software).

    The [`action_in_deploy_guard`](examples/core/actions.md#the-in-deploy-guard)
    example also opens no connection, though it uses the default factory and a
    real-looking inventory: the in-deploy guard fires during prepare, before
    any fact is gathered, so it runs offline and treats the
    `ActionInDeployError` as the expected outcome. An inventory with no host at
    all falls back to one throwaway entry, because the guard aborts before the
    host is ever reached. The
    [`action_wait_for_connection`](examples/core/actions.md#waiting-for-connections-after-a-reboot)
    example reads no inventory at all: waiting for a reboot would take down a
    shared demo host, so it stands in a `Host` subclass whose `connect` loses a
    fixed number of tries and then succeeds, and the fatal
    `ConnectionTimeoutError` it also shows comes from a stand-in that never
    returns. Both are in `tests/core/test_examples.py`'s offline roster.

    The [`docker_files`](examples/core/connectors.md) connector
    demonstration also needs no SSH host, but it is *not* in-memory: it
    keeps its own inline inventory of local containers instead of reading
    the shared `inventory.json`, and starts a real local container, so it
    needs a `docker` (or `podman`) CLI
    with a reachable daemon on the control machine, and each run commits a
    new image (the dry run included).

Each real-host script also owns its *error reporting*, because the library is
CLI-free and only raises: `main` catches the typed errors a run can produce —
[`HostConnectionError`][reemote.hosts.HostConnectionError] for a host that
cannot be reached, [`PrivilegeError`][reemote.hosts.PrivilegeError] for a
rejected elevation, [`CommandError`][reemote.hosts.CommandError] for a command
that exits non-zero — including its
[`CommandNotFoundError`][reemote.hosts.CommandNotFoundError] subclass when the
command is not installed on the host — plus
[`OperationError`][reemote.core.OperationError] when an operation's
prerequisites are not met (a `server.timezone` request on a non-systemd host),
[`WaitTimeoutError`][reemote.commands.WaitTimeoutError]
in the `server` wait operations and [`InventoryError`][reemote.hosts.InventoryError]
(together with Python's own `OSError`/`json.JSONDecodeError` for the file
itself) in every JSON-inventory SSH example — they all read their inventory from
a JSON file — prints the
message on stderr and exits non-zero. The
message already names the host and, for a failed command, the credential-free
command text and its stderr, so a failing run reports the reason instead of a
Python traceback.

The [action](actions.md) examples follow the same contract with one difference:
a bespoke command's own non-zero exit is **data in the
[`Result`][reemote.actions.Result]**, not a raised `CommandError` — only
library-level failures (`HostConnectionError`, `PrivilegeError`,
`ConnectionTimeoutError`) raise. The in-deploy guard example catches
[`ActionInDeployError`][reemote.actions.ActionInDeployError] as its *expected*
outcome and exits zero, and the connection-wait example likewise treats the
[`ConnectionTimeoutError`][reemote.actions.ConnectionTimeoutError] of a host that
never comes back as its expected demonstration — on a stand-in, since that
script contacts no real host at all.

--->