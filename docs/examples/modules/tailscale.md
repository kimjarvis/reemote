# Module examples: Tailscale

Scripts under `examples/modules/tailscale/` demonstrate the four facts and four
operations of the [`tailscale`](../../modules/tailscale.md) module. They read
and validate `inventory.json` and first await the sibling
`provision_tailscale.py`, because the demo hosts ship no Tailscale: the helper
installs the `tailscale` package from the vendor repository — the apt tree
keyed by the Ubuntu release codename and the RPM tree by the enterprise Linux
major version, both read from the `LinuxDistribution` fact, while Alpine takes
it from the community repository — then enables and starts the daemon
(`tailscaled` under systemd, the package-named `tailscale` OpenRC script on
Alpine). Authentication is deliberately not provisioned. Review the inventory
and dry-run plan before applying; the offline pytest suite never connects to
these hosts.

The read-only scripts `tailscale_tailscale_status.py`,
`tailscale_tailscale_ips.py`, `tailscale_tailscale_prefs.py`, and
`tailscale_tailscale_peer_count.py` gather one fact per host and print JSON.

## Authenticating a node

`tailscale.ensure_authenticated` reads `TAILSCALE_AUTH_KEY` from the controller
environment. The key is transferred through a private temporary file and removed
after use, so plans and logs contain only the spool path.

::: tailscale_ensure_authenticated
    options:
      members: []

## Configuring preferences

`tailscale.configure_node` compares each requested flag with
`TailscalePrefs` and uses `tailscale set`, preserving unspecified preferences.
The example requests the same state twice to demonstrate apply-phase idempotence.

::: tailscale_configure_node
    options:
      members: []

## Ensuring connection state

`tailscale.ensure_connection_state` connects only nodes that are not already
running. Installing the client and starting the daemon is the provisioning
helper's job, and authenticating a fresh node stays the
`tailscale_ensure_authenticated.py` example's own. Because `tailscale up` on a
node that has never enrolled prints a login URL and waits for a browser, that
example reads `TailscaleStatus` first and exits naming the logged-out hosts
instead of sending a command nothing would unblock.

::: tailscale_ensure_connection_state
    options:
      members: []

## Enabling forwarding

`tailscale.configure_ip_forwarding` reconciles runtime IPv4 and IPv6 forwarding.
The example also composes `sysctl.setting` to persist both values across reboot.

::: tailscale_configure_ip_forwarding
    options:
      members: []
