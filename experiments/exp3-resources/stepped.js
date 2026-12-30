// Experiment 3 (plan E3): stepped open arrival-rate load on order-api.
// Open model, so slower requests raise concurrency instead of lowering the request rate (risk R6).
// Each rate is ramped up briefly and then held constant. Set RATES, STEP_DURATION, RAMP_DURATION,
// PREALLOCATED_VUS, MAX_VUS, TARGET, HOST and TAG to override.
import http from 'k6/http';
import { check } from 'k6';
import { Counter } from 'k6/metrics';

const acceptedRequests = new Counter('accepted_requests');

const rates = (__ENV.RATES || '10,25,50,75,100,150').split(',').map(Number);
const stepDuration = __ENV.STEP_DURATION || '2m';
const rampDuration = __ENV.RAMP_DURATION || '10s';

export const options = {
  scenarios: {
    stepped: {
      executor: 'ramping-arrival-rate',
      startRate: rates[0],
      timeUnit: '1s',
      preAllocatedVUs: Number(__ENV.PREALLOCATED_VUS || 100),
      maxVUs: Number(__ENV.MAX_VUS || 500),
      stages: rates.flatMap((rate) => [
        { duration: rampDuration, target: rate },
        { duration: stepDuration, target: rate },
      ]),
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
// run_e3.py finds a run's orders in PostgreSQL by this item.
const body = JSON.stringify({ item: __ENV.TAG || 'demo', quantity: 1 });

export default function () {
  const response = http.post(target, body, params);
  if (check(response, { accepted: (r) => r.status === 202 })) {
    acceptedRequests.add(1);
  }
}
