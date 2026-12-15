import test from 'node:test';
import assert from 'node:assert/strict';
import {createECDH, createHash, randomBytes} from 'node:crypto';
import {database} from './mock.mjs';
import {pair} from './pair.mjs';

const schema = 'CREATE TABLE settings(name TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL)';
const site = 'https://radar.example';
const hex = () => randomBytes(32).toString('hex');
const envelope = () => randomBytes(400).toString('base64url');

function fixture(t) {
  const db = database(schema);
  t.after(() => db.close());
  const id = hex();
  const publicKey = createECDH('prime256v1').generateKeys().toString('base64url');
  const secret = hex();
  const secretHash = createHash('sha256').update(secret).digest('hex');
  const send = async (op, body, origin = ['lookup', 'finish'].includes(op) ? site : '') => {
    const headers = {'Content-Type': 'application/json'};
    if (origin) headers.Origin = origin;
    const r = await pair(new Request(site + '/api/pair/' + op, {
      method: 'POST', headers, body: JSON.stringify(body)
    }), db);
    assert.equal(r.headers.has('Access-Control-Allow-Origin'), false);
    assert.match(r.headers.get('Cache-Control'), /no-store/);
    return {status: r.status, data: await r.json()};
  };
  return {db, send, id, secret, start: {id, secretHash, publicKey}};
}

test('slot hides the verifier, delivers once, and cannot be overwritten', async t => {
  const {db, send, id, secret, start} = fixture(t);
  const a = envelope(), b = envelope();
  assert.deepEqual(await send('start', start), {status: 200, data: {ok: true}});
  assert.equal((await send('start', {...start, secretHash: hex()})).status, 409);
  assert.deepEqual((await send('poll', {id, secret})).data, {box: null});
  assert.deepEqual((await send('lookup', {id})).data, {publicKey: start.publicKey});
  const writes = await Promise.all([a, b].map(box => send('finish', {id, box})));
  assert.deepEqual(writes.map(r => r.status).sort(), [200, 409]);
  assert.equal((await send('lookup', {id})).status, 409);
  assert.equal((await send('poll', {id, secret: hex()})).status, 404);
  const stored = await db.prepare('SELECT value FROM settings').first('value');
  assert.equal(stored.includes(secret), false);
  const reads = await Promise.all([1, 2].map(() => send('poll', {id, secret})));
  assert.deepEqual(reads.map(r => r.status).sort(), [200, 404]);
  const winner = writes[0].status === 200 ? a : b;
  assert.deepEqual(reads.find(r => r.status === 200).data, {box: winner});
  assert.equal(await db.prepare('SELECT 1 FROM settings').first(), null);
});

test('five-minute expiry applies to all operations and cleanup leaves other settings intact', async t => {
  const {db, send, id, secret, start} = fixture(t);
  const time = Date.now();
  const clock = t.mock.method(Date, 'now', () => time);
  await db.prepare("INSERT INTO settings(name, value) VALUES ('outside', 'non-json')").run();
  const other = hex();
  await send('start', start);
  await send('start', {...start, id: other});
  clock.mock.mockImplementation(() => time + 299999);
  assert.equal((await send('lookup', {id})).status, 200);
  assert.equal((await send('finish', {id, box: envelope()})).status, 200);
  clock.mock.mockImplementation(() => time + 300000);
  assert.equal((await send('lookup', {id: other})).status, 404);
  assert.equal((await send('finish', {id: other, box: envelope()})).status, 404);
  assert.equal((await send('poll', {id, secret})).status, 404);
  assert.equal((await send('start', start)).status, 200);
  assert.equal(await db.prepare("SELECT COUNT(*) AS n FROM settings WHERE name GLOB 'pair:*'").first('n'), 1);
  assert.equal(await db.prepare("SELECT value FROM settings WHERE name='outside'").first('value'), 'non-json');
});

test('rejects malformed, oversized and cross-origin requests before writing', async t => {
  const {db, send, id, secret, start} = fixture(t);
  for (const op of ['start', 'lookup', 'finish', 'poll']) {
    assert.equal((await send(op, start, 'https://elsewhere.example')).status, 403);
  }
  for (const op of ['lookup', 'finish']) assert.equal((await send(op, {id}, '')).status, 403);
  for (const bad of [null, {}, {...start, id: 'key'}, {...start, secretHash: '*'},
    {...start, publicKey: Buffer.alloc(65, 4).toString('base64url')}]) {
    assert.equal((await send('start', bad)).status, 400);
  }
  assert.equal((await send('poll', {id, secret: secret + 'a'})).status, 400);
  for (const box of ['x', envelope() + '=', {}, 'A'.repeat(6004)]) {
    assert.equal((await send('finish', {id, box})).status, 400);
  }
  assert.equal((await send('finish', {id, box: 'A'.repeat(9000)})).status, 413);
  assert.equal((await pair(new Request(site + '/api/pair/lookup'), db)).status, 405);
  assert.equal(await db.prepare('SELECT 1 FROM settings').first(), null);
});

test('bounded slots reject overload and free space after consumption', async t => {
  const {send, start, id, secret} = fixture(t);
  await send('start', start);
  for (let i = 1; i < 256; i++) {
    assert.equal((await send('start', {...start, id: hex()})).status, 200);
  }
  const next = {...start, id: hex()};
  assert.equal((await send('start', next)).status, 429);
  await send('finish', {id, box: envelope()});
  await send('poll', {id, secret});
  assert.equal((await send('start', next)).status, 200);
});
