# Module examples: flatpak

Scripts under `examples/modules/flatpak/` — one per fact and one per operation
of the [`flatpak`](../../modules/flatpak.md) module, for the `Ubuntu` and
`RedHat` families. See the [Examples overview](../../examples.md) for the shared
"connects for real" warning and the error-reporting contract every script
follows.

The provisioning helper (`provision_flatpak.py`) is not rendered here — it is
the standalone prerequisite and teardown program, not a per-fact demonstration.
It is run separately from the examples with a required inventory file
(`--inventory`, `-i`, help "inventory file", no default) and a boolean desired
state (`--present`, `-p`): `--present True` (also `-p=True`) provisions flatpak
and its `flathub` remote on the `Ubuntu` and `RedHat` hosts, and `--present
False` (also `-p=False`) removes the system remote and uninstalls flatpak
again. The scripts below assume flatpak is already present on their hosts and
do not provision it themselves; they only import utility functions such as
`inventory_parser()` from the helper, and each example undoes its own changes.

Neither demo family ships flatpak out of the box (Ubuntu ships snap, and the
Enterprise Linux image ships neither), and the module deliberately drops the
baseline's `requires_command` gating, so a bare `flatpak` fact read on a host
without the tool answers `None`/`[]` rather than raising. The helper dispatches
per family from the inventory's `family` key: the `flatpak` deb through
`apt.packages` on Ubuntu and the `flatpak` RPM (CentOS Stream 9 AppStream)
through `dnf.packages` on the RedHat hosts, then one elevated `flatpak
remote-add --if-not-exists flathub …` `Shell` action across both families. Only
the RedHat request carries `allowerasing=True`, because that EL9 closure pulls
both `pulseaudio-daemon` and `pipewire-pulseaudio` — packages that declare each
other conflicting — so a plain `dnf install -y flatpak` aborts in depsolve,
while `dnf install -y --allowerasing flatpak` lets the solver replace one audio
provider with the other (issue #123 class 4). The flag is a transaction knob
rather than a presence rule, so the step stays idempotent and the examples
below, which only run `flatpak` and `flatpak list`, never need the audio stack
the swap trades away. Deprovisioning removes the system `flathub` remote while
flatpak can still run the command, then removes the package through the same
family's package manager. The Alpine family has no entry in
`SUPPORTED_FAMILIES`, so the Alpine hosts are never contacted or provisioned.

The read-only fact-gathering examples (`flatpak_flatpak_package.py` reading
`FlatpakPackage` for one package, `flatpak_flatpak_packages.py` reading
`FlatpakPackages` and `flatpak_flatpak_updates.py` reading `FlatpakUpdates`,
each over `gather_fact`, guarded to the `Ubuntu` and `RedHat` families and
reading both the system and user installation scopes) are not rendered here —
they read a single fact, and the facts themselves are documented on the
[`flatpak` module page](../../modules/flatpak.md). They assume the supporting
software is provisioned (run `provision_flatpak.py --inventory inventory.json
--present True` first), read the inventory file named by `--inventory` (for
example `--inventory inventory.json`, validated up front with
`validate_inventory`), make no host changes and have no `--check` switch.

## Installing and removing flatpak applications

The `flatpak.packages` operation: it installs (or with `present=False` removes)
flatpak applications by their reverse-domain IDs, reading the
[`FlatpakPackages`][reemote.modules.flatpak.flatpak.FlatpakPackages] fact once
for name-membership idempotence — flatpak application IDs carry no version to
compare, so a listed ID is present — and re-running is a no-op. An optional
`remote` names the source to install from (e.g. `flathub`), applied to the
install direction only, as in the baseline. The default `method="system"`
renders an explicit `--system` scope on the facts and commands; `method="user"`
renders `--user` and manages the invoking login user's applications instead.
The script assumes flatpak is already provisioned (run `provision_flatpak.py
--inventory inventory.json --present True` first) and reads its targets from
the inventory file named by `--inventory` (for example `--inventory
inventory.json`, validated up front with `validate_inventory`). It installs
one application from `flathub`, then removes it again — a self-restoring cycle
that leaves the shared demo hosts' flatpak state as it found it — yielding each
request twice so the second of each pair is a guaranteed no-op in the apply
phase through the fresh per-step fact cache, and a cleanup deploy in a `finally`
repeats the removal as a safety net. Installing and removing system
applications write root-owned state, so the requests are flagged `sudo=True`.
Every request carries `when=is_ubuntu_or_redhat`, so on the Alpine hosts neither
the `flatpak install`/`flatpak uninstall` commands nor the fact behind them
run, and plan and log render `[skipped: when guard is_ubuntu_or_redhat]`.
`--check` stops after the dry plan without changing any host or running
cleanup. The sibling `flatpak_latest.py` covers `flatpak.latest` and the
`latest=True` update direction.

::: flatpak_packages
    options:
      members: []

## Installing, updating and removing applications with `flatpak.latest`

The `flatpak.latest` operation: the dedicated spelling of
`flatpak.packages(..., latest=True)`. Missing applications are installed from
`remote` (or Flatpak's configured remotes), while installed applications are
updated only when the [`FlatpakUpdates`][reemote.modules.flatpak.flatpak.FlatpakUpdates]
fact reports a pending update, so a converged installation plans no change
instead of running an unconditional upgrade. The script assumes flatpak is
already provisioned (run `provision_flatpak.py --inventory inventory.json
--present True` first) and reads its targets from the inventory file named by
`--inventory` (for example `--inventory inventory.json`, validated up front
with `validate_inventory`). It yields `flatpak.latest` twice for
`org.videolan.VLC` (the first installs the application, the second is a no-op
through the fresh per-step fact cache), then yields `flatpak.packages` with
`latest=True` for the now-installed application (a no-op update check gated by
`FlatpakUpdates`), then removes the application twice — and a cleanup deploy in
a `finally` repeats the removal as a safety net — so the shared hosts are left
as they were found. Every request is flagged `sudo=True` for the root-owned
system installation and carries `when=is_ubuntu_or_redhat`, so the Alpine hosts
are skipped without materializing a request. `--check` stops after the dry plan
without changing any host or running cleanup.

::: flatpak_latest
    options:
      members: []
