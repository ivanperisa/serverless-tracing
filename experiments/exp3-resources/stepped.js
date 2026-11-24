// Experiment 3 (plan E3): stepped open arrival rate on order-api.
// Open model, so slower requests raise concurrency instead of lowering the
// request rate (risk R6). Set RATES, STEP_DURATION, MAX_VUS and TARGET to override.
import http from 'k6/http';
import { check } from 'k6';

const rates = (__ENV.RATES || '10,25,50,75,100').split(',').map(Number);
const step = __ENV.STEP_DURATION || '2m';

export const options = {
  scenarios: {
    stepped: {
      executor: 'ramping-arrival-rate',
      startRate: rates[0],
      timeUnit: '1s',
      preAllocatedVUs: 50,
      maxVUs: Number(__ENV.MAX_VUS || 500),
      // A short ramp to each rate, then hold it, so that every step is level.
      stages: rates.flatMap((rate) => [
        { duration: '10s', target: rate },
        { duration: step, target: rate },
      ]),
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
