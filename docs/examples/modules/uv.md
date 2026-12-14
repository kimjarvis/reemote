# Module examples: uv

Scripts under `examples/modules/uv/` — one per fact and one per operation of
the [`uv`](../../modules/uv.md) module, whose five facts and six operations
mirror pyinfra's `uv` namespace, plus a container script that puts
`uv.packages`' `venv=` argument to work. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The provisioning helper (`provision_uv.py`) is not rendered here — it is the
shared prerequisite step the scripts below await, not a per-fact
demonstration: it stages Astral's official standalone installer with
`files.download` (the target fetches `https://astral.sh/uv/install.sh` itself
into `/tmp/reemote-uv-install.sh`), then runs it unprivileged — the installer
needs neither Python nor sudo — into `~/.local/bin`, where it places `uv` and
`uvx` and writes its install receipt under `~/.config/uv` plus a PATH snippet
in the login shell's profile files. Because reemote's SSH transport runs a
non-login shell whose PATH on Ubuntu and Alpine lacks `~/.local/bin`, a second
unprivileged action links `uv` and `uvx` into `/usr/local/bin` (with `sudo` on
Ubuntu/RedHat and passwordless `doas -n` on the sudo-less Alpine demo image)
only where `command -v uv` fails; the RedHat demo hosts already have
`~/.local/bin` on PATH and skip the link. Both steps are idempotent — the
download on the `File` fact, the installer on `~/.local/bin/uv` — so every
example can await the helper. The result answers `command -v uv` with a real
path, and the module deliberately drops pyinfra's `requires_command` gating, so
— because every fact command is bare (or, for `Info` and `Pythons`, a chain
anchored on a `uv` command) — a host without uv exits 127 and the gather raises
`CommandNotFoundError` rather than answering an empty listing. Note what an
install does and does not do: it installs the *tool*, not any environment —
`uv pip list` reports whatever environment uv itself resolves (a discovered
`.venv` or the fallback interpreter), `uv tool list` prints its "No tools
installed" hint and `uv python list --only-installed` the system interpreters uv
discovers — so a bare host honestly answers `[]` to all three, and `uv.Info`
answers the record of a freshly installed one.

## Listing the packages in uv's environment

The fact example: `Packages` is the port of pyinfra's `uv.UvPipPackages`. It
runs pyinfra's command verbatim — `uv pip list --format json`, whose JSON
array is the whole stdout (uv's "Using Python ... environment at: ..." notice
rides on stderr and never reaches the parse) — and reports each mapping row as
a [`PackageInfo`][reemote.modules.uv.uv.PackageInfo] entry of the printed
`name` and `version`, kept verbatim and sorted, unique per name: unlike the
pip fact there is no PEP 503 normalization, because uv already prints each
distribution's canonical name. Left unparameterized, which environment is listed
is uv's own resolution rule, exactly as pyinfra leaves it to the tool; the fact's
optional `venv` argument names one instead (a virtual environment's root
directory, an interpreter path or a version request) and issues
`uv pip list --format json --python <venv>` — this script gathers the unscoped
listing, since a scoped read of a venv that does not exist yet exits 2 on the
target. The script follows the shared flow: it reads the project-root
`inventory.json` (validated up front with `validate_inventory`), awaits
`provision_uv.py` so the bare command runs against a real `uv`, and materializes
**every** inventory host — uv now installs on all three demo families, so the
gather needs no `when` guard and no host filtering (`gather_fact` has no `when`
parameter of its own), no other demo host is named in a `== Skipped ... ==` line,
and every one is connected. The script
prints each host's entry list with `json.dumps(..., indent=2)`.

::: uv_packages
    options:
      members: []

## Reading the installation record

The next fact example: `Info` condenses what pyinfra scatters over
`UvVersion`, `UvToolDir`, `UvPythonDir` and an executable lookup into one
[`InstallInfo`][reemote.modules.uv.uv.InstallInfo] record gathered by a single
`&&`-chained shell — `uv --version`, `uv tool dir`, `uv tool dir --bin`, `uv
python dir`, `uv cache dir` and `command -v uv` — whose one-line-per-command
stdout the parse maps onto the fields positionally. Asking uv itself for the
directories is what makes the answer the *effective* one: the target shell's
`UV_TOOL_DIR`/`UV_PYTHON_DIR`/`UV_CACHE_DIR` and `XDG_*` overrides are already
applied, so the record names the paths a later uv operation would use. uv's
leading `uv ` version token and the build parenthetical current uv appends are
both dropped, so the version reads as a clean number, and a chain that stops
early leaves the fields past that point `None`. The script awaits
`provision_uv.py` and gathers on every inventory host exactly as the one above
does.

