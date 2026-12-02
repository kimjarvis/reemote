# Module examples: crowdsec

Scripts under `examples/modules/crowdsec/` cover the seven facts and seven
operations of the [`crowdsec`](../../modules/crowdsec.md) module. The inventory
example gathers facts over real SSH and closes every host. Operation examples
build branch-free deploys, print a dry-run plan, then apply and print the log.

These examples do not install CrowdSec or configure its repository. Target only
hosts where `cscli` and the Local API are available, and review the plan before
running: decision, bouncer, machine and collection operations mutate real state.
Replace the machine example's demonstration password before use.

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
