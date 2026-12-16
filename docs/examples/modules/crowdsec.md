# Module examples: crowdsec

Scripts under `examples/modules/crowdsec/` cover the seven facts and seven
operations of the [`crowdsec`](../../modules/crowdsec.md) module. They parse and
validate the inventory file named by `--inventory` (e.g. `inventory.json`),
connect for real, and assume the supporting software is already provisioned:
run the standalone `provision_crowdsec.py` before the examples. Review the
inventory and dry-run plan before applying; the offline pytest suite never
connects to these hosts.

The provisioning helper (`provision_crowdsec.py`) is not rendered here — it is
the standalone prerequisite and teardown program the scripts below assume, not
a per-fact or per-operation demonstration. It takes a required `--inventory`
(`-i`) path to an existing file (help `"inventory file"`, no default) and a
required boolean `--present` (`-p`): `--present True` installs the supporting
software and `--present False` stops and disables the engine, purges the Ubuntu
deb or removes the Enterprise Linux RPM, and removes the repository file and
keyring it wrote. The examples assume CrowdSec is present, only import utility
functions from this helper (`inventory_parser`, `privilege_kwargs` and the
supported-family list), and never call its provisioning action.

The module only speaks `cscli` and drops the baseline's `requires_command`
gating, so a bare host raises `CommandNotFoundError` (or cannot reach the Local
API) instead of inventing an empty inventory. No demo host is handed over with
CrowdSec installed: Ubuntu's archive carries an older package and Enterprise
Linux ships none in its base repositories. The helper dispatches per family
from the inventory's `family` key across the two supported families in
`SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")`:

- **Ubuntu** — the vendor's packagecloud repository through `apt.sources_file`,
  whose `https` URL `signed_by` fetches the ASCII-armored key on the controller
  and installs it as the keyring the deb822 file references, then the
  `crowdsec` deb through `apt.packages` with `update_cache=True`.
- **RedHat** — the same repository through `dnf.repo`, whose single
  `gpgkey=` line names the metadata key plus both package-signing keys because
  dnf verifies each RPM signature, and whose baseurl is packagecloud's
  `rpm_any` tree because CrowdSec publishes no EL10 directory; then the
  `crowdsec` RPM through `dnf.packages`.

The package install is the first pass; a second deploy enables and starts the
`crowdsec` unit through `systemd.service`, which is what the Local API calls and
`acquis_config`'s reload need. It rides separately because a deploy's facts are
gathered before any of its commands run. Every request is idempotent and
elevated, so a converged host plans no change. The start step is the one an
occupied port can stop: the Local API binds `127.0.0.1:8080`, which is where the
[`caddy` article examples](../../articles/caddy.md) leave their demonstration
backend running on the shared Ubuntu host, so that deploy has to be taken down
before CrowdSec comes up there. A stale redirect on the same port fails more
confusingly than an occupied one, and is what issue #121's crowdsec cluster
recorded: a `nat`-table rule sending `tcp dport 8080` to `:80` — the
[`firewall` role](../../roles/firewall.md)'s `forwarded_tcp_ports` forward,
which that role example's undo pass leaves loaded in the kernel — lets the
Local API bind and list `127.0.0.1:8080` while the `OUTPUT`-chain copy of the
rule carries the engine's own login to the redirect's target. CrowdSec exits
with `while initializing LAPIClient: authenticate watcher ... connect:
connection refused`, its postinst fails with it and dpkg keeps the package
`iF`, which fails every example in the directory. `sudo nft -a list table ip
nat` shows the rule and its handle; deleting it hands the port back, the unit
starts, and `sudo dpkg --configure crowdsec` completes.

`Alpine` is deliberately absent from `SUPPORTED_FAMILIES` and has no entry in
the helper's provisioning table. CrowdSec publishes deb and rpm packages
through packagecloud and documents no Alpine repository; Alpine 3.22 and 3.25
carry no `crowdsec` or `crowdsec-openrc` package in `main`/`community` (only the
standalone `cs-firewall-bouncer`), and their stable `testing` repository URL
does not exist. CrowdSec exists in Alpine `edge/testing` only, requiring newer
`abseil`/`re2` sonames Alpine 3.22 cannot resolve, and mixing edge repositories
into a stable branch is unsupported. The helper therefore never provisions or
contacts an Alpine host. Every operation request carries `when=is_supported`,
and the fact scripts — `gather_fact` takes no `when` parameter — filter their
host list with the same predicate, so an Alpine host is named on a
`== Skipped (when guard is_supported): ... ==` line and never connected; its
requests render `[skipped: when guard is_supported]` in the plan. The examples
use the same per-family escalation through `privilege_kwargs(host.family)`
(`sudo` on both supported families).

