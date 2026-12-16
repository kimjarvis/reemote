# Module examples: pip

Scripts under `examples/modules/pip/` — one per fact and one per operation of
the [`pip`](../../modules/pip.md) module, for the `Ubuntu` and `RedHat`
families. See the [Examples overview](../../examples.md) for the shared
"connects for real" warning and the error-reporting contract every script
follows.

The provisioning helper (`provision_pip.py`) is not rendered here — it is the
standalone prerequisite and teardown program, not a per-fact or
per-operation demonstration. It is run separately from the examples with a
required inventory file (`--inventory`, `-i`, help `"inventory file"`, no
default) and a boolean desired state (`--present`, `-p`): `--present True`
(also `-p=True`) provisions the supporting virtualenv tooling and
`--present False` (also `-p=False`) removes the virtualenv packages and any
helper-installed EPEL while keeping `python3-pip-wheel`. The scripts below
assume the supporting tooling is already present on their hosts and do not
provision it themselves; they only import utility functions such as
`inventory_parser()` and `SUPPORTED_FAMILIES` from the helper, and each
example undoes its own changes.

`SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")` has no Alpine entry, so the Alpine
hosts are never provisioned or contacted. Every operation request carries
`when=is_ubuntu_or_redhat`, so plan and log render
`[skipped: when guard is_ubuntu_or_redhat]` for Alpine hosts, and the
`PipPackages` fact script — `gather_fact` takes no `when` parameter — filters
its host list with the same predicate and names Alpine hosts on a
`== Skipped (when guard is_ubuntu_or_redhat): ... ==` line. All four examples
read the inventory file named by `--inventory` (for example
`--inventory inventory.json`, validated up front with `validate_inventory`).

The recommended installation method is the family's own package manager:

- **Ubuntu** — `sudo apt-get install -y python3-venv python3-virtualenv` (and
  optionally `sudo apt-get install -y python3-pip`). The `python3-venv` package
  ships the ensurepip wheel that `python3 -m venv` bootstraps, and
  `python3-virtualenv` ships the standalone tool. The system interpreter is
  marked externally managed under PEP 668, which is why the examples install
  into disposable virtualenvs rather than system site-packages. The helper
  installs both named debs through `apt.packages`, and `--present False` purges
  both by name (it does not run a bare `apt-get autoremove`, so auto-installed
  dependencies such as the libpython development package may remain).
- **RedHat** — `sudo dnf install -y python3-pip-wheel`, then
  `sudo dnf install -y epel-release` when no EPEL release package is present
  (AlmaLinux 10 altarch preinstalls `epel-release-almalinux-altarch` and has no
  `epel-release` candidate), then
  `sudo dnf install -y --enablerepo=crb python3-virtualenv` (the `crb` repo is
  configured but disabled, and the EPEL build needs `python3-wheel-wheel` from
  it), and optionally `sudo dnf install -y python3-pip`. The helper runs a
  `DnfPackages` preflight and considers EPEL present when any installed package
  name starts with `epel-release`; only when it is missing does the helper
  install `epel-release` and record `/var/lib/reemote-pip-epel`, then installs
  `python3-pip-wheel` and `python3-virtualenv` with `enable_repos=("crb",)`.
  `--present False` removes `python3-virtualenv` and only a marker-recorded
  EPEL install; `python3-pip-wheel` is kept even when the helper installed it,
  and any pre-existing EPEL release stays in place. The `python3-pip-wheel`
  package ships the ensurepip wheel for the stdlib `venv` branch, and
  `python3-virtualenv` is the standalone tool.

## Reading installed packages

`pip_pip_packages.py` gathers the
[`PipPackages`][reemote.modules.pip.pip.PipPackages] fact, which runs
`<pip> freeze --all` and parses each `<name>==<version>` row into a sorted,
unique list of `PipPackageInfo` entries: the package name is PEP 503
normalized, the version stays verbatim, and editable or URL rows are skipped.
The fact's `pip` argument names the environment's executable; here it is the
disposable `/tmp/reemote-pip-fact-example-venv/bin/pip`. The script
bootstraps that venv with `pip.venv`, gathers the fact before seeding,
installs `six==1.16.0` with `pip.packages`, gathers the fact again to show the
new entry, and removes the venv in a `finally` cleanup deploy so the shared
hosts come back as found. The setup is unprivileged and guarded with
`when=is_ubuntu_or_redhat`. Run it with
`uv run python examples/modules/pip/pip_pip_packages.py --inventory
inventory.json`; it is a read-only fact gather apart from its disposable venv
and seed, and has no `--check` switch.

::: pip_pip_packages
    options:
      members: []

## Installing and removing pip packages

