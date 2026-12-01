// Independent byte encoder for the KNP 1.0 public fixture. Node built-ins only.
import assert from 'node:assert/strict';
import { createCipheriv, createHash, createPrivateKey, createPublicKey, hkdfSync, sign, verify } from 'node:crypto';
import { readFileSync } from 'node:fs';

const fixture = JSON.parse(readFileSync(new URL('./v1.json', import.meta.url)));
const bytes = (...parts) => Buffer.concat(parts);
const hex = s => Buffer.from(s, 'hex');
const hash = data => createHash('sha256').update(data).digest();
function varint(value) {
  const result = [];
  let n = BigInt(value);
  do {
    const low = Number(n & 127n);
    n >>= 7n;
    result.push(low | (n ? 128 : 0));
  } while (n);
  return Buffer.from(result);
}
const seed = Buffer.from(Array.from({length: 32}, (_, i) => i));
assert.equal(seed.toString('hex'), fixture.seed_hex);
const privateKey = createPrivateKey({
  key: bytes(hex('302e020100300506032b657004220420'), seed),
  format: 'der', type: 'pkcs8',
});
const key = createPublicKey(privateKey);
const publicBytes = Buffer.from(key.export({format: 'jwk'}).x, 'base64url');
const id = hash(bytes(Buffer.from('keystone:node-id:v1'), publicBytes));
assert.equal(publicBytes.toString('hex'), fixture.ed25519_public_key_hex);
assert.equal(id.toString('hex'), fixture.node_id_hex);
const address = Buffer.from('198.51.100.10:4433');
const caps = 1 | 2 | 32 | 64 | 512 | 1024;
const body = bytes(hex('0100'), id, publicBytes, varint(1), varint(1750000000),
  varint(1750000300), varint(caps), hex('010100'), varint(1), varint(0),
  varint(address.length), address, varint(1232), hex('0000'));
const domain = Buffer.from('keystone:announce:v1');
const domainSize = Buffer.alloc(4);
domainSize.writeUInt32BE(domain.length);
const bodySize = Buffer.alloc(8);
bodySize.writeBigUInt64BE(BigInt(body.length));
const signedDigest = hash(bytes(domainSize, domain, bodySize, body));
const signature = sign(null, signedDigest, privateKey);
assert.equal(signature.toString('hex'), fixture.announcement_signature_hex);
assert(verify(null, signedDigest, key, signature));
assert.equal(bytes(body, varint(64), signature).toString('hex'), fixture.announcement_postcard_hex);
const labels = [['k-i2r','k_i2r'], ['k-r2i','k_r2i'], ['rekey','rekey']];
for (const [label, field] of labels) {
  const info = bytes(Buffer.from('keystone:e2e-' + label + ':v1'), hex(fixture.hkdf_context_hex), Buffer.alloc(4));
  const result = Buffer.from(hkdfSync('sha256', hex(fixture.hkdf_ikm_hex), hex(fixture.hkdf_salt_hex), info, 32));
  assert.equal(result.toString('hex'), fixture['hkdf_epoch_0_' + field + '_hex']);
}
const nonce = Buffer.alloc(12);
const cipher = createCipheriv('chacha20-poly1305', hex(fixture.hkdf_epoch_0_k_i2r_hex), nonce, {authTagLength:16});
cipher.setAAD(bytes(Buffer.alloc(16, 0x33), nonce, hex('00')));
const message = bytes(varint(0), varint(7), varint(300), varint(0));
const sealed = bytes(cipher.update(message), cipher.final(), cipher.getAuthTag());
const record = bytes(varint(2), varint(0), varint(0), hex('00'), varint(sealed.length), sealed);
assert.equal(record.toString('hex'), fixture.probe_data_record_hex);
console.log('KNP 1.0 identity, signed announcement, three HKDF outputs and AEAD probe match.');
