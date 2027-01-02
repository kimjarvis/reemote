# Hosts and the inventory

Hosts and their SSH information are specified as a simple *inventory*: a list
of dictionaries, each describing one host. Every entry must carry at least a
`host` (its name), a `family` (its OS family, one of `RedHat`, `Ubuntu` or
`Alpine`) and a `connection` (the SSH connection data); `privilege`,
`tags` and `roles` are optional and any extra keys are preserved. The
inventory is the parameter the library functions accept;
[`Host.from_inventory`][reemote.hosts.Host.from_inventory]
materializes each entry into a [`Host`][reemote.hosts.Host] whose
`connection` data reaches both operations
([`send_command`][reemote.drivers.send_command]) and facts (each `process`).

The inventory is validated with pydantic before any host is materialized.
Each entry is checked against the [`InventoryEntry`][reemote.hosts.InventoryEntry]
schema — `host`, `family` and `connection` are required, `privilege`,
`tags` and `roles` optional, and unrecognised keys are allowed (they land in
`Host.extra`).
[`validate_inventory`][reemote.hosts.validate_inventory] checks a whole
inventory up front (it must be a list of dictionaries), and
[`run`][reemote.drivers.run] calls it before building any host, so a
malformed inventory raises [`InventoryError`][reemote.hosts.InventoryError]
rather than failing later over SSH.

`SimulatedHost` is part of the *test framework*, not of the inventory or the
library: it lives in `tests/simulated_host.py` and is the in-memory stand-in
holding the state facts read (`packages`, `links`) and the mutations commands
apply (`execute_command`), which is what makes the "fresh fact cache per
lockstep step" property observable. The library never imports or constructs
it; tests inject it via `run`'s `host_factory` argument and it overrides the
seams [`send_command`][reemote.drivers.send_command] and the facts otherwise
use to run over a real asyncssh connection. A plain
[`Host`][reemote.hosts.Host] built from a real inventory entry connects over
asyncssh instead: it opens a connection lazily from its `connection` data,
runs each command with `run_shell`, copies IO-like sources to the host with
[`upload_file`][reemote.hosts.Host.upload_file] and remote files into IO-like
destinations with [`download_file`][reemote.hosts.Host.download_file] (both
asyncssh's scp, via a temporary local file — the seams
[`files.put`][reemote.modules.files.files.put]'s non-shell
`PutCommand` and
[`files.get`][reemote.modules.files.files.get]'s
`GetCommand` ride), and
`run` closes the connection when it finishes.

When a host cannot be reached, [`Host.connect`][reemote.hosts.Host.connect]
wraps the underlying transport failure — an `OSError` (reset, timeout,
unreachable) or an `asyncssh.Error` (host-key or authentication rejection) —
in a single [`HostConnectionError`][reemote.hosts.HostConnectionError] naming
that host, so callers never have to catch asyncssh internals or read a raw
transport traceback. The message stays generic (which host, or hosts, could
not be reached); the original error is still available as `__cause__` for
diagnosis. Because [`run_prepare`][reemote.drivers.run_prepare] connects the
whole inventory concurrently, it collects the per-host failures and merges them
into one aggregate naming every unreachable host, rather than surfacing only
the first to fail.

## SSH connection options

The `connection` mapping keeps asyncssh's own key names, so a curated set of
`asyncssh.connect` options is forwarded verbatim. The target address may be
given as `address` (or `host`/`hostname`), the login name as `username` (or
`user`), and a single client key as the `key_path` shorthand for
`client_keys`. Path-valued options have `~` expanded.

| Option | Purpose |
|---|---|
| `port` | TCP port to connect to |
| `username` / `user` | Login name |
| `password` | Password authentication |
| `key_path` | Single client private key (shorthand for `client_keys`) |
| `client_keys` | Client private keys (list) |
| `passphrase` | Passphrase for encrypted keys |
| `identities` | Certificates/identities to present |
| `agent_path` | SSH agent socket (`None` uses the default) |
| `agent_forwarding` | Forward the agent to the remote host |
| `config` | OpenSSH config file path(s), or `True` for the default |
| `known_hosts` | Known-hosts file path(s); `None` skips host key checking |
| `proxy_command` | Jump-host `ProxyCommand` string |
| `tunnel` | Bastion tunnel, as `"[user@]host[:port]"` or a connection |
| `kex_algs` / `encryption_algs` / `mac_algs` / `server_host_key_algs` | Algorithm pinning for compliance or legacy servers |
| `preferred_auth` | Auth method order, e.g. `["publickey", "password"]` |
| `login_timeout` | Auth window in seconds |
| `keepalive_interval` / `keepalive_count_max` / `tcp_keepalive` | Dead-peer detection |

