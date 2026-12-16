# Privilege demonstrations

Scripts under `examples/core/privilege/` — scenarios that cross
module boundaries to show privilege escalation. Each example reads the
inventory file named by `--inventory` (e.g. `inventory.json`, validated up
front with `validate_inventory`) and attaches its own `privilege` section to
the loaded entries it elevates on (the shared file carries none): the sudo
example supplies `REEMOTE_SUDO_PASSWORD`, the su and combined examples
`REEMOTE_SU_PASSWORD` — operator secrets read from the environment at run
time and never a committed value — while the doas example is passwordless.
Privilege remains an *inventory* parameter, never a deploy-script one. See the
[Examples overview](../../examples.md) for the shared "connects for real" warning
and the error-reporting contract every script follows.

`provision_privilege.py` is the directory's standalone prerequisite and
teardown program, not a rendered example: it installs the *supporting
software* the demos elevate with — `sudo` on the Alpine hosts whose image
omits the binary (elevated over the family's own `doas`) together with a
`/etc/sudoers.d/reemote-root` drop-in restoring the stock `root ALL=(ALL:ALL)
ALL` grant that cloud-init's rewrite of Alpine's `/etc/sudoers` dropped,
`doas` and its `permit nopass` grant on Ubuntu, and the `reemote_su_demo`
account (with its password set from `REEMOTE_SU_PASSWORD`) on every family —
and `--present False` removes exactly that again, including the drop-in and
the `opendoas` binary newer Ubuntu releases hide behind the `doas` name. Run
`uv run python examples/core/privilege/provision_privilege.py --inventory
inventory.json --present True` before the demos and the same command with
`--present False` afterwards. The examples assume that software is present:
they import utility functions such as `inventory_parser` and the
`PACKAGE_MODULES`/`DEMO_FILE` constants from the helper, never its
provisioning actions, and they undo their own changes.

The sudo and doas examples manage the same vehicle through each host's own
escalator — install `nano`, then create and remove the shared
`/etc/reemote-privilege-demo` marker with `files.install` and `files.file` —
so each run shows an elevated package transaction and an elevated file
install and removal, and nothing starts a service that could take port `80`.
The `su` example writes its two markers inside the `reemote_su_demo` account's
own home (one as the account via `su=True`, one via `sudo -u
reemote_su_demo`), and the combined example one chained marker in the same
home — each created and removed inside the same deploy. Every demo is
self-restoring: the deploy removes the artifacts it creates again (`nano` is
uninstalled where the image does not ship it — the Ubuntu images do, so their
install request is a no-op and the package stays as found — and every marker
is removed in the same run), and a `finally` cleanup repeats those removals
idempotently so even a failed run leaves no residue. The dry plan shows each
removal as no-change, because the creation it undoes has not applied yet; the
apply phase re-reads per request, so the removals genuinely
fire. Only the doas demo filters hosts, and for a reason the fleet cannot be
provisioned around:

- `sudo` is in all three families' repositories, but a stock Alpine image
  installs none of it — the provisioning bracket installs it there (plus the
  root sudoers drop-in the doas-then-sudo chain needs). `privilege_sudo_pw.py`'s
  deploy carries no guard at all, so every host is contacted and none logs a
  skipped line.
- `doas` is native to Alpine and in Ubuntu's repository, and in **no**
  Enterprise Linux repository — not the EL 10 base set, AppStream, CRB or
  EPEL — so `privilege_doas.py` composes the named `supports_doas` guard
  (`host.family in ("Alpine", "Ubuntu")`) onto both its deploy and its
  cleanup, whose RedHat hosts render as skipped. The provisioning bracket
  installs the Ubuntu package and writes the `/etc/doas.conf` `permit nopass`
  line the deb does not ship.
- `su` authenticates the *target account's own* password, and no account on
  the fleet — not even `root`, whose password is locked on the Enterprise
  Linux images — has one to give. The provisioning bracket creates the
  unprivileged `reemote_su_demo` account on every family and sets its password
  from the operator's `REEMOTE_SU_PASSWORD`; `privilege_su.py` elevates to
  that account everywhere and contrasts `su=True` with `sudo=True` under a
  non-root `sudo_user` — the `sudo -u reemote_su_demo` form.

## Elevating with a sudo password

One deploy, no family guard, run against every loaded inventory entry with
`uv run python examples/core/privilege/privilege_sudo_pw.py --inventory
inventory.json` (`--check` stops after the dry plan): the run-as user and a
plain-text `sudo_password` — the login user's password, exported as
`REEMOTE_SUDO_PASSWORD` — are attached to all of them. The operations still
only *ask* to elevate with `sudo=True`; the credential comes from the
inventory alone, and the driver supplies it through a generated askpass
helper (`sudo -A`, no TTY) without ever logging it — the `NOPASSWD` rules on
the demo hosts mean sudo never has to consult that helper.
It also shows how a rejected credential is reported: `main` catches
[`PrivilegeError`][reemote.hosts.PrivilegeError] and prints one line naming the
host, instead of surfacing sudo's three password retries as a traceback.

::: privilege_sudo_pw
    options:
      members: []

## Elevating with su

The `su` counterpart of the sudo-password example in mechanism, not in target:
where sudo elevates the *login* user to root, `su` authenticates the *target
account's own* password and becomes that account — and no account on the demo
fleet has a password to give. The provisioning bracket supplies the target:
`provision_privilege.py --inventory inventory.json --present True` creates the
unprivileged `reemote_su_demo` account on every family and sets its password
from the operator's `REEMOTE_SU_PASSWORD` (the `TAILSCALE_AUTH_KEY` tradition —
the script exits up front, naming the variable, when it is unset). Run it with
`REEMOTE_SU_PASSWORD=... uv run python examples/core/privilege/privilege_su.py
--inventory inventory.json`. Its four operations are exactly what that account
can genuinely perform — create and remove a marker in its own home flagged
`su=True`, then create and remove a second marker flagged `sudo=True` under
the same `privilege` section's non-root `sudo_user`, which renders as
`sudo -u reemote_su_demo` — so the demo depends on no `httpd`, no family guard
and no host state beyond the provisioned account, and both success paths run on
all three families. reemote
runs a *default* `su <user> -c` (no login shell) and, since `su` has no
askpass mechanism, pipes the password to su's stdin through a generated
helper. The credential comes from the inventory alone and never reaches the
log, and a rejected password surfaces as a single
[`PrivilegeError`][reemote.hosts.PrivilegeError] naming the host.

