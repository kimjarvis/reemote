# Module examples: nftables

Scripts under `examples/modules/nftables/` demonstrate the five facts and six
operations of the [`nftables`](../../modules/nftables.md) module. They read and
validate `inventory.json`, then hand the sibling `provision_nftables.py` program
to the shared drivers in `nftables_example_common.py` explicitly —
`run_example(inventory, deploy, provision=provision_nftables)` — so `nftables`
is installed where it is missing before the example connects for real. When the
sweep leaves the directory, `deprovision_nftables.py` drops the demo table
`inet reemote_demo` the mutating scripts create, keeping the base-image-owned
package. Every mutation selects its family's escalator — `sudo` on Ubuntu and
RedHat, `doas` on stock Alpine — and carries `when=is_nftables_host`, because the
demo Alpine kernel has no `nf_tables` module and cannot open nft's Netlink socket
even as root. The other three hosts reconcile a real ruleset; Alpine renders as
skipped. Review the inventory and dry-run plan before applying.

The five read-only scripts gather one fact per host and print JSON:
`nftables_ruleset.py`, `nftables_tables.py`, `nftables_chains.py`,
`nftables_sets.py`, and `nftables_rules.py`. They are not rendered below because
the fact API pages already document their return shapes.

## Ensuring a table

`nftables.table` adds or removes only the named table. The script ensures
`inet reemote_demo` twice, making the second request a no-op during apply.

::: nftables_table
    options:
      members: []

## Ensuring a base chain

`nftables.chain` creates a base chain with a filter hook. A policy-only change is
applied in place, preserving existing rules. The script yields the chain request
twice to demonstrate apply-phase idempotence.

::: nftables_chain
    options:
      members: []

## Ensuring a set definition

`nftables.set` manages the named set's type, flags and timeout. The script creates
an IPv4 interval set named `trusted` in the demo table.

::: nftables_set
    options:
      members: []

## Reconciling set elements

`nftables.set_elements` adds missing members and, with `exclusive=True`, removes
unrequested members. The script reconciles two documentation ranges without
replacing the set definition.

::: nftables_set_elements
    options:
      members: []

## Ensuring an owned rule

`nftables.rule` matches a stable comment for idempotent updates and handle-based
deletion. The script ensures a TCP port 22 accept rule tagged `reemote:ssh` in a
dedicated demo chain.

::: nftables_rule
    options:
      members: []

## Validating and loading a ruleset

`nftables.ruleset` validates with `nft -c -f -` before atomically loading the
ruleset. The default `flush=False` preserves tables and rules managed by other
software. This operation always performs the validate-and-load work.

::: nftables_ruleset_apply
    options:
      members: []
