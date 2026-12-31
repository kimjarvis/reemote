# Module examples: rustup

No per-fact or per-operation example scripts remain under
`examples/modules/rustup/`: every fact and operation of the
[`rustup`](../../modules/rustup.md) module (the cargo facts and operations live
in the [`cargo` module reference](../../modules/cargo.md)) is exercised by the
live scenarios in `tests/fixtures/live/rustup/`. Those cover `RustupToolchains`,
`RustupDefaultToolchain`, `RustupTargets` and `RustupComponents` alongside the
`toolchains`, `targets` and `components` operations — install, default
selection, add and remove forms with and without an explicit toolchain, and the
scoped `rustup_home` variants. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract.

The provisioning helper (`provision_rustup.py`) is not rendered here — it is the
standalone prerequisite and teardown program, not a per-fact demonstration. It
is run separately with a required inventory file (`--inventory`, `-i`, help
"inventory file", no default) and a boolean desired state (`--present`, `-p`):
`--present True` (also `-p=True`) provisions the rustup toolchain manager, and
`--present False` (also `-p=False`) uninstalls it and returns the hosts to their
pre-provision state.
