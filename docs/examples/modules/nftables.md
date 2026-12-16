# Module examples: nftables

Scripts under `examples/modules/nftables/` demonstrate the five facts and six
operations of the [`nftables`](../../modules/nftables.md) module. They parse and
validate the inventory file named by `--inventory` (e.g. `inventory.json`),
connect for real, and assume the supporting software is already provisioned:
run the standalone `provision_nftables.py` before the examples. All three
reemote families — Ubuntu, RedHat and Alpine — are supported, so there is no
family guard and every inventory host is managed. Review the inventory and
dry-run plan before applying; the offline pytest suite never connects to these
hosts.

The provisioning helper (`provision_nftables.py`) is not rendered here — it is
the standalone prerequisite and teardown program the scripts below assume, not
a per-fact or per-operation demonstration. It takes a required `--inventory`
(`-i`) path to an existing file (help `"inventory file"`, no default) and a
required boolean `--present` (`-p`): `--present True` installs the `nftables`
package (the `nft` binary) through `apt.packages` on Ubuntu, `dnf.packages` on
RedHat and `apk.packages` on Alpine, recording a marker only on hosts where the
package was missing; `--present False` removes the package only where that
marker exists and restores those hosts to their pre-provision state, leaving a
pre-existing installation as found. Neither direction enables or starts the
`nftables` service, because distro default rulesets can block incoming
connections — including SSH — once loaded; the helper docstring notes the
per-family service, persistence and reload commands and the lockout precautions.
The examples assume nftables is present, only import utility functions from this
helper (`inventory_parser` and `privilege_kwargs`), and never call its
provisioning action.

Every mutating example spreads `privilege_kwargs(host.family)` — `sudo` on
Ubuntu and RedHat, passwordless `doas` on stock Alpine, which ships no `sudo` —
into its requests. The read-only nftables facts elevate internally through a
passwordless sudo probe and the inventory-selected privileged transport, so
their examples pass only the fact's own filter arguments.

The operation examples run a dry plan and then apply it; `--check` stops after
the plan and makes no host changes. Each also undoes its own host changes in a
cleanup pass driven from a `finally`: the mutating examples remove the dedicated
demo tables they can leave behind (and the ruleset example also removes the
staged ruleset file it installed), so a run leaves the host's unrelated firewall
state as found. A cleanup failure after a successful apply exits non-zero; a
cleanup failure after a failed apply is reported without masking the original
error, and cleanup is skipped under `--check`.

The five read-only scripts gather facts and print JSON; they take `--inventory`
but no `--check` and make no host changes. `nftables_ruleset.py` reads the whole
normalized ruleset; `nftables_tables.py` reads all tables and then only
`family="ip"`; `nftables_chains.py`, `nftables_sets.py` and `nftables_rules.py`
each read everything and then a table/chain-scoped projection. They are not
rendered below because the fact API pages already document their return shapes.

## Ensuring a table

`nftables.table` adds or removes only the named table. The script ensures
`inet reemote_demo` twice (the second request is an apply-phase no-op), creates
and removes `inet reemote_demo_extra` to exercise deletion, and creates and
removes `ip reemote_demo_ip` to cover a non-default family; its cleanup removes
all three if left behind. Run it with `--inventory inventory.json` (add
`--check` to stop after the plan).

::: nftables_table
    options:
      members: []

## Ensuring a base chain

`nftables.chain` creates base and regular chains and compares type, hook,
priority and policy. A policy-only change is applied in place, preserving
existing rules; a changed base-chain binding is replaced atomically. The script
ensures an `input` filter chain twice, creates a regular `helper` chain twice,
changes `forward_demo`'s policy from accept to drop and back in place (leaving
the input chain untouched), replaces a base-chain binding from priority
`filter` to `mangle`, removes the temporary chains, and its cleanup drops the
demo table. Run it with `--inventory inventory.json` (add `--check` to stop
after the plan).

::: nftables_chain
    options:
      members: []

## Ensuring a set definition

`nftables.set` manages the named set's element type, flags and timeout,
recreating only that set when its definition changes. The script creates the
IPv4 interval set `trusted` twice (a converged repeat), creates an expiring set
with a one-hour timeout and then changes it to thirty minutes so the definition
is replaced, and creates and removes a default ephemeral set. Its cleanup drops
the demo table. Run it with `--inventory inventory.json` (add `--check` to stop
after the plan).

::: nftables_set
    options:
      members: []

## Reconciling set elements

`nftables.set_elements` adds missing members and, with `exclusive=True`,
removes unrequested members in one batched transaction without replacing the
set definition. The script adds two documentation ranges twice, shrinks them
exclusively to `192.0.2.0/24`, adds a further range non-exclusively, then
makes a final exclusive request for `10.0.0.0/8` and `192.0.2.0/24` that adds
the first and removes `198.51.100.0/24` in the same batched transaction. Its
cleanup drops the demo table. Run it with `--inventory inventory.json` (add
`--check` to stop after the plan).

::: nftables_set_elements
    options:
      members: []

## Ensuring an owned rule

`nftables.rule` matches a stable comment for idempotent updates and handle-based
deletion, and compares normalized expressions when no comment is supplied. The
script ensures a TCP port 22 accept rule tagged `reemote:ssh` twice, replaces
an owned port 2525 rule from accept to drop under the same comment (atomically
deleting its handle and adding the replacement) and repeats it, adds a
comment-free rule twice and removes it, inserts a rule with `position="insert"`
and removes it, then its cleanup drops the demo table. Run it with
`--inventory inventory.json` (add `--check` to stop after the plan).

::: nftables_rule
    options:
      members: []

## Validating and loading a ruleset

`nftables.ruleset` validates with `nft -c -f -` for inline input (or
`nft -c -f <path>` for `src`) before atomically loading the ruleset. The default
`flush=False` preserves tables and rules managed by other software, so the demo
never uses `flush=True`. The script loads a dedicated
inline ruleset with validation, stages a host-side ruleset file with
`files.install` and loads it through `src` with validation, and loads a third
inline ruleset with `validate=False`; its cleanup removes all three tables and
the staged file. Run it with `--inventory inventory.json` (add `--check` to
stop after the plan).

::: nftables_ruleset_apply
    options:
      members: []