::: uv_info
    options:
      members: []

## Listing the installed tools

The fact example for `Tools`: `uv tool list` has no JSON output, so the script
gathers the plain-text listing and reports each tool as a
[`ToolInfo`][reemote.modules.uv.uv.ToolInfo] entry — the printed name, the
version with uv's `v` stripped (`None` for a tool installed from a local path
or a git URL, which pyinfra's parser discards) and the sorted `entrypoints`
bullets beneath the header, the binaries uv linked onto the PATH that pyinfra
throws away. Entries come back sorted by name and unique per name, and uv's
"No tools installed" hint on an untouched host reads as `[]` instead of the
phantom tool pyinfra files from it.

::: uv_tools
    options:
      members: []

## Listing the interpreters present on the host

The fact example for `Pythons`: one chained shell runs `uv python dir`, then
`pwd`, then `uv python list --only-installed --output-format=json`, and each row
becomes a [`PythonInfo`][reemote.modules.uv.uv.PythonInfo] entry — uv's key, the
implementation, the version and the resolved path (anchored on the `pwd` the
chain prints, since uv lists a managed download relative to the working
directory) — with `managed` derived from whether that resolved path sits under
the directory the chain printed first, because uv's JSON carries no such flag.
Only *installed* interpreters are listed, so a bare host does not report the
whole downloadable catalogue, and — unlike pyinfra — the `--managed-python`
filter stays away, so the system interpreters the fact has to tell apart from
uv's own downloads remain visible. Entries are unique on `(key, path)`, since
uv repeats one key for the same interpreter found at several paths, and sorted
by that pair.

::: uv_pythons
    options:
      members: []

## Listing the Python versions uv can download

The fact example for `AvailablePythons`: `uv python list --only-downloads
--output-format=json` reports uv's downloadable catalogue for the host's
platform and architecture. The filter excludes installed-only interpreters,
which have no downloadable artifact. Each
[`AvailablePythonInfo`][reemote.modules.uv.uv.AvailablePythonInfo] entry carries
the `key`, `implementation` and `version`, with no path or managed flag because
the release need not be installed. Entries are unique by key and sorted by key.
The script awaits `provision_uv.py`, gathers on every inventory host and prints
each catalogue as JSON. This is the same fact `uv.pythons(latest=True)` reads to
resolve an exact newest-patch install; `Pythons` above remains the installed-only
view.

::: uv_available_pythons
    options:
      members: []

## Installing and removing uv packages

