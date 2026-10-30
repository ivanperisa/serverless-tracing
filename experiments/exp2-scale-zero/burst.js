// A short burst on order-api, after which the pods should scale to zero.
// Set REQUESTS, VUS and TARGET to override.
import http from 'k6/http';
import { check } from 'k6';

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

const target = __ENV.TARGET || 'http://localhost:8080/orders';
const params = {
  headers: { Host: 'order-api.functions.knative.test', 'Content-Type': 'application/json' },
};

export default function () {
  const response = http.post(target, JSON.stringify({ item: 'demo', quantity: 1 }), params);
  check(response, { accepted: (r) => r.status === 202 });
}