Anything asyncssh supports that is not first-class above — GSSAPI, X.509,
socket plumbing, rekeying and the like — can still be passed through the
`asyncssh_connect_kwargs` mapping, which is merged last and may override the
options above, for example:

```python
{
    "host": "web1",
    "family": "Ubuntu",
    "connection": {
        "address": "192.168.0.240",
        "username": "admin",
        "proxy_command": "ssh -W %h:%p bastion",
        "known_hosts": None,
        "asyncssh_connect_kwargs": {"family": 0, "local_addr": ("10.0.0.5", 0)},
    },
}
```

### Forbidden options

A few asyncssh options are *expressly forbidden* rather than merely omitted
from the curated list: an inventory that requests one raises
[`InventoryError`][reemote.hosts.InventoryError] instead of the option being
silently dropped or passed on to asyncssh.

`kbdint_auth` (keyboard-interactive authentication) is forbidden. It produces
interactive challenge/MFA prompts, which asyncssh's non-interactive channels
cannot answer, so reemote does not support keyboard-interactive auth at all.
The rejection also covers the `asyncssh_connect_kwargs` passthrough — because
that mapping is merged last and could otherwise override the curated options, a
forbidden key cannot be smuggled through it either. The forbidden set is defined
by `_FORBIDDEN_OPTIONS` in `reemote.hosts` and is checked by
`_connect_options` before any connection is attempted.

## Connectors

