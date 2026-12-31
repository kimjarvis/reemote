# quadlet module

The `quadlet` module manages Podman Quadlet systemd-generator units
(`.container`, `.volume`, `.network`, `.pod`, `.kube`, `.image`, `.build`) under
the generator source directory. The units become real systemd units after
`systemctl daemon-reload` runs the generator, which the module chains on unit
changes; its `service` operation reconciles the generated units' running and
enabled state. It does not install Podman or the Quadlet generator; compose
[`podman`](podman.md) and package-manager operations for those.

<!---

The `quadlet` namespace manages Podman Quadlet systemd-generator units
(`.container`, `.volume`, `.network`, `.pod`, `.kube`, `.image`, `.build`) that
live under a generator source directory -- `/etc/containers/systemd` rootful,
`~/.config/containers/systemd` rootless -- and only become real systemd units
after `systemctl daemon-reload` runs the Quadlet generator.

It ports pyinfra's Quadlet fact/operation proposal to reemote's async-generator
command model. Five read-only facts gather the raw host state
(`QuadletGeneratorPath` locates the generator binary, `QuadletUnits` lists the
source files, `QuadletGeneratedUnits` reports the generated systemd units'
load/active/boot state, `QuadletLint` collects the generator's dry-run
diagnostics, and `UserLingerEnabled` checks a user's linger for rootless
survival across logout). Five operations reconcile against them
(`unit`, `directory`, `validate`, `service`, `prune`) and yield typed command
descriptors.

Two deliberate deviations from the proposal are forced by reemote's execution
contract. The `unit` file-name argument is `filename`, not `name` -- `name` is a
reserved `op` meta-parameter the driver consumes. The `sections` argument is a
hashable nested tuple of `(section, (key, value), ...)` pairs rather than a
`dict`, because `compose(dedupe=True)` hashes every request argument; a value is
a `str` or a tuple of `str` for a repeated key. `QuadletGeneratedUnits` returns a
per-unit `{load, active, enabled}` record (its `QuadletGeneratedUnit` TypedDict)
rather than a bare state string, because `quadlet.service` reconciles both the
running and the boot state. Like the `systemd` namespace, the facts read
unprivileged (a generator binary and its source listing are world-readable and
`systemctl show` reports state to any user), so `sudo`/`su`/`doas` select the
write identity only, never the read -- except that `QuadletLint` accepts those
flags and dry-runs the generator as root when they are set (the generator also
walks the `/run/containers/systemd` runtime root, whose parent
`/run/containers` is root-only on the RedHat family, so an unprivileged read
reports traversal denials as lint diagnostics, issue #117), and the private
directory-state probe `_QuadletDirectory` also rides the request's escalation
flags so `directory` reads the tree as the same identity it writes as (an
unprivileged probe cannot traverse a private home such as `/home/admin`); the
unprivileged probe stays a plain compound command while the elevated path wraps
it in `sh -c` so the transport's escalator receives one token.

`unit` writes through the spool-and-install family (the `systemd.dropin`
pattern): an unprivileged `QuadletFileUploadCommand` scps the rendered INI into a
sha1-derived `/tmp` spool, then an elevated `QuadletFileInstallCommand` copies it
over the target `0644` and clears the spool; a change chains a
`QuadletSystemctlCommand` daemon-reload so the generator re-runs. `directory`
creates/adjusts the source directory (reading its existence, mode and owner
through the same escalated identity it writes with), `validate` dry-runs the generator (raising
`OperationError` when none is installed and failing the command on any
diagnostic under `strict=True`; the request carries `sudo=True`, because the same
root-only runtime root makes an unprivileged strict gate fail a clean tree),
`service` derives the generated unit name from a
source name (`web.container` and `app.kube` -> `<base>.service`, `db.pod` ->
`db-pod.service`, `data.volume` -> `data-volume.service`, the generic
`.image`/`.network`/`.build` -> `<base>-<type>.service`) and
issues only the differing `systemctl` verbs, and `prune` removes the source files
not named in `keep_units` in sorted order then reloads once.

Every fact has a read-only `SimulatedHost` seam (`quadlet_generator_path`,
`quadlet_units`, `quadlet_generated_units`, `quadlet_lint` and its
`elevated_quadlet_lint` counterpart, `quadlet_linger`);
the descriptors mutate the shared `remote_files`/`directory_stats` stores and the
generated-unit seam so an offline deploy converges.

-->

## Facts

::: reemote.modules.quadlet.quadlet
    options:
      show_root_heading: false
      members:
        - QuadletGeneratedUnit
        - QuadletGeneratedUnits
        - QuadletGeneratorPath
        - QuadletLint
        - QuadletLintEntry
        - QuadletUnit
        - QuadletUnits
        - UserLingerEnabled
        - directory
        - prune
        - service
        - unit
        - validate
