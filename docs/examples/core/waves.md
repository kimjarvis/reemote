# Wave demonstrations

Scripts under `examples/core/waves/` — one scenario each for the five
wave primitives (`fact`, `act`, `checkpoint`, `control` and `scoped`, built by
the constructors documented in [Stages](../../stages.md)) plus typed variables
([`resolve_vars`][reemote.rolevars.resolve_vars]), the
[`run_waves`][reemote.drivers.run_waves] driver, the
[`format_waves`][reemote.drivers.format_waves] tree and a narrower `dry` — the
material the [guide](../../guide.md#roles-are-resumable-deploys) introduces but
a 400-line role teaches badly. Each file runs over SSH against the inventory
file named by `--inventory` (e.g. `inventory.json`, validated up front with
`validate_inventory`) through `run_waves` with the default host factory, and
picks each family's own vocabulary from the entry's static `family`:
`apt`/`dnf`/`apk` for packages, `sudo`/`sudo`/`doas` for escalation and
`systemd`/`openrc` for services. Every script is **self-undoing**: a cleanup
deploy in a `finally` stops what it started, removes what it wrote and
uninstalls what it installed, so a run leaves the fleet as the sweep found it.

There is no supporting software to provision: the examples install their own
demo packages (`nginx` on the act, fact, handler and report scripts, `jq` on
the scoped, relay, typed-variables and dry-preview ones; `control_fetch`
installs nothing) and remove them again. The directory's
`provision_waves.py` is the standalone provisioner the sweep brackets the run
with -- required `--inventory`/`-i` and `--present`/`-p`, both directions
read-only. `--present True` preflights the fleet (validates the inventory,
reads `LinuxDistribution` on every host) and fails if demo artifact residue
from an earlier run survived; `--present False` is the teardown check after a
sweep, failing if anything survived:

```bash
uv run python examples/core/waves/provision_waves.py --inventory inventory.json --present True
```

Each example runs the same way, from the repository root, with the inventory
file named by `--inventory` (e.g. `inventory.json`):

```bash
uv run python examples/core/waves/barrier_fact.py --inventory inventory.json
```

## Branching on a `fact` barrier, in one stream

::: barrier_fact
    options:
      members: []

## A handler as an in-stream `checkpoint`

::: checkpoint_handler
    options:
      members: []

## An `act` probe whose result is data

::: barrier_act
    options:
      members: []

## A `control` fetch whose input comes from a fact

::: control_fetch
    options:
      members: []

## Two instances of one role, no collapse

::: scope_two_instances
    options:
      members: []

## Relaying a child role's outputs to a sibling

::: role_outputs_relay
    options:
      members: []

## Typed role variables and their precedence

::: vars_typed
    options:
      members: []

## What `dry=True` can no longer preview

::: dry_one_wave
    options:
      members: []

## The wave tree, printed

::: run_waves_report
    options:
      members: []
