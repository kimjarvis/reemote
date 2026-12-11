# Privilege demonstrations

Scripts under `examples/demonstrations/privilege/` — scenarios that cross
module boundaries to show privilege escalation. Each reads the shared
`inventory.json` from the current working directory (parsed and validated
with `validate_inventory`) and attaches its own `privilege` section to the
loaded entries it elevates on (the shared file carries none): the sudo and su
examples supply a plain-text password — `REEMOTE_SUDO_PASSWORD` and
`REEMOTE_SU_PASSWORD`, operator secrets read from the environment at run time
and never a committed value — while the doas example is passwordless.
Privilege remains an *inventory* parameter, never a deploy-script one. See the
[Examples overview](../../examples.md) for the shared "connects for real" warning
and the error-reporting contract every script follows.

The sudo and doas examples manage the same vehicle through the family's own
package manager — install `nano`, then remove the root-owned `/etc/nanorc` that
package owns — so each run shows one elevated package transaction and one
elevated file removal, and neither starts a service that could take port `80`.
Only one of the three scripts still filters hosts, and for a reason the fleet
cannot be provisioned around:

- `sudo` is in all three families' repositories, but a stock Alpine image installs
  none of it. `privilege_sudo_pw.py` therefore awaits `provision_sudo` from the
  sibling `provision_privilege.py` first: it puts the binary on the Alpine hosts
  with the family's own `doas`, and writes no sudoers file, because cloud-init has
  already dropped the login user's `NOPASSWD: ALL` rule into `/etc/sudoers.d` on
  every family in the fleet. Its deploy carries no guard at all, so every host is
  contacted and none logs a skipped line.
- `doas` is native to Alpine and in Ubuntu's repository, and in **no** Enterprise
  Linux repository — not the EL 10 base set, AppStream, CRB or EPEL — so
  `privilege_doas.py` composes the named `supports_doas` guard
  (`host.family in ("Alpine", "Ubuntu")`), whose RedHat hosts render as skipped.
  Its `provision_doas` step installs the Ubuntu package and writes the
  `/etc/doas.conf` `permit nopass` line the deb does not ship.
- `su` authenticates the *target account's own* password, and no account on the
  fleet — not even `root`, whose password is locked on the Enterprise Linux
  images — has one to give. `privilege_su.py` therefore awaits
  `provision_privilege.provision_su` first, which creates the unprivileged
  `reemote_su_demo` account on every family and sets its password from the
  operator's `REEMOTE_SU_PASSWORD`. Its deploy carries no guard at all: its two
  operations are exactly what that account can genuinely do, so every host is
  contacted and the `su=` success path is covered on all three families.

`deprovision_privilege.py` is the directory's boundary teardown: it removes the
`reemote_su_demo` account, its home and any leftover credential spool, purges the
sudo and doas installs — including the `opendoas` binary that newer Ubuntu
releases hide behind the `doas` name — deletes the grant file it wrote, removes
`nano` where the image did not ship it, and reinstalls the package on Ubuntu with
`--force-confmiss`, because dpkg otherwise honours the demos' deletion of the
`/etc/nanorc` conffile. The helper is also runnable on its own with
`uv run python examples/demonstrations/privilege/provision_privilege.py`, and so
is the teardown.

## Elevating with a sudo password

One deploy, no family guard, run against every loaded inventory entry once
`provision_sudo` has given the Alpine hosts a sudo to call: the run-as user and a
plain-text `sudo_password` — the login user's password, exported as
`REEMOTE_SUDO_PASSWORD` — are attached to all of them. The operations still only
*ask* to elevate with `sudo=True`; the credential comes from the inventory alone,
and the driver supplies it through a generated askpass helper (`sudo -A`, no TTY)
without ever logging it — the `NOPASSWD` rules on the demo hosts mean sudo never
has to consult that helper.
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
fleet has a password to give. The suite provisions a real target first: `main`
awaits `provision_privilege.provision_su`, which creates the unprivileged
`reemote_su_demo` account on every family and sets its password from the
operator's `REEMOTE_SU_PASSWORD` (the `TAILSCALE_AUTH_KEY` tradition — the
script exits up front, naming the variable, when it is unset). The two
operations are then exactly what that account can genuinely perform — create a
marker in its own home and remove the welcome file the provisioner seeded
there — so the demo depends on no `httpd`, no family guard and no host state,
and the `su=` success path runs on all three families. Every loaded entry gets
a `privilege`
section carrying that `su_user` and a plain-text `su_password`. The
operations only *ask* to elevate with `su=True`; reemote runs a *default*
`su <user> -c` (no login shell) and, since `su` has no askpass mechanism, pipes
the password to su's stdin through a generated helper. The credential comes
from the inventory alone and never
reaches the log, and a rejected password surfaces as a single
[`PrivilegeError`][reemote.hosts.PrivilegeError] naming the host.

::: privilege_su
    options:
      members: []

## Elevating with doas

The `doas` counterpart of the sudo-password example: the same two operations,
flagged `doas=True` instead, run against the Alpine and Ubuntu hosts whose loaded
inventory entries are given a `privilege` section carrying only a `doas_user` — no
password. The operations only *ask* to
elevate with `doas=True`; reemote always
runs `doas -n` (non-interactive), because `doas` has no askpass mechanism and
asyncssh channels offer no TTY. doas is therefore *passwordless*: the host must
grant the login user a `permit nopass` rule in `/etc/doas.conf` — which Alpine's
image already carries and `provision_doas` writes on Ubuntu — and a denied
rule surfaces as a single
[`PrivilegeError`][reemote.hosts.PrivilegeError] naming the host. `doas` is the
*outermost* escalation, so it combines with `sudo`/`su` in the fixed order
`doas` then `sudo` then `su`.

::: privilege_doas
    options:
      members: []
