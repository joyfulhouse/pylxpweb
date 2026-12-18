# Modbus connection ownership and scheduling

`ModbusTransport` and `ModbusSerialTransport` accept a host-provided `unit=`
from `modbus-connection`. The host owns that connection's lifetime and the
policy for sharing its physical gateway or bus. pylxpweb borrows the unit;
disconnecting a pylxpweb transport does not close the host's connection.
Error recovery may call the unit's `disconnect()` to recycle the link, so
other consumers of that link must tolerate reconnection.

## Request serialization is per connection

In `modbus-connection` 4.12.3 and later (the supported floor is 4.12.7), unit
requests run inside the connection's `Pacer.paced()` context. Its lock
serializes requests even when `message_spacing` is zero. Two unit handles from
the same connection, including handles for different unit IDs, therefore do not
pipeline their requests. tmodbus's ability to match TCP transaction IDs does not
change that guarantee at the shared-unit API. The scheduling regression
exercises the real lock layers and stubs only the underlying wire. This
guarantee does not describe an application using tmodbus's bare TCP transport
directly.

| Scope | Guarantee |
| --- | --- |
| One pylxpweb transport | Its operation lock protects that transport's multi-step operations. |
| Multiple units from one `ModbusConnection` | The connection serializes individual requests and applies its configured pacing. |
| Separate `ModbusConnection` instances at the same endpoint | Their locks and pacing are independent; requests can overlap. |
| Different applications or processes | An asyncio lock in one host cannot coordinate the other application. |

Serialization and spacing are distinct. Zero spacing still prevents concurrent
requests on one connection, but does not impose a quiet interval after a
response. The host can configure `ModbusConnection(message_spacing=...)` or a
unit's `set_message_spacing(...)` using a requirement established for its
gateway. pylxpweb's `inter_register_delay` is local to a transport and is not
an endpoint-wide pacing setting. No universal gateway delay is assumed.

## Host contract for gateways that cannot pipeline

1. Prefer one host-owned connection and inject its unit handles into every
   cooperating consumer. In Home Assistant, use its `async_get_unit()`
   ownership mechanism and release the host's holds on unload.
2. Identify the physical resource shared by all requests. Different unit IDs
   behind one gateway share the same bus. Hostname aliases or separate network
   ports can also reach the same physical resource; an exact host/port key
   alone does not establish that they are independent.
3. If separate connections are unavoidable, the host must schedule all of
   them through one endpoint policy, including retries and other integrations'
   requests. A lock attached only to one pylxpweb transport cannot provide
   this guarantee. Do not silently open an independent connection after a
   shared-connection configuration conflict on an exclusive gateway.
4. If an entire read/modify/write sequence must be atomic across consumers,
   coordinate that complete operation at the host. A connection's request
   lock is released between separate requests and cannot make a multi-step
   operation atomic across two pylxpweb transports.
5. Define cancellation, timeout, reconnect, and unload behavior in the host
   scheduler. Cancelling a queued caller must not close another consumer's
   borrowed connection or leave endpoint ownership held indefinitely.

Tests for a host scheduler should demonstrate one in-flight request across
distinct connections, shared scheduling across unit IDs, configured quiet
intervals, and recovery after cancellation/reconnect/unload. Use events or a
fake clock to verify ordering; gateway-specific timing still requires evidence
from the target device.

## Measuring where a slow operation waits

`ModbusTransport` and `ModbusSerialTransport` keep read-only timing counters.
`transport.timing_snapshot()` returns a `TransportTiming`, and
`transport.reset_timing()` zeroes it. Each field is a `DurationStats` with
`count`, `total_seconds`, `max_seconds`, `last_seconds` and `mean_seconds`:

| Field | Measures |
| --- | --- |
| `operation_wait` | Time a public operation waited for this transport's operation lock, i.e. queueing behind another operation on the same transport. |
| `operation_hold` | Time each operation then held that lock, across all its frames, retries and backoff. |
| `frame_round_trip` | Each register request, from send to response or error. On a shared host connection this also includes waiting in that connection's request lock behind other consumers. |
| `frame_failure` | The subset of frames that ended in an error or timeout. |

