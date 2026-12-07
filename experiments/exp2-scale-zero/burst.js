
// A short burst on order-api, after which the pods should scale to zero.
// Set REQUESTS, VUS, TARGET and RUN_ID to override.

import http from 'k6/http';
import { check } from 'k6';
import { Counter } from 'k6/metrics';

const acceptedRequests = new Counter('accepted_requests');
const validTraceIds = new Counter('valid_trace_ids');
const missingTraceIds = new Counter('missing_trace_ids');

export const options = {
  scenarios: {
    burst: {
      executor: 'shared-iterations',
      iterations: Number(__ENV.REQUESTS || 200),
      vus: Number(__ENV.VUS || 20),
      maxDuration: '2m',
    },
  },
};

const target = __ENV.TARGET || 'http://localhost:18080/orders';

const params = {
  headers: {
    Host: 'order-api.functions.example.com',
    'Content-Type': 'application/json',
  },
};

const runId = __ENV.RUN_ID || 'manual';

export default function () {
  const orderId = `e2-${runId}-${__VU}-${__ITER}`;

  const response = http.post(
    target,
    JSON.stringify({
      order_id: orderId,
      item: 'demo',
      quantity: 1,
    }),
    params
  );

  const accepted = response.status === 202;
  let traceId = '';

  if (accepted) {
    acceptedRequests.add(1);

    try {
      traceId = response.json('trace_id') || '';
    } catch (_) {
      traceId = '';
    }
  }

  const validTraceId = /^[0-9a-f]{32}$/.test(traceId);

  if (validTraceId) {
    validTraceIds.add(1);
  } else if (accepted) {
    missingTraceIds.add(1);
  }

  check(response, {
    accepted: (r) => r.status === 202,
    'trace ID returned': () => !accepted || validTraceId,
  });

  // Structured per-request record, collected by run_e2.py.
  console.log(`E2_RESULT=${JSON.stringify({
    order_id: orderId,
    status: response.status,
    accepted,
    trace_id: validTraceId ? traceId : null,
  })}`);
}
