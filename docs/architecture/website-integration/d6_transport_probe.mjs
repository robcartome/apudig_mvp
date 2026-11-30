// Read-only wire probe. Node does not enforce CORS: compare the response explicitly.
import { readFile, writeFile } from 'node:fs/promises';
const context = JSON.parse(await readFile('../.tools/b4c-http-context.json', 'utf8'));
if (context.database !== 'test_apudig_b4c_http' || context.backend !== 'http://127.0.0.1:8770/api/v1') throw new Error('Isolated context required');
const requested = ['authorization', 'content-type', 'idempotency-key'];
const origin = 'http://a.b4c.localhost:8771';
const response = await fetch(`${context.backend}/storefront/sites/${context.hostA}/account/order-requests/`, {
  method: 'OPTIONS', headers: { Origin: origin, 'Access-Control-Request-Method': 'POST', 'Access-Control-Request-Headers': requested.join(',') },
});
const allowed = (response.headers.get('access-control-allow-headers') || '').toLowerCase().split(',').map(value => value.trim());
const report = { database: context.database, method: 'OPTIONS', writes: false, status: response.status,
  requestedOrigin: origin, allowedOrigin: response.headers.get('access-control-allow-origin'), requestedHeaders: requested,
  allowedHeaders: allowed, missingHeaders: requested.filter(header => !allowed.includes(header)),
  browserExecution: false, conclusion: requested.some(header => !allowed.includes(header))
    ? 'Missing headers prevent a browser from sending the cross-origin POST, even when OPTIONS returns 200.'
    : 'The requested headers are allowed; a browser POST still needs separate verification.' };
await writeFile('../.tools/d6-cors-wire.json', JSON.stringify(report, null, 2));
console.log(JSON.stringify(report));
