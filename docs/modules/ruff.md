# ruff module

The `ruff` module manages Astral's Ruff Python linter and formatter on remote
hosts. It separates read-only inspection from mutation: the four facts report
the installed executable, its version, lint diagnostics, and formatting
differences; the five operations install or remove Ruff, manage TOML
configuration, apply automatic fixes, format files, and enforce a lint gate.

Ruff is not installed on the controller by reemote. The commands run on each
target host, so the host needs `ruff` on `PATH` for linting and formatting, or a
supported installer (`uv`, `pipx`, or `pip`) for `ruff.installed`.

::: reemote.modules.ruff.ruff
    options:
      show_root_heading: false
      members:
        - RuffCheckIssues
        - RuffFormatDiff
        - RuffIssue
        - RuffPath
        - RuffVersion
        - check
        - config
        - fix
        - format
        - installed


## Installation and configuration

`ruff.installed` compares `RuffVersion` with the requested exact version. An
unpinned request accepts any installed version. `bin_dir`, when supplied, also
compares the parent directory reported by `RuffPath`; it is a placement
assertion, not an installer destination override. The proposal's `standalone`
installer is deliberately unsupported because it did not define a platform or
checksum policy.

`ruff.config` renders a deterministic TOML document from hashable
`(key, value)` tuples. Nested tables use tuples of pairs and arrays use tuples,
because operation request arguments must be hashable. Writes delegate to
`files.install`, including its spool-and-install behavior, and removal delegates
to `files.file`.

## Linting and formatting

`ruff.fix` reads `RuffCheckIssues` and runs only when at least one diagnostic
has an applicable fix. Safe fixes are eligible by default; fixes marked
`unsafe` require `unsafe_fixes=True`.

`ruff.format` reads `RuffFormatDiff`. It is a no-op when the diff is empty,
writes changes otherwise, and raises `OperationError` during preparation when
`check_only=True` and a diff exists.

`ruff.check` is a read-only gate. It raises `OperationError` on the first
remaining diagnostic and yields no commands when lint is clean. Ruff's normal
exit status 1 for findings is accepted by both diagnostic facts.

All path, rule-selection, and configuration arguments are shell-quoted. Use
`cwd` to resolve relative paths on the remote host.

## Recommended installation by OS family

Ruff is supported on Ubuntu, RedHat (RHEL and RHEL-based distributions) and
Alpine. Astral's official standalone installer
(`curl -LsSf https://astral.sh/ruff/install.sh | sh`) and `uv` / `pipx` / `pip`
work across all three families and keep the release current; the operating
system repositories lag behind upstream.

* **Ubuntu** — use the standalone installer or `uv` / `pipx` / `pip`; Ubuntu
  publishes no official apt repository for Ruff, and snap or a third-party apt
  repository are alternatives.
* **RedHat** (RHEL / AlmaLinux / Rocky / CentOS Stream) — use the standalone
  installer or `uv` / `pipx` / `pip`; there is no official dnf/yum Ruff package,
  and snap is an alternative where snapd is enabled.
* **Alpine** — `apk add ruff` from the `community` repository (musl target), or
  the standalone installer / `uv` / `pipx` / `pip` for the latest upstream
  release.

Ruff is a development quality tool rather than a runtime service: it is useful
on development machines, build hosts and CI runners, while minimal production
images often need not carry it unless they run linting or formatting checks.
