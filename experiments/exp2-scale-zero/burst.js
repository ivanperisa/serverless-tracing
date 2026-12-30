// Experiment 2 (plan E2): a short burst on order-api, after which the pods stop.
// Set REQUESTS, VUS, TARGET, HOST and TAG to override.
import http from 'k6/http';
import { check } from 'k6';

export const options = {
  scenarios: {
    burst: {
      executor: 'shared-iterations',
      iterations: Number(__ENV.REQUESTS || 200),
      vus: Number(__ENV.VUS || 20),
      maxDuration: '5m',
    },
  },
};

const target = __ENV.TARGET || 'http://localhost:8080/orders';
const params = {
  headers: {
    Host: __ENV.HOST || 'order-api.functions.knative.test',
    'Content-Type': 'application/json',
  },
};
// run_e2.py finds a run's orders in PostgreSQL by this item.
const body = JSON.stringify({ item: __ENV.TAG || 'demo', quantity: 1 });

export default function () {
  const sentAt = new Date().toISOString();
  const response = http.post(target, body, params);
  const accepted = check(response, { accepted: (r) => r.status === 202 });
  const order = accepted ? response.json() : {};

  // One line per request, read by run_e2.py. These lines go to a file, not to the terminal.
  console.log(
    JSON.stringify({
      sent_at: sentAt,
      status: response.status,
      accepted,
      order_id: order.order_id || null,
      trace_id: order.trace_id || null,
    })
  );
}