The operation example for [`uv.packages`](../../modules/uv.md): the `uv pip`
counterpart of `pip.packages`, it installs, upgrades or removes packages given
as bare names or `<pkg>==<version>` pins. The script awaits `provision_uv.py`,
bootstraps a venv at `/tmp/reemote-uv-example-packages-venv` with a short
`uv.venv` deploy, then yields the same install of `six==1.16.0` twice and the
same removal twice — all four naming that venv, none of them guarded by a
`when` predicate: prepare plans all four as changes, while apply runs the first
install, reports the second as a no-op against the fresh per-step `Packages`
cache, then removes
the package and no-ops the repeat; a final `uv.venv` deploy (in a `finally`, so
it runs even when the run fails) removes the venv — a self-restoring cycle. A
pinned request is present only when an installed version satisfies the pin —
verbatim for a literal one, or by `fnmatch` for a wildcard like `six==1.16.*`
(issue #82, mirroring `apt.packages` #41, `dnf.packages` #80 and
`pip.packages`/`apk.packages` #81), the `==1.16.*` token riding through
shell-quoted with no translation — an unpinned one at any version, and unlike
`pip.packages` a request and a fact entry
meet at the lowercased name alone (uv prints canonical names, so no PEP 503
folding); removal feeds `uv pip uninstall` bare names, and every command keeps
`--no-progress`. Scoping is not a stylistic choice here: uv reads its fallback
interpreter but refuses to install into one (exit 2, "No virtual environment
found ... or pass `--system`", verified on uv 0.12.21), so the unscoped form
cannot mutate anything on the demo host. `venv=` names the environment onto
uv's `--python` on both the `Packages` read and every command; the venv must
pre-exist the prepare read, which is why it is bootstrapped before `run` and
not inside the deploy (`uv_packages_venv.py` below builds its venv inside a
`run_waves` deploy, where each step lands before the next is planned); the
change is unprivileged. No request carries a `when` guard, so plan and log show
four lines per host rather than a `[skipped: when guard ...]` one: the same
`uv pip` commands address the same writable `/tmp` venv on the Alpine, Ubuntu
and RedHat demo hosts alike once `provision_uv.py` has run.

::: uv_packages_op
    options:
      members: []

## Managing one virtualenv inside a container

The second `uv.packages` script is the scoped demo where the deploy itself
creates the venv, and it runs inside a **local container**: its inline inventory
entry selects the `docker` connector with `identifier: "ubuntu:24.04"` and
`docker_cmd: "podman"`, so the prerequisite is a container CLI with a daemon
rather than an SSH host, and every command — the fact reads included — rides
`docker exec`.

Why a container for the create-then-manage demo: `run` gathers the scoped
`Packages` read in the prepare phase, before it has sent anything, and `uv pip
list --format json --python <missing>` exits 2 on the target — so an SSH `run()`
can only name a venv that already exists (which is why `uv_packages_op.py`
bootstraps its venv in a separate run first). Here the deploy builds that state
itself, in one run: `apt.packages` installs `python3` and `python3-pip` (a stock
noble image has neither the interpreter nor an apt index), `pip.packages`
installs `uv` with
`--break-system-packages` (noble ships no `uv` package, and PEP 668 marks the
system interpreter externally managed), `uv.venv` creates `/srv/app/.venv`, and
only then does `uv.packages` name it. Each step depends on what the step before
it applied, which one `run()` cannot express — its prepare phase reads every fact
against pre-deployment state — so the script drives the deploy with
[`run_waves`](../../stages.md), which materializes and applies one request per step.
The scoped requests then issue uv's `--python` on the read *and* the command,
rendered in the log as `uv pip install --no-progress --python /srv/app/.venv
six==1.16.0`, the repeat's `[no change: all packages present]` from a fresh
scoped listing, `uv pip uninstall --no-progress --python /srv/app/.venv six`
(bare names, as always for removal) and that request's own no-op.

Two consequences of the container target show up in the output. No request
carries `sudo`: `docker exec` already runs as the image's default user (root),
and a stock ubuntu image has no `sudo` binary. And there is no `dry=True`
preview, unlike the SSH examples — a dry wave would plan the scoped request
against the pristine image and fail on the missing venv, which is the very
constraint the script's ordering exists to satisfy, so it prints one real
[`format_waves`](../../stages.md) tree instead (its lines render through the same
`format_plan`/`format_log` the SSH examples use). `run_waves` owns the host and
closes it once, which commits the throwaway container into a new image — the
short ID the script prints from
[`DockerHost.image_id`](../../connectors/docker.md) — and removes it, so nothing
lingers and a rerun starts pristine: the convergence on display is the one
*within* the run. Point `identifier` at a persistent named container instead and
the state survives across runs, since the connector never commits or removes a
container it did not create.

::: uv_packages_venv
    options:
      members: []

## Installing and removing a uv-managed interpreter

The operation example for [`uv.pythons`](../../modules/uv.md): one `uv python
install`/`uv python uninstall` command per version. The script requests the newest
`3.13` twice with `latest=True`, then removes `3.13` twice to show convergence,
awaiting `provision_uv.py` and running unguarded on every inventory host. Where
pyinfra keys its normal comparison on the exact version string -- so a `"3.13"`
request never matches an installed `"3.13.4"` and reinstalls forever -- reemote
compares dotted components, so `3.13` converges once any `3.13.*` interpreter is
present. `latest=True` instead reads `AvailablePythons` and resolves the newest
matching CPython with PEP 440 ordering (`3.13.10` after `3.13.9`, a final after
its prereleases), then installs that exact patch -- not `uv python upgrade`. An
older managed patch therefore upgrades, the repeat no-ops against fresh state,
and removal ignores `latest`. `managed=True` (the default) counts only entries
the `Pythons` fact flagged uv-managed; `managed=False` also accepts system
interpreters. Installs write to uv's own download
directory and are unprivileged. The unguarded run is safe because uv never needs
the distribution's interpreter: it downloads a managed build of its own, and the
musl Alpine host and the glibc Ubuntu and Enterprise Linux hosts accept the very
same install/uninstall pair (verified live).

::: uv_pythons_op
    options:
      members: []

## Installing and removing an isolated uv tool

The operation example for [`uv.tools`](../../modules/uv.md): one `uv tool
install`/`uv tool uninstall` command per tool. The script installs `ruff==0.8.4`
twice and removes it twice (feeding uninstall the bare `ruff` name), awaiting
`provision_uv.py` and running unguarded on every inventory host — the same
commands address the connecting user's own uv tool directory on all three
families. Presence is dict membership for a bare name, not a truthy version: a
tool installed from a local path or git URL
carries `version=None` yet is installed, so a bare name matching it converges —
where pyinfra discarded such a versionless header and reinstalled forever. A
`<pkg>==<version>` pin is present only when an installed version satisfies it —
verbatim for a literal pin or by `fnmatch` for a wildcard one such as `ruff==0.*`
(issue #82, the `uv.packages` gate mirrored) — and a pin is never satisfied by a
versionless `None` header. `latest=True` upgrades an installed unpinned tool with
`uv tool install --upgrade` (a pinned tool, wildcard or not, stays out of that
set).
`python=` and `with_packages=` declare the tool's isolated environment (uv's
`--python` and its repeatable `--with`), riding on the install and the upgrade but
never the uninstall; because the gathered fact reports neither, changing only
them does not reinstall a tool already at the requested version — `latest=True`
or a removal converges on that drift. The script installs plain `ruff` rather
than demoing the flags, which would download a pinned interpreter on the shared
host. Installing links executables into the user's uv tool bin directory and is
unprivileged.

::: uv_tools_op
    options:
      members: []

## Upgrading every installed uv tool

The operation example for [`uv.tools_upgrade_all`](../../modules/uv.md): a
deliberately stateless, non-idempotent `uv tool upgrade --all` — it reads no
fact, always reports a change and always yields, so the script sends it once
(no second no-op request) after `provision_uv.py`, unguarded on every inventory
host. uv itself decides per tool whether an upgrade exists; `extra_args` (a
single
free-form string) rides unquoted onto the end. Upgrading writes to uv's own tool
directory and is unprivileged. A host with no installed tool is not an error
either: real uv prints "Nothing to upgrade" and exits 0 (verified live on the
Alpine and Enterprise Linux demo hosts), so the unguarded run still converges.

::: uv_tools_upgrade_all
    options:
      members: []

## Putting uv's tool bin directory on the PATH

The operation example for [`uv.tools_update_shell`](../../modules/uv.md): `uv
tool update-shell` run only when uv's tool executable directory is missing from
both the session `PATH` and the shell configuration files, and only on a host
whose login shell uv can actually edit. The script yields the request twice
after `provision_uv.py`, unguarded on every inventory host, to show the
two-phase convergence.
The operation resolves the directory from the `Info` record's `tool_bin_dir` and
the `PATH` from `server.Env("PATH")` (colon-split by the operation), the
reemote generalization of pyinfra's `Path` fact, and, when the session PATH lacks
the directory, consults `server.Env("SHELL")` before falling back to a private
`_ToolDirConfigured` probe — the directory present in both `$HOME/.profile`
and `$HOME/.bashrc`. The config probe is what makes the operation converge
where pyinfra's PATH-only gate cannot: a fresh SSH exec session never reflects
an rc update and uv exits 2 ("the Bash configuration
files are already up-to-date") on such a re-run. The live sweep exercises all
three no-change signals, one per host: the Enterprise Linux hosts already carry
the directory on the session PATH, the Ubuntu host's rc files are current while
its session PATH is not (the case the config probe settles), and the Alpine host
stops earlier, on the `$SHELL` gate below — so every request converges with no
command sent.
The `SHELL` read is what makes the unguarded run safe on Alpine:
`crates/uv-shell` picks the files to edit from that basename and exits 2, "the
current shell could not be determined", for anything outside bash, zsh, fish,
csh and ksh (verified live with the apk uv 0.11.19 and the standalone 0.13.10
build, on a host whose `$SHELL` is `/bin/sh`), so the operation reports no
change and names the blocking shell in its reason instead of raising
`CommandError`. Each host therefore lands on whichever convergence branch its
own state describes, and every plan line carries that reason. With uv
uninstalled the `Info` chain short-circuits and an unknown directory is
"nothing to add", not a perpetual re-yield. Editing the user's shell config is
unprivileged.

::: uv_tools_update_shell
    options:
      members: []

## Creating and removing a uv virtualenv

The operation example for [`uv.venv`](../../modules/uv.md): create (and, with
`present=False`, remove) a virtualenv with `uv venv`, idempotent on a private
existence probe. The script creates `/tmp/reemote-uv-example-venv` with
`seed=True` and `python="3.13"` twice and removes it twice, awaiting
`provision_uv.py` and running unguarded on every inventory host. `path` is the
venv directory throughout — the probe, the create and the `rm -rf` removal all
point at it —
correcting pyinfra's own `.venv/bin/activate`-versus-create-at-`<path>` mismatch;
`allow_existing`/`clear_existing` are mutually exclusive and rejected, with an
empty `path`, before the fact read. The venv sits in the user's own `/tmp` path,
so the whole cycle is unprivileged and self-restoring. A host whose system
interpreter is not 3.13 does not fail: uv downloads its own managed 3.13 build
first, which was verified live on the musl (Alpine) and glibc (Ubuntu, Enterprise
Linux) demo hosts alike.

::: uv_venv
    options:
      members: []

