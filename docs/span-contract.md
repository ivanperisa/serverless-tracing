# Span contract

This is the interface between the Python client and the Go sidecar. Both test against the same files in `contract/examples/`, so a change here must update those files and both implementations.

## Transport

- Unix domain socket of type `SOCK_DGRAM`, at `/var/run/sltrace/spans.sock` by default. Set `SLTRACE_SOCKET_PATH` on both containers to change it.
- The directory is an `emptyDir` volume shared by the function and the sidecar.
- The sidecar creates the socket and makes it writable by all users.
- One datagram holds exactly one span.
- The client must send without blocking the request. If the socket is full, it may send the span later from a background thread. It counts every span it can't send as dropped.

## Payload

A UTF-8 JSON object:

| Field | Type | Required | Notes |
|---|---|---|---|
| `v` | integer | yes | Contract version, currently `1` |
| `trace_id` | string | yes | 32 lowercase hex characters, not all zeros |
| `span_id` | string | yes | 16 lowercase hex characters, not all zeros |
| `parent_span_id` | string | no | Same format as `span_id`. Omit it for a root span |
| `name` | string | yes | For example `order-api.create_order` |
| `service` | string | yes | For example `order-api` |
| `start_unix_nano` | integer | yes | Nanoseconds since the Unix epoch |
| `end_unix_nano` | integer | yes | Not before `start_unix_nano` |
| `status` | string | no | `ok` or `error` |
| `attributes` | object | no | Values are strings, numbers or booleans |

The maximum size is 64 KiB. Keep spans small, because the default socket limits may be lower on some systems.

The sidecar ignores fields it doesn't know, and rejects a span whose required fields are invalid or whose `v` it doesn't support.

## Why this design

See [decision 0001](decisions/0001-datagram-socket-json.md).
