# CrowdSec

The `crowdsec` module reads CrowdSec state through `cscli` and reconciles
decisions, bouncers, machines, Hub collections and acquisition configuration.
It does not install CrowdSec or author bouncer systemd units: provision those
with the package-management, `files` and `systemd` modules first.

All management facts and operations run under the request's `sudo`, `su` or
`doas` identity when one is set. Use the same elevation for reads and writes;
standalone Log Processors and central LAPI hosts may expose different state.

## Facts

::: reemote.modules.crowdsec.crowdsec
    options:
      show_root_heading: false
      members:
        - CrowdSecVersion
        - CrowdSecDecisions
        - CrowdSecCollections
        - CrowdSecBouncers
        - CrowdSecMachines
        - CrowdSecHubStatus
        - CrowdSecAcquisConfigFile

`CrowdSecVersion` accepts the upstream `cscli version` text format and returns
`None` when no version can be identified. `CrowdSecDecisions` flattens the
nested decisions in upstream's alerts JSON and preserves each parent `alert_id`.
The collection, bouncer and machine facts return dictionaries keyed by name or
machine ID. `CrowdSecHubStatus` preserves raw rows grouped by Hub item type.

`CrowdSecAcquisConfigFile` returns the complete file text, or `None` when the
path is absent; an existing empty file returns `""`. Its marker keeps those two
states distinct.

Unlike the proposal's `requires_command`/`default()` gate, reemote has no such
fact protocol. A missing `cscli` therefore surfaces as `CommandNotFoundError`
rather than an invented empty inventory. Malformed or wrong-shaped JSON is
tolerated and reads as an empty result.

## Operations

::: reemote.modules.crowdsec.crowdsec
    options:
      show_root_heading: false
      members:
        - decision
        - bouncer
        - machine
        - collections
        - collection
        - hub_upgrade
        - acquis_config

`decision` manages one IP address or CIDR range, matching scope and decision
type before adding or deleting. `bouncer` manages a registration by
`bouncer_name`. Creation requires `api_key`, which is uploaded through a private
spool and is absent from rendered plans and logs; removal needs no key.

`machine` enrolls a `machine_name` using a password and writes the generated LAPI
credentials file. The password is sent through a private spool and the file is
read only during command execution. Both secret spools use deterministic paths
derived from their identities and are removed after successful registration.

`collections` reconciles an exact desired set, removing unrelated collections.
`collection` changes only the named collection. Either direction refreshes the
Hub before its mutation. `hub_upgrade` always refreshes the Hub index so newly
published items are discovered, then runs the upgrade only when the pre-refresh
fact reports at least one outdated item.

`acquis_config` installs complete YAML from a seekable IO stream using the
spool-and-install family. The upload stays unprivileged regardless of request
escalation; the install and optional `systemctl reload crowdsec` are elevated.
The destination-derived spool is deterministic across both phases and removed
after installation. Mode is applied on writes but, like sibling install
operations, is not separately reconciled when content already matches.

All target-name options end in `_name` because reemote reserves `name=` for the
operation's display label. The proposal's `files.template` delegation is
replaced by native IO-backed installation because reemote has no template
operation.
