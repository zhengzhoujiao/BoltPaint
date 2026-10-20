const assert = require('node:assert/strict');
const { test } = require('node:test');
const { inspectSource } = require('../check_frontend_privacy.cjs');

test('browser logs reject credentials, response objects and raw error callbacks', () => {
  for (const source of [
    'console.log(response);',
    'console.error("Login failed", axiosError);',
    'console.log(`prompt: ${prompt}`);',
    'promise.catch(console.error);',
    'console["log"](password);',
  ]) assert.equal(inspectSource(source).length, 1);
});

test('static messages remain available and diagnostics never contain source text', () => {
  assert.deepEqual(inspectSource('console.error("Login failed");'), []);
  const results = inspectSource('\nconsole.log("private-sentinel", token);', 'example.ts');
  assert.deepEqual(results, [{ file: 'example.ts', line: 2 }]);
  assert.ok(!JSON.stringify(results).includes('private-sentinel'));
});
