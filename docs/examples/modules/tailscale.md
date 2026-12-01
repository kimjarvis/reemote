# Module examples: Tailscale

Scripts under `examples/modules/tailscale/` demonstrate the four facts and four
operations of the [`tailscale`](../../modules/tailscale.md) module. They read and
validate `inventory.json`, connect for real, and assume Tailscale is installed
and `tailscaled` is running. Review the inventory and dry-run plan before
applying; the offline pytest suite never connects to these hosts.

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
running. Package installation and daemon management are intentionally separate.

::: tailscale_ensure_connection_state
    options:
      members: []

## Enabling forwarding

`tailscale.configure_ip_forwarding` reconciles runtime IPv4 and IPv6 forwarding.
The example also composes `sysctl.setting` to persist both values across reboot.

::: tailscale_configure_ip_forwarding
    options:
      members: []
