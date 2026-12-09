# Module examples: pip

Scripts under `examples/modules/pip/` — one per fact or operation of the
[`pip`](../../modules/pip.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The provisioning helper (`provision_pip.py`) is not rendered here — it is the
shared prerequisite step the scripts below await, not a per-fact or
per-operation demonstration.

## Installing and removing pip packages

The package operation: `pip.packages` installs (or with `present=False`
removes) Python packages by bare name or named PEP 508 requirement, reading the
[`PipPackages`][reemote.modules.pip.pip.PipPackages] fact
(`<pip> freeze --all`) — a constrained request is present when a frozen version
satisfies its complete PEP 440 specifier set, including exact and wildcard `==`
pins, compound ranges, exclusions and compatible releases. PEP 440 equality
normalizes `1.16` and `1.16.0`, and `six==1.16.*` also matches a bare `1.16`;
the token needs no translation and reaches pip shell-quoted — and an
unpinned one when the name is installed at any
version, so re-running is a no-op; `forcereinstall=True` is the stateless
exception — Ansible's `state=forcereinstall` parity, one
`pip install --force-reinstall` that reads no fact and reports changed on
every run. The script installs one pinned package,
then removes it again — a self-restoring cycle that leaves the environment
as it found it — yielding each install/removal request twice so the second
of each pair is a guaranteed no-op in the apply phase through the fresh
per-step fact cache, with one force-reinstall request between the pairs.
Every command targets the interpreter named by `pip`, here the
virtualenv the sibling `provision_pip.py` provisions up front: the baseline's
`virtualenv` option is deliberately dropped, and a venv is its documented
replacement — which also keeps the whole example unprivileged, since a
system interpreter's site-packages would need `sudo=True` and, on modern
Ubuntu, a `--break-system-packages` extra argument (PEP 668 marks the
system interpreter externally managed). `provision_pip.py` installs the
family's own wheel package (`python3-venv` through `apt.packages`, the
Enterprise Linux `python3-pip-wheel` RPM through `dnf.packages`, and the
`python3` apk itself through `apk.packages` with `doas`, since Alpine folds the
wheel into the interpreter) and creates the fresh (`--clear`-ed) venv through a
`Shell` action before the deploy runs, because the fact read on a missing
interpreter would otherwise raise `CommandNotFoundError` at plan time. The
script reads the shared project-root `inventory.json` (validated up front with
`validate_inventory`) and no request carries a `when` guard — on the Alpine,
both RedHat and the Ubuntu host the five requests run, and plan and log show a
line per host rather than `[skipped: when guard ...]`.

::: pip_packages
    options:
      members: []

## Creating and removing stdlib virtualenvs

`pip.venv` in action: the deploy creates a virtualenv at
`/tmp/reemote-pip-venv-example` from the base interpreter `python3`
(`python3 -m venv <path>`), re-runs the same create so the apply log shows
the per-phase fact cache — the second step probes the freshly created tree,
finds the requested interpreter at `major.minor`, and reports no change —
then removes the tree with the whole-tree `rm -rf` the baseline delegates
to `files.directory(present=False)`, followed by its own no-op repeat: a
self-restoring cycle for the shared demo hosts. The idempotence goes
*beyond* the baseline: a private guarded probe reads the virtualenv's own
interpreter (answering `None` when the tree is absent) and, when `python=`
is given, the requested interpreter is resolved through the
[`PythonVersion`][reemote.modules.server.server.PythonVersion] fact, so a
`major.minor` mismatch plans a remove-then-create *recreate* instead of
the baseline's silent no-op (upstream bug #2028) — and a micro/patch bump
of the base interpreter never recreates. `site_packages` and
`always_copy` render the command's flags. The tree lives in the SSH user's
own `/tmp` path on every family, so every request is unprivileged (a root-owned
parent would be the case for flagging `sudo=True`, or `doas=True` on the
sudo-less Alpine host). The stdlib `ensurepip` bootstrap needs the family's own
wheel package — Ubuntu's separate `python3-venv` deb, Enterprise Linux's
`python3-pip-wheel` RPM, and on Alpine nothing beyond the `python3` apk that
bundles the wheel — so the script first awaits the sibling
`provision_pip.py`'s idempotent per-family prerequisite deploys, one `run` per
family group, before the reconciliation reads any facts. Like every pip example
the script validates the shared project-root `inventory.json` up front and no
request carries a `when` guard.

::: pip_venv
    options:
      members: []

## Creating and removing virtualenv-tool environments

`pip.virtualenv` in action: the same reconciliation asked of the
standalone `virtualenv` tool — `virtualenv -p python3 <path>` at
`/tmp/reemote-pip-virtualenv-example`, the no-op re-run, the `rm -rf`
removal and its no-op repeat. The two operations share one decision core;
only the command shape differs (the tool takes the interpreter as `-p`
where the stdlib branch names it before `-m venv`, and `always_copy`
renders `--always-copy` here rather than `--copies`), so the probe, the
mismatch-recreate policy and the reasons are exactly as in the section
above. The prerequisite here is the tool itself, and each family ships it
under its own name: the `python3-virtualenv` deb on Ubuntu, the EPEL
`python3-virtualenv` RPM on Enterprise Linux (whose `python3-wheel-wheel`
dependency lives in the configured-but-disabled `crb` repo, so the request
enables that repo additively), and the `py3-virtualenv` apk on Alpine — asked for
alongside `py3-packaging`, which that apk imports while its dependency list
omits it, so the one-name install leaves an unrunnable binary (an upstream apk
bug, not a reemote one; the companion name can go when Alpine declares the
dependency). So the
script drives its own idempotent prerequisite deploy first — one `*.packages`
request per host, with the manager, package and escalator (`sudo` on
Ubuntu/RedHat, `doas` on Alpine) picked from the host's static `family` inside
the deploy body — and a host still without the binary fails the create with a
bare `CommandNotFoundError` at apply. As in the sibling example the tree is
unprivileged, and no request in either deploy carries a `when` guard.

::: pip_virtualenv
    options:
      members: []
