# pam-u2f module

The `pam_u2f` module manages Yubico's pam-u2f PAM module. The module examples
and standalone provisioner under `examples/modules/pam_u2f/` target the
`Ubuntu` and `RedHat` families; Alpine is not covered by those examples, while
the library's `install_pam_u2f` operation still retains its `apk` branch. Facts
inspect the installed shared library, the global configuration, centralized
credential mappings and active service rules. Operations install distro packages
and reconcile protected files without running interactive enrollment.

## Supported families and installation

The example suite and standalone provisioner support the `Ubuntu` and `RedHat`
families; the library's `install_pam_u2f` still dispatches to apt-get, dnf or
apk. The supporting software is Yubico's `pam-u2f` project: the PAM module
(`pam_u2f.so`) and the `pamu2fcfg` registration utility.

* **Ubuntu** -- install from the distribution repositories:

      sudo apt update
      sudo apt install libpam-u2f pamu2fcfg

  Optionally add Yubico's PPA first for newer releases:

      sudo apt install software-properties-common
      sudo add-apt-repository ppa:yubico/stable
      sudo apt update
      sudo apt install libpam-u2f pamu2fcfg

  Verify with `pamu2fcfg --version`; it should print a version number rather
  than `command not found`.

* **RedHat** -- `pam-u2f` and `pamu2fcfg` come from **EPEL**. Enable the
  repository for the host's major version (replace `<MAJOR>` with `9` or `10`):

      sudo dnf install https://dl.fedoraproject.org/pub/epel/epel-release-latest-<MAJOR>.noarch.rpm
      sudo dnf makecache
      sudo dnf install pam-u2f pamu2fcfg

  Verify with `rpm -q pam-u2f pamu2fcfg`; both packages should be listed as
  installed.

## Safety

Keep an independent root shell or console session open when changing a PAM stack,
and test the result in a second session. A malformed rule or missing fallback can
lock out `sudo` or login. Prefer a centralized authfile for authentication needed
before an encrypted home directory is unlocked. Remote SSH does not automatically
bridge a local authenticator; pam-u2f still evaluates on the target. On RHEL
systems using `authselect` for shared profiles such as `system-auth`, direct
edits can be overwritten when `authselect` runs, so test carefully.

`pamu2fcfg` requires a connected authenticator and a physical touch. Enroll keys
manually and pass the resulting public credential entries to
`sync_u2f_mappings`; never pass private keys. Store the mapping in
`~/.config/Yubico/u2f_keys` or in a shared path such as `/etc/u2f_mappings`
when the home directory is encrypted at login.

## Facts

`PamU2fInstalled` searches standard library directories and returns false when
absent. `PamU2fConfig` parses active `name = value` assignments, ignoring comments
and malformed lines. `PamU2fMappings` returns complete centralized mapping lines
grouped by username. `PamServiceU2fRule` recognizes only active `auth` lines whose
module token is `pam_u2f.so`. Missing or unreadable protected files produce empty
collections or false, and privileged reads retry with automatic elevation.

## Operations

`install_pam_u2f` selects apt-get, dnf or apk at runtime. Ubuntu receives
`libpam-u2f` and `pamu2fcfg`; dnf receives `epel-release` and `pam-u2f`; apk
receives `pam-u2f`.

`configure_pam_u2f` replaces the complete configuration with deterministic text
from hashable `(name, value)` pairs, rejects duplicate or malformed settings and
`conf`, and enforces upstream's 4 KiB limit. The installed file is `root:root` with
mode `0644`.

`sync_u2f_mappings` replaces the complete authfile from hashable users mapped to
tuples of `keyhandle,userkey,cosetype,options` entries. Usernames and credential
prefixes are validated. The default mode is `0600`; `0440` is also allowed, while
execute or other-user permissions are rejected. An empty mapping tuple clears
the file.

`enable_pam_u2f_service` appends a validated rule only when the service file has
no active pam-u2f auth rule. Existing rules, controls and options are preserved.
The service file must already exist.

All file operations compare content and metadata separately. On content drift
they spool bytes with an unprivileged SCP transfer and install them through an
elevated shell as `root:root`. On metadata-only drift they repair ownership and
mode without rewriting content. Transfer logs redact file contents, including
credentials. Pass `sudo=True` (or the inventory's supported privilege mechanism)
for protected-file reads and writes.

The proposal's dictionary arguments are deliberately represented as immutable
tuples because reemote operation requests must be hashable and deterministic.

::: reemote.modules.pam_u2f.pam_u2f
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - PamU2fInstalled
        - PamU2fConfig
        - PamU2fMappings
        - PamServiceU2fRule
        - install_pam_u2f
        - configure_pam_u2f
        - sync_u2f_mappings
        - enable_pam_u2f_service
