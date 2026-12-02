# netplan module

The `netplan` module manages netplan's YAML configuration under `/etc/netplan`
and reads both the merged and per-file network config, deliberately splitting
writing and validating from applying so `apply` is its own request. It does not
install `netplan` or own the underlying network daemon; compose
[`systemd_networkd`](systemd_networkd.md) for `systemd-networkd` units.

<!---

The `netplan` namespace is the home for everything netplan — merged-configuration
visibility, per-file visibility, and management of the YAML drop-ins under
`/etc/netplan`. Netplan keeps its configuration as files the generator merges in
lexicographic order, and drives the running stack with its own CLI: `netplan get`
dumps the merged configuration, `netplan generate` validates and renders it
without touching the live network, and `netplan apply` (or the self-rolling-back
`netplan try`) activates it. Because a mistake on the interface carrying the SSH
session can sever the connection, this namespace deliberately splits
*writing/validating* from *applying* — `config` stages a file and may generate it,
`absent` removes one, and only `apply`, a separate request the deployer yields
explicitly, changes the live network.

Four facts cover the readable state:

- `NetplanConfig` dumps the **merged configuration** (`netplan get`), returning
  the YAML *text* — or one dotted key path out of it, exactly as the CLI accepts
  (`network.renderer`). Upstream `netplan get` speaks no JSON, so no parsed dict
  is offered; a caller who wants one parses the text itself. An empty or
  unreadable document reads as `None`, so "nothing configured" and "nothing
  readable" share one answer.
- `NetplanRenderer` reports the configured renderer (`networkd` or
  `NetworkManager`) — the one scalar worth reading before touching a host, since
  the two behave very differently once a configuration is applied. A host that
  sets none reads as `None` (netplan then defaults to `networkd` on its own).
- `NetplanFiles` lists the YAML files in a directory (default `/etc/netplan`),
  sorted — which is also the **merge order**. `/etc/netplan` itself is
  world-readable even though its files are not, so the `find` needs no elevation,
  and a missing directory answers `[]`.
- `NetplanFile` reads the **raw text** of one file (`str`, or `None` when
  absent — a marker distinguishes an existing-but-empty file, a missing one and
  one the reading identity cannot open).

Every netplan file is `0600` and root-owned, so the three config-reading facts
elevate themselves: the `cmd || sudo -n cmd` probe tier of the firewall facts (or
the marker/`UNREADABLE` tier of `files.FileContents` for whole-file content),
then the inventory-selected escalation tool. A host that can elevate with nothing
answers `None` rather than leaking a sentinel.

Three operations manage the files and the stack. `config` holds the **whole
file**: `content` is the rendered YAML text, written verbatim only when it
differs from what `NetplanFile` reads back, so a dict or template is
dumped/rendered control-side (the base library imports no YAML or template
library, and `op()` rejects unhashable arguments). It lands `0600` root:root
unless `mode`/`user`/`group` say otherwise, and by default follows a *changed*
write with `netplan generate`, so a malformed file fails the deploy without ever
reaching the live stack (`validate=False` defers validation to a later request).
The write uses the spool-transfer + elevated-install pattern
(`sysctl.conf` / `systemd.dropin` / `apt.repo`): an unprivileged scp spools the
text into a dest-derived `/tmp` directory, then an elevated `sh -c` installs the
file and removes the spool. Only the shell steps are escalated — transfers never
are — so the request is flagged `sudo=True` while the file lands root-owned.
Because idempotence is a whole-file content comparison, an unchanged re-run yields
nothing at all, not even the generate.

`absent` removes one file (a plain elevated `rm -f` — the spool pattern is for
writing, not deleting) and is gated by the same `NetplanFile` read, so a `0600`
file the login user cannot open is still seen and removed. Removing the file does
not withdraw its effect from the running stack, so a deploy that retires a real
interface config follows it with its own `apply` request.

`apply` is the module's one **stateless** operation: it reads no fact, always
reports a change and always runs, because "the stack already matches the disk" is
not cheap to observe. It yields `netplan apply`, or `netplan try --timeout N` with
`use_try=True` — the self-rolling-back form that is the safe choice when editing
the interface carrying this SSH session. The baseline proposal gated the call on
the write operation having changed, which an imperative model can ask for and a
branch-free reemote deploy cannot (a same-deploy fact flip between the prepare and
apply phases trips the determinism guard); yielding `apply` as its own request
after the write is how a deploy expresses the same sequencing.

--->

::: reemote.modules.netplan.netplan
    options:
      show_root_heading: false
      members:
        - NetplanConfig
        - NetplanRenderer
        - NetplanFiles
        - NetplanFile
        - config
        - absent
        - apply
