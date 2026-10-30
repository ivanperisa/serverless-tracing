// Stepped concurrency on order-api, from 10 to 100 virtual users.
// Set STEP_DURATION and TARGET to override.
import http from 'k6/http';
import { check } from 'k6';

const step = __ENV.STEP_DURATION || '2m';

export const options = {
  scenarios: {
    stepped: {
      executor: 'ramping-vus',
      startVUs: 10,
      stages: [10, 25, 50, 75, 100].map((target) => ({ duration: step, target })),
      gracefulRampDown: '10s',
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
