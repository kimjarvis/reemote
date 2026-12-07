# Module examples: crowdsec

Scripts under `examples/modules/crowdsec/` cover the seven facts and seven
operations of the [`crowdsec`](../../modules/crowdsec.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows. The inventory
example gathers facts over real SSH and closes every host. Operation examples
build branch-free deploys, print a dry-run plan, then apply and print the log.

The provisioning helper (`provision_crowdsec.py`) is not rendered here — it is
the shared prerequisite step the scripts below await, not a per-fact or
per-operation demonstration: no family in the demo inventory ships a `crowdsec`
package — Enterprise Linux answers `Error: No matching Packages to list` for it
— and the module deliberately drops the baseline's `requires_command` gating, so
a bare `cscli` read on such a host fails with `CommandNotFoundError` instead of
answering an empty inventory. The helper dispatches per family from the
inventory's `family` key: the vendor's packagecloud repository through
`apt.sources_file` — whose `https` URL `signed_by` installs the ASCII-armored key
as the keyring the written file references — and `apt.packages` on Ubuntu, the
same repository through `dnf.repo` and `dnf.packages` on the RedHat hosts, where
the `gpgkey=` URL is imported by dnf during the transaction and the baseurl is
packagecloud's `rpm_any` tree because CrowdSec publishes no EL10 directory. A
second deploy enables and starts the `crowdsec` unit through `systemd.service`,
which is what the Local API calls and `acquis_config`'s reload need; it rides
separately because a deploy's facts are gathered before any of its commands run.
Every request is idempotent and elevated, so a converged host plans no change.
The start step is the one an occupied port can stop: the Local API binds
`127.0.0.1:8080`, which is where the [`caddy` article examples](../../articles/caddy.md)
leave their demonstration backend running on the shared Ubuntu host, so that
deploy has to be taken down before CrowdSec comes up there. A stale redirect on
the same port fails more confusingly than an occupied one, and is what issue
#121's crowdsec cluster recorded: a `nat`-table rule sending `tcp dport 8080` to
`:80` — the [`firewall` role](../../roles/firewall.md)'s `forwarded_tcp_ports`
forward, which that role example's undo pass leaves loaded in the kernel — lets
the Local API bind and list `127.0.0.1:8080` while the `OUTPUT`-chain copy of the
rule carries the engine's own login to the redirect's target. CrowdSec exits with
`while initializing LAPIClient: authenticate watcher ... connect: connection
refused`, its postinst fails with it and dpkg keeps the package `iF`, which fails
every example in the directory. `sudo nft -a list table ip nat` shows the rule
and its handle; deleting it hands the port back, the unit starts, and
`sudo dpkg --configure crowdsec` completes.

`Alpine` has no entry in that table: CrowdSec publishes no Alpine package and the
distro carries one only in its `testing` repository, so the examples guard instead
of installing a non-default repo. Every operation request carries
`when=is_ubuntu_or_redhat`, and the inventory example — `gather_fact` takes no
`when` parameter — filters its host list with the same predicate, so an Alpine
host is never contacted and its steps render
`[skipped: when guard is_ubuntu_or_redhat]`.

Review the plan before running: decision, bouncer, machine and collection
operations mutate real state. Replace the machine example's demonstration
password before use.

## Inventory

The inventory script gathers the version, decisions, collections, bouncers,
machines and Hub status in inventory order.

::: crowdsec_inventory
    options:
      members: []

## Decisions

[`crowdsec.decision`][reemote.modules.crowdsec.crowdsec.decision] adds one
temporary ban and can remove it with `present=False`.

::: crowdsec_decisions
    options:
      members: []

## Bouncers

[`crowdsec.bouncer`][reemote.modules.crowdsec.crowdsec.bouncer] registers a
remediation component with an API key supplied through the controller environment.

::: crowdsec_bouncer
    options:
      members: []

## Machines

[`crowdsec.machine`][reemote.modules.crowdsec.crowdsec.machine] enrolls a Log
Processor while keeping its password out of the plan and logs.

::: crowdsec_machine
    options:
      members: []

## Collections

[`crowdsec.collections`][reemote.modules.crowdsec.crowdsec.collections]
reconciles the complete collection set; `collection` is the singular companion.

::: crowdsec_collections
    options:
      members: []

## Hub upgrades

[`crowdsec.hub_upgrade`][reemote.modules.crowdsec.crowdsec.hub_upgrade] always
refreshes the Hub index and upgrades only when installed items are outdated.

::: crowdsec_hub_upgrade
    options:
      members: []

## Acquisition configuration

[`crowdsec.acquis_config`][reemote.modules.crowdsec.crowdsec.acquis_config]
installs complete YAML through an unprivileged spool and an elevated install.

::: crowdsec_acquis_config
    options:
      members: []
