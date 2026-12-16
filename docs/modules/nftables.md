# nftables module

The `nftables` module reads structured `nft -j list ruleset` JSON and manages
individual tables, chains, sets, rules, and complete atomic rulesets. Targeted
operations never flush unrelated firewall state. It does not install the `nft`
tooling or manage `firewalld`/`ufw`; compose package-manager and those firewall
namespaces separately.

## Facts

::: reemote.modules.nftables.nftables
    options:
      show_root_heading: false
      members:
        - NftablesRuleset
        - NftablesTables
        - NftablesChains
        - NftablesSets
        - NftablesRules

## Operations

::: reemote.modules.nftables.nftables
    options:
      show_root_heading: false
      members:
        - table
        - chain
        - set
        - set_elements
        - rule
        - ruleset

<!---

All five facts share one transport and one pure JSON normalizer. The normalized
ruleset contains `tables`, `chains`, `sets`, `maps`, and `rules`; the projection
facts return tuple-keyed dictionaries or rule lists. `NftablesSets` includes both
named sets and maps. Chain records expose JSON's `prio` as both `prio` and
`priority`; set records expose `type` as `set_type` plus normalized `flags` and
`elements`.

Reading nftables state needs CAP_NET_ADMIN. Every fact first runs
`nft -j list ruleset || sudo -n nft -j list ruleset`. A permission refusal retries
through the inventory-selected privileged transport. A missing `nft` raises
`CommandNotFoundError`; an unsatisfied privilege requirement raises
`PrivilegeError`. A host with no elevation mechanism reports unobservable state
as the normal empty shape rather than a permission failure.

`table` compares `NftablesTables` and adds or deletes only the named table.
`chain` compares type, hook, priority and policy. A policy-only change uses
`nft chain ... '{ policy ...; }'`, preserving the chain and its rules. A changed
base-chain binding requires delete-and-recreate because nftables cannot alter a
chain's hook in place. Standard named priorities (`raw`, `mangle`, `dstnat`,
`filter`, `security`, `srcnat`) are normalized to their numeric values for
comparison with JSON output.

`set` compares the element type, flags and timeout, recreating only the named set
when its definition changes. `set_elements` batches missing additions and, with
`exclusive=True`, deletions of unrequested members. It does not recreate the set.

`rule` uses a stable `comment` as the ownership key when supplied. A changed rule
with the same comment is deleted by handle and re-added; unrelated rules are not
matched. Without a comment, common nft JSON expressions are rendered back to nft
syntax and compared after normalizing equality operators and comment placement.
`position="insert"` uses `nft insert rule`; the default appends. Deletion always
uses the rule handle rather than textual matching.

`ruleset` is deliberately non-idempotent. With `validate=True` it yields a
check-only `nft -c -f -` command followed by the atomic `nft -f -` load
(`nft -c -f <src>` and `nft -f <src>` when `src` is used). `src` accepts a
host-side path; controller-side content should first be uploaded with
`files.put` or installed with `files.install`. `flush=True` explicitly prepends
`flush ruleset` and is the only operation in this module that replaces the whole
ruleset.

The proposal's `name` parameter for `table`, `chain`, and `set` is deliberately
renamed to `table_name`, `chain_name`, and `set_name`: `op()` reserves `name` for
the human-readable request label, so retaining `name` would make the operations
impossible to call through the normal public request API.

Every mutating operation needs root; flag its request `sudo=True`, `doas=True`
or the inventory's selected privilege mechanism.

## Examples

The scripts under [`examples/modules/nftables/`](../examples/modules/nftables.md)
cover all five facts and all six operations. They take the inventory file named
by `--inventory` (e.g. `inventory.json`), validated up front with
`validate_inventory`, assume the `nftables` package is already present (run the
standalone `provision_nftables.py --inventory inventory.json --present True` /
`--present False` first), and connect for real; they never run as part of the
offline pytest suite. All three families are supported, so every inventory host
is managed without a family guard. Each mutation selects `sudo` on Ubuntu and
RedHat or passwordless `doas` on stock Alpine, the facts elevate internally, and
the mutating examples take `--check` and undo their own changes in a cleanup
pass.

-->
