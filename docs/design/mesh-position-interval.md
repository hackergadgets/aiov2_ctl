# Periodic mesh position sharing

This is the design for [#209](https://github.com/AceMedia/aiov2_ctl/issues/209).
It covers sharing the uConsole's own GPS fix over the selected mesh channel.
The separate [manual check-in](https://github.com/AceMedia/aiov2_ctl/issues/208)
continues to require an individual preview and confirmation.

## Controls

- Add **Share position at intervals** under the LoRa sending controls. The
  switch starts off on every app launch. Remember the preferred interval and
  precision separately so restoring preferences never resumes sending.
- Before enabling it, preview a sample of the actual message, the channel,
  coordinate precision and interval. Default to the coarse precision. The
  proposed choices are 0.01°, 0.001° and 0.00001° per coordinate. Show the
  grid spacing in degrees and explain that longitude spacing varies by
  latitude. Never include the original coordinates, altitude or an address.
- Display **Sharing position** beside **Allow sending**, with the channel and
  time until the next attempt. Show **Paused** and the reason when a temporary
  condition prevents a send. Keep Stop available while the LoRa panel is hidden
  through the main status area.
- Share on the first full interval after approval. Proposed intervals are 5,
  15 and 30 minutes. Turn sharing off and require a new preview after a channel
  change, mesh receiver replacement, app restart or **Allow sending** off.

## Scheduling and transmission

The dispatcher should use the same fresh-fix check, connection token, channel
confirmation and send worker as manual check-in. Use monotonic deadlines and
check the current permission, channel, fix expiry and battery state again in
the worker immediately before handing a packet to the transport. Keep a
revocable session token so switching **Allow sending** off cancels any
scheduled or queued send. A packet already handed to the radio cannot be
recalled.

Skip a send when GPS has no valid fresh fix, mesh is not ready, another send
is in progress, or board power data is stale or unavailable. Reuse the app's
existing low-battery protection state. Sharing must never turn a rail on,
start a service, renew a stale fix, accumulate missed sends or retry a failed
send automatically. After a temporary pause, wait a full interval before the
next attempt.

Show only the state, time and reason in routine diagnostics. Follow the
existing check-in retention rules for messages the operator actually sends.

## Acceptance

- Default-off and restart tests cover both the sharing switch and permission.
- A fake clock covers the first send, interval changes and no backfill after
  suspension. A fake mesh transport confirms precisely one call per eligible
  interval and zero calls for stale GPS, low or unknown battery, channel
  changes, disconnects and revoked permission, including while a send is queued.
- Check encoding at all precisions, including negative coordinates and range
  limits. The displayed preview must match the transmitted representation.
- On two test mesh nodes, verify delivery and the indicator on the selected
  channel, then turn **Allow sending** off before the next interval and verify
  that the receiving node sees no further packets.
