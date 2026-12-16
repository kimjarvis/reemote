# flatpak module

The `flatpak` module manages Flatpak applications — reading installed apps and
pending updates in the system or user installation, and reconciling installs,
updates and removals optionally from a named remote. It does not install
`flatpak` itself or configure its remotes; compose package-manager operations for
the tool and [`files`](files.md) for its configuration.

::: reemote.modules.flatpak.flatpak
    options:
      show_root_heading: false
      members:
        - FlatpakPackage
        - FlatpakPackageInfo
        - FlatpakPackages
        - FlatpakUpdates
        - FlatpakInstallCommand
        - FlatpakUpdateCommand
        - FlatpakRemoveCommand
        - packages
        - latest



<!---

`reemote.modules.flatpak.flatpak` holds the flatpak facts and the
`flatpak.packages`/`flatpak.latest` operations. `FlatpakPackage` reads one installed flatpak
package's identity — its reverse-domain application `id`, its full install
`ref` and its installed `version` — from the indented label rows of
`flatpak info --system <package>`, and `FlatpakPackages` lists the bare
`flatpak list --system --app --columns=application` IDs of installed applications;
`FlatpakUpdates` lists application IDs with a pending update through
`flatpak remote-ls --system --app --updates --columns=application`. Every fact
accepts `method="system"` (the default) or `method="user"`, and renders the
matching explicit scope flag. These facts
mirror the baseline's `flatpak` facts and wrap their commands in
`2>/dev/null || true` so a host without `flatpak` reads as absent rather than
raising `CommandNotFoundError` (the baseline's `requires_command` gating is
deliberately dropped). Each of the baseline's three tracked regexes anchors on the
row's leading indentation, so the unindented title line, the blank separators
and every other label (`Arch`, `Branch`, `License`, `Origin`, `Installation`,
`Installed`, `Runtime`, `Sdk` and the commit block) never match.
`FlatpakPackage`'s entry is typed as the exported `FlatpakPackageInfo`
TypedDict, whose three keys are the baseline's verbatim `id`/`ref`/`version`; a
present package that prints no `Version:` row (a runtime) keeps that key with
its empty-string default, so the entry always carries all three fields. An
absent package reads as `None` (the `apt.DebPackage`/`snap.SnapPackage`
None-on-absent convention) rather than the baseline's `default = dict` empty `{}`.
`FlatpakPackages` keeps the baseline's bare `list[str]` scalar-list shape — the
answer is a list of application IDs, not record dicts, so there is no field to
wrap in an entry type.

`flatpak.packages` installs, updates or removes the named applications,
optionally from a `remote`. Its idempotence reads `FlatpakPackages` once for the
selected scope, so an ID absent from the installed list under `present=True` is
queued for install and one present under `present=False` for removal. With
`latest=True`, it also reads `FlatpakUpdates` and updates only installed requested
IDs with a pending update; `flatpak.latest` is the dedicated spelling of that
behavior. Each command is rendered through the
`FlatpakInstallCommand`/`FlatpakUpdateCommand`/`FlatpakRemoveCommand` descriptors
with the same `--system` or `--user` scope as the facts. Flatpak application IDs
carry no version to compare, so presence is a bare name-membership test and the
pending-update fact is what gates a latest change. System installs write
root-owned state, so flag those requests `sudo=True`; user installs belong to the
invoking login user and must not elevate. The fact reads are unprivileged.

The examples under `examples/modules/flatpak/` assume the module's supporting
software is already provisioned with the standalone `provision_flatpak.py
--inventory inventory.json --present True`, which installs `flatpak` with the
family's own package tool — the deb through `apt.packages` on Ubuntu, the
AppStream RPM through `dnf.packages` on Enterprise Linux — and then fans out
one elevated `flatpak remote-add --if-not-exists flathub …`, so the facts and
both operations run on both families; `--present False` removes the remote and
uninstalls the tool again. Hosts in the `"Alpine"` family are skipped by each
request's `is_ubuntu_or_redhat` guard and are never contacted by the helper.
The examples read the inventory file named by `--inventory` (for example
`inventory.json`), only import utility functions from the helper, and each
example undoes its own changes; the read-only fact scripts gather
`FlatpakPackage`, `FlatpakPackages` and `FlatpakUpdates`, and the operation
scripts cover `flatpak.packages` and `flatpak.latest` with `--check` stopping
after the dry plan.

--->
