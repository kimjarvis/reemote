# The ssh connector

The ssh connector is the **default transport**: a deploy runs over SSH on a remote machine through asyncssh. It is selected per inventory entry with `connection.connector` — or simply by omitting the key, since `"ssh"` is the default:

```python
inventory = [
    {
        "host": "web1",
        "family": "Ubuntu",
        "connection": {
            "address": "192.168.0.240",
            "username": "admin",
            "key_path": "~/.ssh/id_ed25519",
        },
    },
]
```

[`Host.from_inventory`][reemote.hosts.Host.from_inventory] materializes an ssh entry into a plain [`Host`][reemote.hosts.Host], which owns a lazily established asyncssh connection built from its `connection` mapping. The [`docker` connector](docker.md) overrides those same transport seams, so a deploy script is written once and runs against either kind of target.

## Controller prerequisites

Everything runs through **asyncssh in-process** — no local `ssh` binary and no ssh-agent are required (asyncssh speaks the protocol itself and reads OpenSSH config and key files directly). The one exception is `proxy_command`: that string executes as a local command on the control machine, so a jump-host setup using `ssh -W %h:%p bastion` does need a local `ssh` binary. Channels are non-interactive (no TTY), which is why keyboard-interactive authentication is forbidden and `sudo`/`su` passwords use generated askpass helpers rather than prompts.

A transport-level failure — an `OSError` (reset, timeout, unreachable) or an `asyncssh.Error` (host-key or authentication rejection) — surfaces as [`HostConnectionError`][reemote.hosts.HostConnectionError] labelled `SSH`, aggregated across the inventory by [`run_prepare`][reemote.drivers.run_prepare] so every unreachable host is reported at once. The message names the affected hosts and addresses without raw transport prose; the original error is chained as `__cause__` for diagnosis.

## Connection options

The ssh `connection` mapping keeps **asyncssh's own option names** and forwards a curated set of options verbatim when present. Forwarding is presence-based: an explicit `None` on a forwarded option is meaningful (`known_hosts=None` skips host key checking, `client_keys=None` loads no default identities). Path-valued options (`key_path`, `client_keys`, `agent_path`, `config`, `identities`, `known_hosts`) have `~` expanded before reaching asyncssh.

In the `Default` column, `omitted` means reemote leaves the key out of `asyncssh.connect` when it is absent from `connection`, so asyncssh's own default (or OpenSSH config value, such as port `22`) applies. An explicit value in `connection` overrides that default.

| Name | Type | Description | Default |
| --- | --- | --- | --- |
| `connector` | `str` | `"ssh"` selects this connector; any value other than `"ssh"` or `"docker"` raises `InventoryError` in `from_inventory`. | `"ssh"` |
| `address` | `str` | Target SSH address. Required before a real connection can be attempted. | <em>required</em> |
| `host` | `str` | Alias for `address`, used when `address` is not set. | `omitted` |
| `hostname` | `str` | Alias for `address`, used when neither `address` nor `host` is set. | `omitted` |
| `username` | `str` | Login name. When omitted, asyncssh falls back to its own/config user. | `omitted` |
| `user` | `str` | Alias for `username`, used when `username` is not set. | `omitted` |
| `port` | `int` | TCP port to connect to. Omitted, asyncssh uses `22` or the configured `Port`. | `omitted` |
| `password` | `str` | Password for password authentication. | `omitted` |
| `key_path` | `str` | Single client private key path, wrapped into a one-element `client_keys` list; `~` expanded. Ignored when `client_keys` is present. | `omitted` |
| `client_keys` | <code>list[str] &#124; None</code> | Client private keys; `~` expanded. Explicit `None` loads no default identities. Takes precedence over `key_path`. | `omitted` |
| `passphrase` | `str` | Passphrase for encrypted private keys. | `omitted` |
| `identities` | <code>str &#124; list[str]</code> | Additional identities or certificates to present; `~` expanded. | `omitted` |
| `agent_path` | <code>str &#124; None</code> | SSH agent socket path (`~` expanded); `None` uses asyncssh's default agent socket. | `omitted` |
| `agent_forwarding` | `bool` | Forward the SSH agent to the remote host. | `omitted` |
| `config` | <code>str &#124; list[str] &#124; bool</code> | OpenSSH config file path(s) (`~` expanded), or `True` for default config files. | `omitted` |
| `known_hosts` | <code>str &#124; list[str] &#124; None</code> | Known-hosts file path(s) (`~` expanded); explicit `None` disables host key checking. | `omitted` |
| `proxy_command` | `str` | Jump-host `ProxyCommand` string executed on the control machine. | `omitted` |
| `tunnel` | `str` | Bastion tunnel as `"[user@]host[:port]"`. Pass an existing connection object via `asyncssh_connect_kwargs`. | `omitted` |
| `kex_algs` | `list[str]` | Key-exchange algorithm pinning for compliance or legacy servers. | `omitted` |
| `encryption_algs` | `list[str]` | Cipher algorithm pinning. | `omitted` |
| `mac_algs` | `list[str]` | MAC algorithm pinning. | `omitted` |
| `server_host_key_algs` | `list[str]` | Host-key algorithm pinning. | `omitted` |
| `preferred_auth` | `list[str]` | Authentication method order, for example `["publickey", "password"]`. | `omitted` |
| `login_timeout` | `float` | Authentication window in seconds. | `omitted` |
| `keepalive_interval` | `float` | Seconds between SSH-level keepalive probes. | `omitted` |
| `keepalive_count_max` | `int` | Unanswered keepalives before the connection is dropped. | `omitted` |
| `tcp_keepalive` | `bool` | Enable TCP-level keepalives. | `omitted` |
| `asyncssh_connect_kwargs` | `dict[str, Any]` | Mapping of additional `asyncssh.connect` keyword arguments, merged last so entries add to or override curated options above. Must not contain forbidden options. | `omitted` |