A host scheduler can compare these with its own admission wait. Suppose its gate wait
is long while `operation_wait` stays small. The queueing is then in the host. A
large `operation_wait` points to another operation on the same transport, for
example a background parameter fetch. A large `frame_round_trip` compared with
the bytes moved points to gateway or device turnaround. Nested operations, such
as a read inside a read-modify-write, count once.

Three gaps are known. `connect()`, and on TCP `disconnect()`, hold the
operation lock but are not counted, so a reconnect shows up only as other
operations' `operation_wait`. A frame whose caller is cancelled, for example by a host's
`wait_for`, is not recorded in either frame counter. On an owned connection,
`frame_round_trip` also includes any wait for an abandoned request to settle
(see "Close completion" below) and the lazy re-dial of a dropped link, so one
slow frame after a drop is not by itself turnaround evidence. The counters never influence
scheduling, retries or reconnects, and they are not gateway latency evidence
until a host records them on the target device.

[Issue #350](https://github.com/joyfulhouse/pylxpweb/issues/350) tracks the host
dependency. pylxpweb does not supply a global endpoint scheduler, and this
document does not establish that a particular host implements one.

## Close completion and owned-link release

The `modbus-connection` extra requires tmodbus 1.1.0, modbus-connection 4.12.7
and serialx 1.8.2 or later. tmodbus 1.1.0's async RTU and TCP `close()` wait
for the transport's connection-lost event, including when the link is already
closing. serialx (checked in 1.8.2, 1.11.0, 1.12.0 and 1.15.1) fires
`connection_lost` only after the descriptor is closed or the ESPHome API has
disconnected, and drains a failed or cancelled open before raising. Every
teardown modbus-connection performs — `close()`, `disconnect()` and its own
drop after a desynchronised response — awaits that close. A link the peer
drops is already released when the connection hears of it.

One window remains. modbus-connection drops a desynchronised link inside the
failing request: `disconnect()` clears its client, then awaits the close. If
that request's caller is cancelled during the close, the close keeps running
in the background, and the cleared client would let the next request dial a
replacement while a serial or ESPHome link is still held. A `wait_for` around
the request, such as `check_link()`'s probe timeout or a host's coordinator
timeout, is enough to trigger this. pylxpweb therefore runs every request on an
owned connection as a shielded task (`RequestSettler`, shared by all unit
adapters on that connection). A cancelled caller returns at once, but its
request, and any drop it triggers, keeps running until the backend finishes it.
The next request, a recycle and the owned close wait for it first. That wait is
bounded, from the first wait, by the longest the abandoned request can take: one
dial and one response, each capped by the transport's `timeout`
(modbus-connection does not retry), plus `LINK_RELEASE_TIMEOUT_SECONDS` for any
drop it triggers. An ordinary request abandoned on a slow peer therefore never
fails the next one. Past the bound, a request raises `RegisterLinkError`
without dialing, and later requests fail at once until the abandoned request
finishes, so a release that never completes cannot hang reads. As a result a
cancelled write that was already queued may still be sent; for an owned
single-transport link it is normally already on the wire when cancellation
lands.

pylxpweb therefore no longer wraps owned connections in a release gate or
reads private tmodbus/serialx layout; the request settler uses only public API. An owned transport still bounds its
close wait (`LINK_RELEASE_TIMEOUT_SECONDS`): if the close has not finished at
that bound, `disconnect()` returns with a warning and the transport refuses to
dial a replacement until the close completes. A borrowed host connection is
closed and recycled by its host, which must manage that lifecycle.

Hardware-free regressions in `tests/unit/transports/test_modbus_link_release.py`
run the real transports, `ModbusConnection` and tmodbus over a fake OS
resource whose release can be held. They cover close then redial, cancelled
close, a close outliving the bound, failed open, and redial after a desync
drop or a connection loss. Twelve of the original seventeen fail on tmodbus
0.6.2 without the old gate. Further cases cover a caller cancelled during a
desync drop, including `check_link()`'s timeout, an owned close after one, and
battery units sharing one link; all of them fail without the request settler. They are software regressions, not hardware validation.
[Issue #345](https://github.com/joyfulhouse/pylxpweb/issues/345) tracked the
upstream fix ([tmodbus #153](https://github.com/wlcrs/tmodbus/issues/153)).