The package operation: `pip.packages` installs (or with `present=False`
removes) Python packages by bare name or named PEP 508 requirement, reading the
[`PipPackages`][reemote.modules.pip.pip.PipPackages] fact
(`<pip> freeze --all`) — a constrained request is present when a frozen version
satisfies its complete PEP 440 specifier set, including exact and wildcard `==`
pins, compound ranges, exclusions and compatible releases. PEP 440 equality
normalizes `1.16` and `1.16.0`, and `six==1.16.*` also matches a bare `1.16`;
the token needs no translation and reaches pip shell-quoted — and an unpinned
one is present when the name is installed at any version, so re-running is a
no-op. `latest=True` upgrades an installed unpinned package with
`pip install --upgrade`; `forcereinstall=True` is the stateless exception —
Ansible's `state=forcereinstall` parity, one `pip install --force-reinstall`
that reads no fact and reports changed on every run, and is ignored on the
removal side. `requirements` applies a requirements file instead: install is
stateless with `--upgrade` when `latest=True` and the extra arguments on the
install side, and removal runs `pip uninstall --yes -r <path>`. Removal is
version-aware but feeds pip bare names. The script exercises pinned
(`extra_install_args`), wildcard, range/exclusion and compatible-release
install requests, force-reinstalls and upgrades to latest with
`extra_install_args`, removes constrained, non-matching and unpinned packages,
installs a staged requirements file with `latest=True` and
`extra_install_args` and removes it again. The pinned install, constrained
removal, unpinned removal and unpinned install are each yielded twice so the
second of each pair is a no-op in the apply phase through the fresh per-step
fact cache; the other requests are single-shot or stateless. Every package
command, including the `PipPackages` freeze read, targets the virtualenv
created by its bootstrap deploy at
`/tmp/reemote-pip-example-packages-venv`, which keeps the whole example
unprivileged; the bootstrap also stages
`/tmp/reemote-pip-example-packages-requirements.txt`, and a `finally` cleanup
deploy removes both after the run. Run it with `--inventory inventory.json`;
`--check` probes the example setup read-only and stops after the plan (or
reports which hosts are missing the venv or requirements file) without changing
any host or running cleanup.

::: pip_packages
    options:
      members: []

## Creating and removing stdlib virtualenvs

`pip.venv` in action: the deploy creates a virtualenv at
`/tmp/reemote-pip-venv-example` from the base interpreter `python3`
(`python3 -m venv <path>`), re-runs the same create so the apply log shows
the per-phase fact cache — the second step probes the freshly created tree,
finds the requested interpreter at `major.minor`, and reports no change —
then converges the existing tree with `python=None` (omitting `python` skips
the interpreter version check), then creates
`/tmp/reemote-pip-venv-flags-example` with `site_packages=True` and
`always_copy=True` (rendering `--system-site-packages --copies`) and repeats
that create. Each tree is then removed with the whole-tree `rm -rf` the
baseline delegates to `files.directory(present=False)`, followed by its own
no-op repeat: a self-restoring cycle for the shared demo hosts, backed by a
cleanup deploy in a `finally`. The idempotence goes *beyond* the baseline: a
private guarded probe reads the virtualenv's own interpreter (answering `None`
when the tree is absent) and, when `python=` is given, the requested
interpreter is resolved through the
[`PythonVersion`][reemote.modules.server.server.PythonVersion] fact, so a
`major.minor` mismatch plans a remove-then-create *recreate* instead of the
baseline's silent no-op (upstream bug #2028) — and a micro/patch bump of the
base interpreter never recreates. A fresh create always names
`python="python3"` because the bare `python` command is not installed on the
demo hosts. The trees live in the SSH user's own `/tmp`, so every request is
unprivileged, and every request carries `when=is_ubuntu_or_redhat`. Run it with
`--inventory inventory.json`; `--check` stops after the dry plan without
changing any host or running cleanup.

::: pip_venv
    options:
      members: []

## Creating and removing virtualenv-tool environments

`pip.virtualenv` in action: the same reconciliation asked of the
standalone `virtualenv` tool — `virtualenv -p python3 <path>` at
`/tmp/reemote-pip-virtualenv-example`, the no-op re-run, the converge with
`python=None`, the `site_packages=True`/`always_copy=True` tree at
`/tmp/reemote-pip-virtualenv-flags-example` (rendering
`--system-site-packages --always-copy`), a fresh default tree at
`/tmp/reemote-pip-virtualenv-default-example` created without `python`
(`virtualenv <path>`, which works because the tool finds its own default
interpreter), and each tree's `rm -rf` removal and no-op repeat. The two
operations share one decision core; only the command shape differs (the tool
takes the interpreter as `-p` where the stdlib branch names it before
`-m venv`, and `always_copy` renders `--always-copy` here rather than
`--copies`), so the probe, the mismatch-recreate policy and the reasons are
exactly as in the section above. The prerequisite is the `python3-virtualenv`
package itself on both supported families (`apt.packages` on Ubuntu, the EPEL
`python3-virtualenv` RPM on RedHat with `enable_repos=("crb",)`), provisioned
by the standalone helper rather than this example. All three trees are
unprivileged, removed by the deploy and again by a `finally` cleanup deploy,
and every request carries `when=is_ubuntu_or_redhat`. Run it with
`--inventory inventory.json`; `--check` stops after the dry plan without
changing any host or running cleanup.

::: pip_virtualenv
    options:
      members: []
