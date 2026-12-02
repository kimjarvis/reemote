# podman module

The `podman` module reads Podman inventory — system info, containers, images,
pods, networks and volumes — and manages containers, images, volumes and
networks, with build, prune, compose and exec helpers. It does not install
`podman` or manage its systemd units, and does not author Quadlet units; compose
[`systemd`](systemd.md) and [`quadlet`](quadlet.md) for those.

::: reemote.modules.podman.podman
    options:
      show_root_heading: false
      members:
        - PodmanSystemInfo
        - PodmanPs
        - PodmanContainerInspect
        - PodmanImages
        - PodmanImageInspect
        - PodmanVolumes
        - PodmanPods
        - PodmanQuadlets
        - PodmanNetworks

## Operations

::: reemote.modules.podman.podman
    options:
      show_root_heading: false
      members:
        - container
        - image
        - build
        - volume
        - network
        - prune
        - compose
        - container_exec

<!---

`reemote.modules.podman.podman` ports pyinfra's seven read-only Podman facts and
adds container and image inspection facts used for structured reconciliation.
The listing and system facts run the same `--format=json` commands and return
the decoded JSON documents unchanged: system information is a dictionary, and
containers, images, volumes, pods, quadlets and networks are lists of
dictionaries. `PodmanContainerInspect` and `PodmanImageInspect` run Podman's
reference-specific inspect commands and return the first object from its JSON
array, or `None` when no object is available. Podman owns the field schema, so
every field is retained, including unknown future fields, nulls, nested
mappings and listing order.

Pyinfra wraps malformed JSON and wrong top-level types in `FactProcessError`.
Reemote fact parsers are pure and total, so empty, malformed or wrong-shaped
output reads as the fact's empty default (`{}` for system information, `[]` for
the listings, and `None` for an inspect result without an object). Pyinfra's
`requires_command` gate is deliberately dropped: a missing `podman` exits 127
and raises `CommandNotFoundError`.

`PodmanQuadlets` requires Podman 5.6.0 or newer upstream. Like pyinfra, the fact
does not pre-check the version; an older CLI reports its own command error.

Every fact has a read-only `SimulatedHost` seam holding its raw JSON value.
Seam reads deep-copy nested data, so callers cannot mutate simulated state.

The operation surface follows the Podman-aware Docker operations proposed in
pyinfra PR #2120. Sequence arguments use tuples so requests remain hashable;
mappings use tuples of `(key, value)` pairs. `container`, `image`, `build`,
`volume` and `network` reconcile against the corresponding facts. Container
configuration diffing is not yet available upstream, so `force`, `present` and
`start` drive recreation and lifecycle changes. `prune`, `compose` and
`container_exec` are stateless and always yield a command.

`network` retains the upstream call signature but rejects Podman's unsupported
`scope`, `ingress`, `attachable` and `aux_addresses` options. `plugin` is omitted
because Podman has no plugin command. `login` and `logout` are also omitted:
reemote renders command shells into plan and apply logs and has no masked-secret
descriptor. Run `podman login` out of band before pulling private images.

Rootful Podman generally requires `sudo=True`; rootless Podman must run as the
inventory user without elevation. Fact-backed operations use the request's resolved
`sudo`, `su` or `doas` flags for their reads, so idempotence checks inspect the
same Podman identity as the mutation.

-->
