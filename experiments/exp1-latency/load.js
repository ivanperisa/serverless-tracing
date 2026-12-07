// Constant-rate load on order-api. Set RATE, DURATION and TARGET to override.
import http from 'k6/http';
import { check } from 'k6';

export const options = {
  scenarios: {
    constant: {
      executor: 'constant-arrival-rate',
      rate: Number(__ENV.RATE || 10),
      timeUnit: '1s',
      duration: __ENV.DURATION || '5m',
      preAllocatedVUs: 50,
    },
  },
  summaryTrendStats: ['avg', 'min', 'med', 'max', 'p(90)', 'p(95)', 'p(99)'],
};

const target = __ENV.TARGET || 'http://localhost:18080/orders';
const params = {
  headers: {
    Host: 'order-api.functions.example.com',
    'Content-Type': 'application/json',
  },
};

export default function () {
  const response = http.post(target, JSON.stringify({ order_id: `k6-${__VU}-${__ITER}`, item: 'demo', quantity: 1 }), params);
  check(response, { accepted: (r) => r.status === 202 });
}
