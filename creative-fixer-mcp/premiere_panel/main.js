// Polls the bridge folder, runs job_*.jsx inside Premiere and writes result_*.txt
// Requires CEP with Node enabled (see manifest). Panel stays idle unless Premiere is open.
//
// Safety: a job runs ONLY if
//   * its name is exactly job_<10 hex>.jsx (what the MCP server writes),
//   * it is small (<= 200 KB) and fresh (written in the last 60 s; stale jobs are dropped),
//   * its first line is //cf-sig:<HMAC-SHA256 of the rest> made with the secret key in
//     premiere_bridge.key, which only the MCP server creates.
// Anything else is deleted without running. No key file = nothing ever runs.
var fs = require('fs');
var path = require('path');
var crypto = require('crypto');

var root = process.env.CREATIVE_MCP_DATA ||
           path.join(process.env.USERPROFILE || process.env.HOME, 'creative-mcp-data');
var dir = path.join(root, 'premiere_bridge');
var keyFile = path.join(root, 'premiere_bridge.key');
try { fs.mkdirSync(dir, { recursive: true }); } catch (e) {}

var JOB_RE = /^job_([0-9a-f]{10})\.jsx$/;
var MAX_BYTES = 200 * 1024;
var MAX_AGE_MS = 60 * 1000;

var statusEl = document.getElementById('status');
var busy = false;
var rejected = 0;

function readKey() {
  try {
    var hex = fs.readFileSync(keyFile, 'ascii').trim();
    return /^[0-9a-f]{64}$/.test(hex) ? Buffer.from(hex, 'hex') : null;
  } catch (e) { return null; }
}

// Returns the script body if the job is genuine, otherwise null.
function verify(buf, key) {
  var nl = buf.indexOf(10); // '\n'
  if (nl < 0) return null;
  var m = /^\/\/cf-sig:([0-9a-f]{64})$/.exec(buf.slice(0, nl).toString('ascii'));
  if (!m) return null;
  var body = buf.slice(nl + 1);
  var want = crypto.createHmac('sha256', key).update(body).digest();
  var got = Buffer.from(m[1], 'hex');
  if (got.length !== want.length || !crypto.timingSafeEqual(got, want)) return null;
  return body.toString('utf8');
}

function reject(full, why) {
  rejected++;
  try { fs.unlinkSync(full); } catch (e) {}
  statusEl.textContent = 'REJECTED ' + rejected + ' job(s); last: ' + why;
}

function poll() {
  if (busy) return;
  var names;
  try {
    names = fs.readdirSync(dir).filter(function (f) { return /^job_.*\.jsx$/.test(f); });
  } catch (e) { statusEl.textContent = 'cannot read ' + dir; return; }
  if (!rejected) statusEl.textContent = 'listening: ' + dir;
  if (!names.length) return;

  var name = names[0];
  var full = path.join(dir, name);
  var m = JOB_RE.exec(name);
  if (!m) { reject(full, 'bad file name ' + name); return; }
  var id = m[1];

  var key = readKey();
  if (!key) { reject(full, 'no valid key file ' + keyFile); return; }

  var buf;
  try {
    var st = fs.statSync(full);
    if (st.size > MAX_BYTES) { reject(full, 'too large'); return; }
    if (Date.now() - st.mtimeMs > MAX_AGE_MS) { reject(full, 'stale job'); return; }
    buf = fs.readFileSync(full);
    fs.unlinkSync(full);
  } catch (e) { return; }

  var code = verify(buf, key);
  if (code === null) { reject(full, 'bad signature'); return; }

  busy = true;
  window.__adobe_cep__.evalScript(code, function (result) {
    // Write to a temp name, then rename: Python only sees result_*.txt once it is complete.
    var tmp = path.join(dir, 'result_' + id + '.txt.tmp');
    try {
      fs.writeFileSync(tmp, String(result), 'utf8');
      fs.renameSync(tmp, path.join(dir, 'result_' + id + '.txt'));
    } catch (e) {}
    busy = false;
  });
}
setInterval(poll, 300);
