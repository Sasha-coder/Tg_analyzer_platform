// The laptop and phone derive the lookup ID and encryption key separately.
// Only a public VAPID key, a poll verifier and an opaque envelope reach D1.
const lifetime = 300_000;
const maxPending = 256;
const maxBytes = 6656;
const hex = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);
const json = (body, status = 200) => Response.json(body, {status, headers: {
  'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'
}});
const fail = (error, status = 400) => json({error}, status);

function decode(value) {
  if (typeof value !== 'string' || !/^[A-Za-z0-9_-]+$/.test(value)) return null;
  const base64 = value.replaceAll('-', '+').replaceAll('_', '/');
  try {
    const binary = atob(base64);
    if (btoa(binary).replace(/=+$/, '') !== base64) return null;
    return Uint8Array.from(binary, c => c.charCodeAt(0));
  } catch { return null; }
}

async function validKey(value) {
  const raw = decode(value);
  if (raw?.length !== 65 || raw[0] !== 4) return false;
  try {
    await crypto.subtle.importKey('raw', raw, {name: 'ECDSA', namedCurve: 'P-256'}, false, ['verify']);
    return true;
  } catch { return false; }
}

async function digest(secret) {
  const hash = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(secret));
  return Array.from(new Uint8Array(hash), b => b.toString(16).padStart(2, '0')).join('');
}

async function readBody(request) {
  // Bound chunked requests as well as requests with Content-Length.
  const reader = request.body?.getReader();
  if (!reader) return fail('json');
  const bytes = new Uint8Array(maxBytes);
  let length = 0;
  while (true) {
    const {value, done} = await reader.read();
    if (done) break;
    if (length + value.byteLength > maxBytes) {
      await reader.cancel();
      return fail('large', 413);
    }
    bytes.set(value, length);
    length += value.byteLength;
  }
  try {
    const input = JSON.parse(new TextDecoder().decode(bytes.subarray(0, length)));
    return hex(input?.id) ? input : fail('id');
  } catch { return fail('json'); }
}

async function start(db, name, {publicKey, secretHash}, now) {
  if (!hex(secretHash) || !await validKey(publicKey)) return fail('key');
  const value = JSON.stringify({publicKey, secretHash, expires: now + lifetime});
  // A D1 batch is transactional. Never replace a live slot, even under contention.
  const [, insert] = await db.batch([
    db.prepare(`DELETE FROM settings WHERE name GLOB 'pair:*'
                AND json_extract(value, '$.expires') <= ?`).bind(now),
    db.prepare(`INSERT OR IGNORE INTO settings(name, value)
                SELECT ?, ? WHERE (SELECT COUNT(*) FROM settings WHERE name GLOB 'pair:*') < ?`)
      .bind(name, value, maxPending)
  ]);
  if (insert.meta.changes) return json({ok: true});
  const exists = await db.prepare('SELECT 1 FROM settings WHERE name = ?').bind(name).first();
  return exists ? fail('used', 409) : fail('busy', 429);
}

async function poll(db, name, secret, now) {
  if (!hex(secret)) return fail('secret');
  const verifier = await digest(secret);
  const own = `name = ? AND json_extract(value, '$.secretHash') = ?`;
  // The verifier and the read/delete transaction make delivery single-use.
  const [read] = await db.batch([
    db.prepare(`SELECT json_extract(value, '$.box') AS box FROM settings
                WHERE ${own} AND json_extract(value, '$.expires') > ?`).bind(name, verifier, now),
    db.prepare(`DELETE FROM settings WHERE ${own} AND
                (json_extract(value, '$.box') IS NOT NULL OR json_extract(value, '$.expires') <= ?)`)
      .bind(name, verifier, now)
  ]);
  return read.results[0] ? json(read.results[0]) : fail('missing', 404);
}

async function handle(request, db) {
  const url = new URL(request.url);
  const op = url.pathname.slice('/api/pair/'.length);
  if (!['start', 'lookup', 'finish', 'poll'].includes(op)) return fail('missing', 404);
  if (request.method !== 'POST') return fail('method', 405);
  const origin = request.headers.get('Origin');
  const mobile = op === 'lookup' || op === 'finish';
  if ((mobile || origin !== null) && origin !== url.origin) return fail('denied', 403);
  if (request.headers.get('Content-Type')?.split(';')[0].trim() !== 'application/json') {
    return fail('type', 415);
  }
  if (Number(request.headers.get('Content-Length')) > maxBytes) return fail('large', 413);
  const body = await readBody(request);
  if (body instanceof Response) return body;
  const name = 'pair:' + body.id;
  const now = Date.now();
  if (op === 'start') return start(db, name, body, now);
  if (op === 'poll') return poll(db, name, body.secret, now);

  if (op === 'finish') {
    // At least a 12-byte nonce, one byte of ciphertext and a 16-byte auth tag.
    const box = decode(body.box);
    if (!box || box.byteLength < 29 || body.box.length > 6000) return fail('box');
    const write = await db.prepare(`UPDATE settings SET value = json_set(value, '$.box', ?)
        WHERE name = ? AND json_extract(value, '$.expires') > ?
        AND json_extract(value, '$.box') IS NULL`).bind(body.box, name, now).run();
    if (write.meta.changes) return json({ok: true});
  }
  const row = await db.prepare(`SELECT json_extract(value, '$.publicKey') AS publicKey,
        json_extract(value, '$.box') IS NOT NULL AS used
        FROM settings WHERE name = ? AND json_extract(value, '$.expires') > ?`).bind(name, now).first();
  if (!row) return fail('missing', 404);
  if (op === 'finish' || row.used) return fail('used', 409);
  return json({publicKey: row.publicKey});
}

export async function pair(request, db) {
  try { return await handle(request, db); }
  catch { return fail('unavailable', 503); }
}
