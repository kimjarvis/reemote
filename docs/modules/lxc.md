# lxc module

The `lxc` module manages **classic LXC** containers through the liblxc
command-line tools (`lxc-ls`, `lxc-info`, `lxc-create`, `lxc-start`, `lxc-stop`,
`lxc-destroy`, `lxc-attach`, `lxc-snapshot` and `lxc-config`). It is separate from
the [`lxd`](lxd.md) module: these operations do not talk to an LXD daemon.

The host must already have LXC installed and configured. The module does not
install packages, create network bridges or configure storage. Container
lifecycle and root-owned config writes normally require `sudo=True` (or the
inventory's `su`/`doas` equivalent). `lxc.attach` runs a command in an existing
running container; it does not make reemote itself a connector.

::: reemote.modules.lxc.lxc
    options:
      show_root_heading: false
      members:
        - LxcConfig
        - LxcConfigFile
        - LxcConfigPath
        - LxcContainer
        - LxcContainerInfo
        - LxcContainers
        - LxcSnapshots
        - LxcTemplates
        - attach
        - config
        - container
        - snapshot
        - state


<!---

## Facts

`LxcContainers` maps each container name to its state, IPv4 address and
autostart flag. `LxcContainerInfo` returns the normalized `lxc-info` key/value
output for one container, or `None` when there is no output. `LxcTemplates`
lists local creation templates, and `LxcConfig` reads the effective `lxc.*`
configuration through `lxc-info`.

`LxcConfigPath` reads `lxc.lxcpath`, so config operations do not assume
`/var/lib/lxc`. `LxcConfigFile` is the dedicated raw-content fact used by the
spool-and-install write path: it preserves comments, ordering, blank lines and
the trailing newline, and distinguishes an absent file (`None`) from an empty
file (`""`). `LxcSnapshots` backs idempotent snapshot deletion.

## Operations

`lxc.container` creates an absent container, reconciles requested config keys,
and starts or stops it according to `running`. `present=False` stops a running
container before destroying it. `lxc.state` manages only lifecycle state and
requires the container to exist; `restart=True` emits stop followed by start for
a running container.

`lxc.config` and the config stage of `lxc.container` use spool-and-install:
raw text is transformed on the controller, uploaded unprivileged to a
destination-derived sha1 directory under `/tmp`, then installed by an elevated
`sh -c` that also removes the spool. This avoids in-place `sed`/`echo` edits and
keeps both deployment phases deterministic. Unmanaged lines are preserved;
managed duplicate keys are collapsed to the requested value. When
`lxc.container` creates a missing container with `config`, `lxc-create` runs
first and an elevated `sh -c` `awk` merge then writes the requested keys into
the template-generated config file on the host, so template settings such as
`lxc.rootfs.path` and `lxc.include` are preserved (an existing container's
config is transformed on the controller and installed directly). `restart=True`
on `lxc.config` deliberately restarts a running container even when the text is
unchanged, because restart is an action rather than a desired-state comparison.

`lxc.attach` and snapshot creation are stateless and always yield. Snapshot
deletion is idempotent against `LxcSnapshots` and requires `snapshot_name`.

## Deliberate deviations from the proposal

The proposal's `name` argument is `container_name` because reemote reserves
`name` for the operation request label. Mutable lists/dicts are tuples so
requests remain hashable. The unsupported `lxc-ls --line-break` spelling is
replaced with the verified `-1` flag. `as_user` is a numeric UID inside the
container, not the host-side reemote privilege meta-parameter.

--->
