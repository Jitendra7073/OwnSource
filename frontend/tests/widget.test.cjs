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
