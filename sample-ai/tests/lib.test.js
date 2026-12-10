const test = require('node:test');
const assert = require('node:assert');
const { hashPassword, verifyPassword, isEmail, isoWeek, addDays, nextWeekday, resolveDate, startsAt } = require('../lib');

test('password hashes verify', () => {
  const hash = hashPassword('correct horse');
  assert.ok(verifyPassword('correct horse', hash));
  assert.ok(!verifyPassword('wrong', hash));
  assert.ok(!verifyPassword('anything', null));
});

test('email validation', () => {
  assert.ok(isEmail('dana@acme.test'));
  assert.ok(!isEmail('dana at acme'));
  assert.ok(!isEmail(''));
});

test('a week runs Monday to Sunday', () => {
  assert.deepStrictEqual(isoWeek('2026-03-04'), { start: '2026-03-02', end: '2026-03-08' });
});

test('adding days crosses a month end', () => {
  assert.strictEqual(addDays('2026-01-30', 3), '2026-02-02');
});

test('the next Friday after a Wednesday', () => {
  assert.strictEqual(nextWeekday('2026-03-04', 'friday'), '2026-03-06');
});

test('dates in a sentence', () => {
  assert.strictEqual(resolveDate('book me a desk tomorrow', '2026-03-04'), '2026-03-05');
  assert.strictEqual(resolveDate('book desk a-02 on 2026-03-10', '2026-03-04'), '2026-03-10');
  assert.strictEqual(resolveDate('book me a desk', '2026-03-04'), '2026-03-04');
});

test('when a booking starts', () => {
  const madeAt = new Date('2026-03-04T14:00:00').getTime();
  assert.strictEqual(startsAt('2026-03-04', madeAt), madeAt);
  assert.strictEqual(startsAt('2026-03-05', madeAt), new Date('2026-03-05T09:00:00').getTime());
});
