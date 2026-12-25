// Experiment 1 (plan E1): constant-rate load on order-api.
// Set RATE, DURATION, TARGET, HOST, TAG and MAX_VUS to override.
import http from 'k6/http';
import { check } from 'k6';
import { Counter } from 'k6/metrics';

const acceptedRequests = new Counter('accepted_requests');

export const options = {
  scenarios: {
    constant: {
      executor: 'constant-arrival-rate',
      rate: Number(__ENV.RATE || 10),
      timeUnit: '1s',
      duration: __ENV.DURATION || '5m',
      preAllocatedVUs: 50,
      maxVUs: Number(__ENV.MAX_VUS || 500),
    },
  },
  summaryTrendStats: ['avg', 'min', 'med', 'max', 'p(90)', 'p(95)', 'p(99)'],
};

const target = __ENV.TARGET || 'http://localhost:8080/orders';
const params = {
  headers: {
    Host: __ENV.HOST || 'order-api.functions.knative.test',
    'Content-Type': 'application/json',
  },
};
// run_e1.py finds a run's orders in PostgreSQL by this item.
const body = JSON.stringify({ item: __ENV.TAG || 'demo', quantity: 1 });

export default function () {
  const response = http.post(target, body, params);
  if (check(response, { accepted: (r) => r.status === 202 })) {
    acceptedRequests.add(1);
  }
}
