# Module examples: flatpak

Scripts under `examples/modules/flatpak/` — one per fact or operation of the
[`flatpak`](../../modules/flatpak.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The read-only fact-gathering example (`flatpak_flatpak_package.py` reading
`FlatpakPackage` for one package over `gather_fact`, guarded to the `Ubuntu` and
`RedHat` families) is not rendered here — it reads a single fact, and the fact
itself is documented on the [`flatpak` module page](../../modules/flatpak.md).

The provisioning helper (`install.py`) is not rendered here either — it is the
shared prerequisite step the scripts below await, not a per-fact or
per-operation demonstration: neither demo family ships flatpak (Ubuntu ships
snap, and the Enterprise Linux image ships neither), and the module
deliberately drops the baseline's `requires_command` gating, so a bare
`flatpak` fact read answers `None`/`[]` rather than raising. The helper
dispatches per family from the inventory's `family` key — the `flatpak` deb
through `apt.packages` on Ubuntu and the `flatpak` RPM (CentOS Stream 9
AppStream) through `dnf.packages` on the RedHat hosts — then fans one elevated
`flatpak remote-add --if-not-exists flathub …` `Shell` action out across both
families, and knows no `Alpine` entry, so the Alpine host is never contacted or
provisioned. Only the RedHat request carries `allowerasing=True`, because that
EL9 closure pulls both `pulseaudio-daemon` and `pipewire-pulseaudio` — packages
that declare each other conflicting — so a plain `dnf install -y flatpak` aborts
in depsolve, while `dnf install -y --allowerasing flatpak` lets the solver
replace one audio provider with the other (issue #123 class 4). The flag is a
transaction knob rather than a presence rule, so the step stays idempotent and
the examples below, which only run `flatpak` and `flatpak list`, never need the
audio stack the swap trades away.

## Installing and removing flatpak applications

The package operation: `flatpak.packages` installs (or with `present=False`
removes) flatpak applications by their reverse-domain IDs, reading the
[`FlatpakPackages`][reemote.modules.flatpak.flatpak.FlatpakPackages] fact
once for name-membership idempotence — flatpak application IDs carry no
version to compare, so a listed ID is present — and re-running is a no-op.
An optional `remote` names the source to install from (e.g. `flathub`),
applied to the install direction only, as in the baseline. The default
`method="system"` renders an explicit `--system` scope on the facts and commands;
`method="user"` renders `--user` and manages the invoking login user's
applications instead. The script installs
one application from `flathub`, then removes it again — a self-restoring
cycle that leaves the three shared demo hosts' flatpak state as it found it —
yielding each request twice so the second of each pair is a guaranteed
no-op in the apply phase through the fresh per-step fact cache. Installing
and removing system applications write root-owned state, so the requests are
flagged `sudo=True`. Like the other flatpak examples the script reads the
shared project-root `inventory.json` (validated up front with
`validate_inventory`) and every request carries `when=is_ubuntu_or_redhat`,
because those are the two families `install.py` provisions flatpak on — on the
Alpine host, which this example neither provisions nor runs on, neither
the `flatpak install`/`flatpak uninstall` commands nor the fact behind them
run, and plan and log render `[skipped: when guard is_ubuntu_or_redhat]`. Both
demo families are provisioned before the deploy runs, so the example works even
on a host where flatpak was never installed.

::: flatpak_packages
    options:
      members: []