Options asyncssh supports that are not first-class above — GSSAPI, X.509, socket plumbing, rekeying, `tunnel` objects and similar — can be passed through `asyncssh_connect_kwargs`, which is merged last and can override curated options:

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

A `connection` key that is neither a recognized alias, nor in the curated set, nor inside `asyncssh_connect_kwargs` is ignored rather than forwarded.

### Forbidden options

`kbdint_auth` (keyboard-interactive authentication) raises [`InventoryError`][reemote.hosts.InventoryError] instead of being dropped or passed to asyncssh: it produces interactive challenge/MFA prompts that non-interactive channels cannot answer. The rejection covers both the top-level `connection` mapping and `asyncssh_connect_kwargs`, so the option cannot be smuggled through the last-merged passthrough either.

## Lifecycle

The connection is opened lazily on first use and cached on the host; [`run_prepare`][reemote.drivers.run_prepare] connects the inventory concurrently and [`run`][reemote.drivers.run] closes every host when it finishes. A cached connection is reused only while asyncssh reports it is still open. `aclose` first removes any askpass helpers created for `sudo_password`/`su_password` (best-effort, so a dropped connection cannot fail teardown), then closes and waits for the connection.

!!! note "A connection without an address"

    An entry whose `connection` carries no `address`/`host`/`hostname` (for example, one only ever driven through a simulated host) raises `NotImplementedError` when a real connection is attempted rather than resolving the logical inventory name.

## Execution, transfers and privilege

Commands run over asyncssh's non-interactive channels (no TTY). Remote exit codes propagate verbatim: exit 127 raises [`CommandNotFoundError`][reemote.hosts.CommandNotFoundError] and checked commands fail with [`CommandError`][reemote.hosts.CommandError].

[`files.put`][reemote.modules.files.files.put] and [`files.get`][reemote.modules.files.files.get] use asyncssh's scp through a temporary local file (scp copies between paths, not streams); a failed copy raises `CommandError` with no exit status because scp raises an exception rather than returning a shell exit code. Transfers run as the login user with no privilege escalation.

`sudo`/`su`/`doas` elevation comes from the entry's `privilege` mapping (see [`Host`][reemote.hosts.Host] and the [Hosts page](../hosts.md)) and combines in the fixed order `doas` then `sudo` then `su`. Passwords travel via generated askpass helpers (`sudo`'s `SUDO_ASKPASS` and a stdin pipe for `su`; `doas` is passwordless-only with `doas -n`), never appear in the rendered apply log, and rejected credentials raise [`PrivilegeError`][reemote.hosts.PrivilegeError].

## API reference

::: reemote.hosts
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - Host
      # Host's fields are documented in its Attributes table; connection and
      # transport exceptions live on exceptions.md. Methods stay out of
      # headings so the connector page centers on the SSH transport contract.
      filters:
        - "!^"
