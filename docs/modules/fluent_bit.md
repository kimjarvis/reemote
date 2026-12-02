# fluent_bit module

The `fluent_bit` module reads Fluent Bit version, configuration, plugin and buffer
state, and manages the distribution package, pipeline configuration and daemon
service. It supports classic `.conf` pipelines and the systemd or OpenRC service
managers found on reemote's Linux targets.

The module manages the distribution package named `fluent-bit`; it does not add
the upstream Fluent Bit repository or run the upstream installer script. Ensure
your target repositories provide the package before calling `install`.

## Facts

::: reemote.modules.fluent_bit.fluent_bit
    options:
      show_root_heading: false
      members:
        - FluentBitVersion
        - FluentBitConfigCheck
        - FluentBitConfigCheckResult
        - FluentBitPlugins
        - FluentBitBufferStats

`FluentBitVersion` returns the installed version, or `None` when neither the PATH
executable nor `/opt/fluent-bit/bin/fluent-bit` is available. `FluentBitPlugins`
parses the compiled input, filter, output and processor sections of
`fluent-bit --help` into sorted, qualified names such as `input:tail` and
`output:stdout`. Externally loaded plugins are not included.

`FluentBitConfigCheck` dry-runs one configuration and returns a serializable
`FluentBitConfigCheckResult`. Invalid content or a missing binary is represented
by `valid=False` and diagnostic `errors`, rather than aborting the gather.
`FluentBitBufferStats` reads `/api/v1/storage` from Fluent Bit's local monitoring
HTTP endpoint. The daemon must enable its HTTP server and `storage.metrics`;
unavailable endpoints, missing `curl`, malformed JSON and non-object JSON all
return an empty dictionary.

## Operations

::: reemote.modules.fluent_bit.fluent_bit
    options:
      show_root_heading: false
      members:
        - install
        - configure
        - pipeline_include
        - service

`install` uses the host's normalized distribution family to select apt, dnf or
apk, then compares the requested package version with that manager's installed
package fact. An already-installed package yields no command; `present=False`
removes it. The upstream tarball installer is deliberately not used.

`configure` installs a main classic configuration and optional `parsers.conf` and
`plugins.conf` streams beside it. The source arguments are seekable, IO-only
streams, not controller-side paths. The streams are rewound before every read so
the same requests can be materialized in prepare and apply. The main file is
spooled, validated with `fluent-bit --dry-run`, and only then atomically installed;
validation failure leaves the existing destination untouched. Parser and plugin
snippets are not standalone pipelines and are not dry-run independently.

When any configuration file changes, `configure` starts a stopped service or
restarts an already-running one, unless `restart_on_change=False`. Unchanged
content yields no file or service commands. Staged validation resolves relative
includes from the spool directory, so use absolute include paths or disable
validation when a configuration depends on relative includes.

`pipeline_include` manages one classic-format fragment by content or removes it
with `present=False`. Validation is opt-in because ordinary include fragments are
not complete configurations.

`service` selects systemd or OpenRC from the host's init-system fact and yields
only runtime or boot-state deltas. An explicit `restarted=True` restarts an
already-running service and is ignored when `running=False`.

Package installation and configuration/service mutations normally require root:
flag those requests with `sudo=True`. Fact gathers are read-only and do not
require elevation unless the chosen configuration or monitoring endpoint is
otherwise inaccessible.
