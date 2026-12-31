const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const source = fs.readFileSync(require.resolve("../../backend/static/widget/widget.js"), "utf8");
const readSse = vm.runInNewContext(
  source.slice(source.indexOf("function readSseStream"), source.indexOf("// Strict postMessage")) + "\nreadSseStream",
  { TextDecoder, setTimeout, clearTimeout, messagesEl: null }
);

function stream(text) {
  const bytes = Buffer.from(text);
  let i = 0;
  return { read: async () => i < bytes.length ? {value: bytes.subarray(i, ++i)} : {done: true} };
}

test("multiline CRLF events, split UTF-8 and final metadata", async () => {
  const msg = {content: ""};
  await readSse(stream('event: token\r\ndata: {"text":\r\ndata: "caf\\u00e9"}\r\n\r\nevent: done\ndata: {"id":"ok"}\n\n'.replace("\\u00e9", "\u00e9")), msg);
  assert.equal(msg.content, "caf\u00e9");
  assert.equal(msg.id, "ok");
});

test("incomplete streams fail, explicit errors clear partial output", async () => {
  await assert.rejects(readSse(stream(""), {}), /interrupted/);
  const msg = {content: "partial"};
  await readSse(stream('event: error\ndata: {"detail":"failed"}\n\n'), msg);
  assert.equal(msg.content, "");
  assert.equal(msg.error, "failed");
});

const pickOnColor = vm.runInNewContext(
  'var HEX_RE = /^#[0-9a-fA-F]{6}$/;\n' +
  'function safeHex(val, fallback) { return typeof val === "string" && HEX_RE.test(val.trim()) ? val.trim() : fallback; }\n' +
  source.slice(source.indexOf("function linearChannel"), source.indexOf("function createTurnLoader")) +
  "\npickOnColor",
  {}
);

function wcagContrast(hexA, hexB) {
  function lum(hex) {
    const ch = [1, 3, 5].map((i) => {
      const s = parseInt(hex.slice(i, i + 2), 16) / 255;
      return s <= 0.04045 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2];
  }
  const a = lum(hexA);
  const b = lum(hexB);
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}

test("pickOnColor selects highest WCAG contrast between Midnight Forest and white", () => {
  for (const bg of ["#b8f2c2", "#243e36", "#f97316", "#0ea5e9", "#529780", "#f4f3e8", "#162921"]) {
    const fg = pickOnColor(bg);
    const chosen = wcagContrast(bg, fg);
    const other = wcagContrast(bg, fg === "#162921" ? "#ffffff" : "#162921");
    assert.ok(chosen >= other, `${bg} picked ${fg} (${chosen.toFixed(2)}) < other (${other.toFixed(2)})`);
    if (bg !== "#529780") {
      assert.ok(chosen >= 4.5, `${bg} with ${fg} has contrast ${chosen.toFixed(2)} < 4.5`);
    }
  }
  assert.equal(pickOnColor("#529780"), "#162921");
});
