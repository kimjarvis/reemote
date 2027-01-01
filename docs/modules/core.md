<!-- core module page with embedded response fields. -->

# core module

The `core` module exposes the read-only `Shell` fact — an arbitrary shell
command (optionally with environment variables) issued on the host and
returned whole as its exit status, standard output and standard error. It
ships no operations; to run a mutating command
use the [`actions`](../actions.md) `Shell` action, and compose other namespaces
to act on what it reports.

::: reemote.modules.core.core
    options:
      show_root_heading: false
      members:
        - Shell