The `connection` mapping may also select an alternative transport with a
`connector` key. The default `"ssh"` builds a plain
[`Host`][reemote.hosts.Host] (see [the ssh connector](connectors/ssh.md)
for its connection options); `"docker"` builds a
`DockerHost`, which drives a local
Docker/Podman container through the very same seams (shell, transfers,
close) — see [the docker connector](connectors/docker.md) for its connection
options and container lifecycle. Any other connector value raises
[`InventoryError`][reemote.hosts.InventoryError]. The dispatch applies only
to the default `Host.from_inventory` factory; a subclass factory (such as
the test framework's `SimulatedHost.from_inventory`) always builds its own
class.

## Family and tags

`family` and `tags` are static values a deploy script reads off the
materialized [`Host`][reemote.hosts.Host] to branch per host:

- `family` — the OS family the host belongs to, one of `RedHat`, `Ubuntu` or
  `Alpine`, exposed as `host.family`. It is required by the schema, so a script
  can pick the module a family uses (`apt`, `dnf`, `apk`) before gathering a
  single fact.
- `tags` — an unordered list of strings, exposed as `host.tags` (empty when
  unset). Any number of labels fits one host, so a tag covers what a single
  grouping string used to.

```python
{
    "host": "web1",
    "family": "Ubuntu",
    "connection": {
        "address": "192.168.0.240",
        "username": "admin",
        "key_path": "/home/kim/.ssh/id_ed25519",
    },
    "tags": ["ubuntu_host", "web"],
}
```

Both come from the inventory, so a deploy generator can select work by
host name, family or tag:

```python
def deploy(host):
    if host.name == "web1":
        yield from role_web(host)
    if host.family == "Ubuntu":
        yield from role_apt_install_nginx(host)
    if "ubuntu_host" in host.tags:
        yield from role_apt_install_nginx(host)
```

The one classifier the inventory format used to carry — `group` — is no longer
supported. An entry that still has it raises
[`InventoryError`][reemote.hosts.InventoryError] naming the key rather than
silently landing in `Host.extra`, so a stale inventory fails with the reason
instead of branching on an attribute that no longer exists.

## Role variables: `roles`

An entry may carry an optional `roles` mapping, keyed by role name, holding that
role's variables under the bare field names of its model — the channel
[`resolve_vars`][reemote.rolevars.resolve_vars] binds. The schema claims the key,
so role variables never land in `Host.extra` and no key prefix is needed:

```python
{
    "host": "web1",
    "family": "Ubuntu",
    "connection": {"address": "192.168.0.240", "username": "admin"},
    "roles": {"apache": {"listen_port": 8080}, "docker": {"edition": "ce"}},
}
```

Each nested mapping is its own namespace, so several roles' variables sit side by
side in one entry without collision, and a role name the program never resolves
is simply unused. See [Role variables](rolevars.md) for how resolution works.

## Privilege: sudo, su and doas

An entry may carry an optional `privilege` mapping holding elevation settings.
Six keys are recognised:

- `sudo_user` — the run-as user the driver passes to `sudo -u` (since `sudo`
  defaults to `root`, a `sudo_user` of `root` collapses to a bare `sudo`) — and
  `sudo_password`, the sudo password. Both apply only when an operation is
  flagged `sudo=True`.
- `su_user` — the target of a *default* `su <user> -c` (since `su` defaults to
  `root`, a `su_user` of `root`, or none at all, collapses to a bare `su -c`) —
  and `su_password`, the su password. Both apply only when an operation is
  flagged `su=True`. Only default su is supported: no login shell (`su -l`), no
  environment preservation, no shell override.
- `doas_user` — the target of a passwordless `doas -n -u <user>` (since `doas`
  defaults to `root`, a `doas_user` of `root`, or none at all, collapses to a
  bare `doas -n`). It applies only when an operation is flagged `doas=True`.
  There is deliberately no `doas_password`: `doas` has no askpass mechanism and
  asyncssh channels offer no TTY, so reemote always runs `doas -n`
  (non-interactive — it fails rather than prompts) and the host must grant the
  login user a `permit nopass` rule in `/etc/doas.conf`.
- `method` — the one key that names a *tool* rather than a target: `sudo`,
  `doas` or `su`. It selects the escalation the host-chosen elevated reads use
  ([the host-chosen elevated read](#the-host-chosen-elevated-read) below), and
  applies to no operation flag — an operation still escalates with whatever
  `sudo=True`/`doas=True`/`su=True` its request carried. Omit it to have the
  host probed instead, which is what a fleet of mixed images wants.

```python
{
    "host": "web1",
    "family": "Ubuntu",
    "connection": {"address": "192.168.0.240", "username": "admin"},
    "privilege": {"sudo_user": "deploy", "sudo_password": "s3cr3t"},
}
```

Privilege parameters come from the inventory, never from a deploy script: an
operation asks to elevate with `doas=True`, `sudo=True` and/or `su=True` (see the
[Guide](guide.md#deploy-scripts)) but cannot choose a run-as user or supply a
password.

**Combining them.** When an operation carries several flags the escalations are
applied in a fixed order — `doas` then `sudo` then `su` — so `doas` is the
outermost escalation and `su` the innermost payload:
`doas -n [-u <doas_user>] sudo [-u <sudo_user>] su <su_user> -c '<command>'`.

**Passwords.** Without `sudo_password`, sudo elevation assumes passwordless
sudo (NOPASSWD or a cached credential) and runs a bare `sudo`; with one, the
real transport runs `sudo -A` against a generated askpass helper, so the
password is supplied without a TTY (asyncssh channels are non-interactive).
`su` has no askpass mechanism, so with a `su_password` the helper's output is
piped to su's stdin (`env REEMOTE_SU_PASSWORD=… <helper> | su …`); when that
pipeline also runs under `sudo` it is wrapped in `sh -c` so the pipe stays
intact inside sudo's elevation (the same wrap applies when `doas` is the
outermost wrapper around an su-password pipeline with no `sudo` in between).
Passwords are plain text in the inventory — the only supported form — and are
shell-quoted into the command sent over the encrypted channel; they never appear
in the rendered apply log, which shows the credential-free `sudo -u <user> …` /
`su <user> -c …` form. `doas` carries no password at all, so its rendering is
simply `doas -n [-u <user>] …`.

An applied command that exits non-zero raises
[`CommandError`][reemote.hosts.CommandError] (fail-fast), carrying the host,
the credential-free command text, the exit status and the captured stderr, so a
permission error or a failed package transaction surfaces instead of being
silently logged as applied. Fact reads tolerate other non-zero exits (e.g.
`readlink` on an absent link), but exit 127 — the shell's command-not-found
status — raises [`CommandNotFoundError`][reemote.hosts.CommandNotFoundError]
on *every* path, even with `check` off: a command a fact relies on that is not
installed (e.g. `lsb_release` on a minimal CentOS install) must never parse as
an empty fact default. It subclasses `CommandError`, so existing error
handling catches it unchanged. A fact that deliberately tolerates an absent
tool guards its command in the shell itself (`Which`'s `command -v … || true`,
`Last`'s fallback chain), masking the 127 before it reaches the transport.
Because [`gather_fact`][reemote.drivers.gather_fact] reads hosts concurrently,
it merges the per-host errors into one aggregate naming *every* host missing
the command — the same treatment `run_prepare` gives `HostConnectionError` —
so a whole fleet without `lsb_release` is reported in a single message.

### The host-chosen elevated read

An operation's *write* side escalates with the flag its request carried, but a
fact that re-reads a path the login user cannot see has no request to read a
flag from: `process()` runs inside the fact, and `op`'s meta-parameters
deliberately provide no channel into it. Those elevated re-reads pick their own
tool instead, once per host per run, through
[`run_shell_privileged_auto`][reemote.hosts.Host.run_shell_privileged_auto]:

- an explicit `method` wins outright and is never probed — naming a tool is an
  instruction, and a host that cannot honour it says so when the command runs
  rather than being silently second-guessed;
- otherwise the host is asked which tool it can actually elevate with, in the
  preference order `sudo` then `doas` then `su` (the order
  `_build_privileged_command` already combines them in), by
  [`privilege_tool_probe`][reemote.hosts.Host.privilege_tool_probe]: `sudo -n true`
  and `doas -n true` for the two non-interactive tools, and a configured
  `su_password` for `su`, which has no non-interactive form to probe at all. A
  `sudo_password` short-circuits its probe too, because `sudo -n` reports the
  passwordless refusal of a sudo that works fine through the askpass path.

The answer — positive or negative — is cached on the host, so a run that
performs hundreds of elevated reads pays for the probe once. A stock Alpine
image ships no `sudo` at all, only a passwordless `doas`, and it is exactly
this probe that lets such a host re-verify itself on a second pass rather than
aborting it with `exit 127 / sh: sudo: not found`.

A host that can elevate with *nothing* is not a failure: `run_shell_privileged_auto`
raises [`PrivilegeUnavailableError`][reemote.hosts.PrivilegeUnavailableError],
which every fallback answers as "unobservable" rather than "refused" — a path
reports as absent, a firewall or a database listing as empty — so a target with
no escalation at all still converges on what it *can* read. A host whose sudo is
merely installed but wants a password the inventory does not carry is the
opposite case and still raises
[`PrivilegeError`][reemote.hosts.PrivilegeError]: that is a credential problem,
not a missing tool, and reading it as unobservable would silently degrade a
host the inventory could still supply a password for.

### A rejected credential

A failure doas, sudo or su reports as its *own* authorization/authentication
rejection — a wrong password, a missing one where it is demanded, a denied doas
rule, or a run-as user the login user may not become — raises
[`PrivilegeError`][reemote.hosts.PrivilegeError] instead: the privilege
counterpart of [`HostConnectionError`][reemote.hosts.HostConnectionError],
reported the same way.

reemote invokes `sudo -A` exactly once, but sudo re-runs the askpass helper up
to its own `passwd_tries` limit (3 by default), so one bad password costs three
identical attempts and three `Sorry, try again.` lines before sudo gives up with
`sudo: 3 incorrect password attempts`. (`su` does not retry — it fails at once, and `doas -n` never prompts at all.)
Matching those signatures — for both Todd Miller's sudo and sudo-rs, su's
`Authentication failure`, and doas's `Operation not permitted` /
`Authentication required` / `Authentication failed` — collapses that into a
single error whose message names the affected host(s) and nothing else, so
neither the retry noise nor the password reaches the report. The detail is preserved for diagnosis rather than
discarded: `failures` carries `(host_name, command, cause)` triples, where the
command is the credential-free rendering and the cause is the `CommandError`
holding the exit status and captured stderr (also chained as `__cause__`).
[`run_apply`][reemote.drivers.run_apply] merges the per-host failures of a
concurrent lockstep step into one aggregate via `PrivilegeError.aggregate`, so
every host whose credentials were rejected is reported at once.

### Raw-result seams for actions

The fail-fast paths above serve facts and operations, where a non-zero exit is
a problem the library must surface. [Actions](actions.md) need the opposite:
the command's own exit status must travel back as *data*, so the caller decides
what a bespoke command's failure means. Two raw-result seams provide that
without re-interpreting the outcome:

- [`run_shell_result`][reemote.hosts.Host.run_shell_result] — the unprivileged
  counterpart of `run_shell`: it opens the connection lazily, sends the command
  verbatim and returns the transport's completion record untouched.
- [`run_shell_privileged_result`][reemote.hosts.Host.run_shell_privileged_result]
  — the raw-result variant of
  [`run_shell_privileged`][reemote.hosts.Host.run_shell_privileged]. The
  escalation is built identically (the shared `_build_privileged_command`
  produces the execution string and the credential-free rendering), but the
  command's own exit travels back instead of raising `CommandError`. The one
  exception is doas's, sudo's or su's *own* authentication rejection, which still
  raises [`PrivilegeError`][reemote.hosts.PrivilegeError]: a rejected credential
  is a library-level failure, never a mere exit status.

[`Shell.process`][reemote.actions.Shell] rides these seams and copies
the record into a library-owned [`Result`][reemote.actions.Result], so no
asyncssh type reaches the public API.

::: reemote.hosts
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - CommandError
        - CommandNotFoundError
        - Host
        - HostConnectionError
        - InventoryEntry
        - InventoryError
        - PrivilegeError
        - PrivilegeUnavailableError
        - validate_inventory
      # Fields are documented once in each class's Attributes: table; keep
      # the global exclusions too because local filters replace global ones.
      filters:
        - "!^_"
        - "!^[A-Z][A-Z0-9_]*$"
        - "!^(parse|parse_.+|process|command|shell|transfer|wait)$"
        - "!^(name|group|args|kwargs)$"
        - "!^(close_wave|mark_unknown)$"
        - "!^(host|family|connection|privilege|tags|roles|extra|model_config|failures|transport|hint|command|exit_status|stderr|tried)$"