The module registers bouncers in the Local API and drives no firewall-bouncer
daemon. Active blocking on a real host additionally needs the distribution's
firewall bouncer package (`crowdsec-firewall-bouncer-nftables` or
`crowdsec-firewall-bouncer-iptables` on Ubuntu and RedHat) configured with an
API key; that daemon is outside this module and is not provisioned here.

The operation examples run a dry plan and then apply it; `--check` stops after
the plan and makes no host changes. They also undo their own runtime changes in
a cleanup pass driven from a `finally`, using read-only snapshots captured
before planning: decisions deletes only the three decisions it added (an IP ban,
a CIDR range ban and a captcha decision), bouncer removes the registration it
added, machine deletes the enrollment and its demo-only credentials file,
collections reconciles back to the original exact set after exercising both the
plural and singular operations, and acquisition configuration removes or
restores both demo files and reloads the running unit. `hub_upgrade` is
irreversible and makes no cleanup run. The inventory script covers all seven
facts, including `CrowdSecAcquisConfigFile` on the default path and on an absent
non-default path.

Review the plan before running: decision, bouncer, machine and collection
operations mutate real state. Replace the machine example's demonstration
password before use.

## Inventory

The inventory script gathers the version, decisions, collections, bouncers,
machines and Hub status plus both acquisition-file reads in inventory order,
with per-family elevation.

::: crowdsec_inventory
    options:
      members: []

## Decisions

[`crowdsec.decision`][reemote.modules.crowdsec.crowdsec.decision] adds and
removes decisions, matching value, scope and decision type. The example
exercises an IP ban, a CIDR range ban and a captcha decision with its own
duration and reason; its restore pass deletes only the decisions it added. Run
it with `--inventory inventory.json` (add `--check` to stop after the plan).

::: crowdsec_decisions
    options:
      members: []

## Bouncers

[`crowdsec.bouncer`][reemote.modules.crowdsec.crowdsec.bouncer] registers or
removes a remediation component by name. The example registers a bouncer with an
API key supplied through `CROWDSEC_BOUNCER_API_KEY` (the key rides a private
spool and stays out of plans and logs) and its restore pass removes the
registration it added. Run it with `CROWDSEC_BOUNCER_API_KEY=...` and
`--inventory inventory.json` (add `--check` to stop after the plan).

::: crowdsec_bouncer
    options:
      members: []

## Machines

[`crowdsec.machine`][reemote.modules.crowdsec.crowdsec.machine] enrolls or
deletes a Log Processor, sending the password through a private spool and
writing the generated credentials file. The example uses a non-default
`credentials_path` and `api_url`; its restore pass deletes the enrollment and
the demo-only credentials file. Run it with `--inventory inventory.json` (add
`--check` to stop after the plan).

::: crowdsec_machine
    options:
      members: []

## Collections

[`crowdsec.collections`][reemote.modules.crowdsec.crowdsec.collections]
reconciles the complete collection set; `collection` is the singular companion.
The example requests an exact set through `collections`, then installs and
removes a second collection through both branches of `collection`; its restore
pass reconciles back to the pre-demo snapshot. Run it with
`--inventory inventory.json` (add `--check` to stop after the plan).

::: crowdsec_collections
    options:
      members: []

## Hub upgrades

[`crowdsec.hub_upgrade`][reemote.modules.crowdsec.crowdsec.hub_upgrade] always
refreshes the Hub index and upgrades only when installed items are outdated. The
operation is irreversible, so the example has no restore pass. Run it with
`--inventory inventory.json` (add `--check` to stop after the plan).

::: crowdsec_hub_upgrade
    options:
      members: []

## Acquisition configuration

[`crowdsec.acquis_config`][reemote.modules.crowdsec.crowdsec.acquis_config]
installs complete YAML through an unprivileged spool and an elevated install,
optionally reloading CrowdSec. The example writes two demo-scoped files — one
with `reload=True` and a non-default `mode`, one with `reload=False` — and its
restore pass removes or restores both and reloads the running unit. Run it with
`--inventory inventory.json` (add `--check` to stop after the plan).

::: crowdsec_acquis_config
    options:
      members: []