::: privilege_su
    options:
      members: []

## Elevating with doas

The `doas` counterpart of the sudo-password example: the same vehicle,
flagged `doas=True` instead, run with
`uv run python examples/core/privilege/privilege_doas.py --inventory
inventory.json` against the Alpine and Ubuntu hosts whose loaded inventory
entries are given a `privilege` section carrying only a `doas_user` — no
password. The operations only *ask* to elevate with `doas=True`; reemote
always runs `doas -n` (non-interactive), because `doas` has no askpass
mechanism and asyncssh channels offer no TTY. doas is therefore *passwordless*:
the host must grant the login user a `permit nopass` rule in `/etc/doas.conf`
— which Alpine's image already carries and the provisioning bracket writes on
Ubuntu — and a denied rule surfaces as a single
[`PrivilegeError`][reemote.hosts.PrivilegeError] naming the host.

::: privilege_doas
    options:
      members: []

## Combining escalations

`privilege_combined.py` flags `sudo=True` and `su=True` on the same requests,
run with
`REEMOTE_SU_PASSWORD=... uv run python examples/core/privilege/privilege_combined.py
--inventory inventory.json`. reemote applies the escalations in a fixed order
— `doas` then `sudo` then `su` — so the log shows
`sudo su reemote_su_demo -c '<shell>'`: sudo becomes root, and root's `su`
becomes the demo account (root's `su` does not authenticate, so the account's
password rides along unused). A static per-family helper adds `doas=True`
where a doas exists — Alpine's image ships it and Ubuntu's gets it from the
provisioning bracket — extending the chain to the full
`doas -n sudo su reemote_su_demo -c '<shell>'`, while the two RedHat hosts,
whose repositories carry no doas package at all, run the `sudo` + `su` pair
alone. That middle `sudo` runs as root, which is what the Alpine root drop-in
exists for: cloud-init's rewrite of Alpine's `/etc/sudoers` drops sudo's
stock root grant, and the provisioning bracket restores it so the full chain
runs there too.

::: privilege_combined
    options:
      members: []
