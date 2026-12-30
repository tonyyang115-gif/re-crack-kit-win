#!/usr/bin/env node
// Minimal CDP client for Electron renderer pages (no dependencies, Node >= 22 global WebSocket).
//
// Usage:
//   node cdp_eval.mjs targets
//   node cdp_eval.mjs eval  <url-substring> <expression>        # or @path/to/expr.js
//   node cdp_eval.mjs click <url-substring> <x> <y>
//   node cdp_eval.mjs shot  <url-substring> <out.png>
//   node cdp_eval.mjs key   <url-substring> <key> [modifiers]   # modifiers: 1=Alt 2=Ctrl 4=Meta 8=Shift
//
// The page must be started with --remote-debugging-port=9333 --remote-allow-origins=*.
// Coordinate units are CSS px (devicePixelRatio is NOT applied). Fixed port 9333; override with CDP_PORT.

import fs from "node:fs";

const PORT = process.env.CDP_PORT || 9333;
const [cmd, ...rest] = process.argv.slice(2);

async function targets() {
  const res = await fetch(`http://127.0.0.1:${PORT}/json`);
  return await res.json();
}

function findPage(list, needle) {
  const page = list.find((p) => p.type === "page" && p.url.includes(needle));
  if (!page) {
    console.error("target not found. urls:\n" + list.map((p) => p.url).join("\n"));
    process.exit(1);
  }
  return page;
}

async function connect(page) {
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  let id = 0;
  const pending = new Map();
  ws.addEventListener("message", (ev) => {
    const m = JSON.parse(ev.data);
    if (m.id && pending.has(m.id)) {
      pending.get(m.id)(m);
      pending.delete(m.id);
    }
  });
  await new Promise((res, rej) => {
    ws.addEventListener("open", res);
    ws.addEventListener("error", rej);
  });
  const send = (method, params = {}) =>
    new Promise((resolve) => {
      const mid = ++id;
      pending.set(mid, resolve);
      ws.send(JSON.stringify({ id: mid, method, params }));
    });
  return { ws, send };
}

const cmdline = {
  async targets() {
    for (const p of await targets()) console.log(`${p.type}\t${p.title}\t${p.url}`);
  },

  async eval() {
    const [needle, exprArg] = rest;
    const expr = exprArg.startsWith("@") ? fs.readFileSync(exprArg.slice(1), "utf8") : exprArg;
    const page = findPage(await targets(), needle);
    const { ws, send } = await connect(page);
    const res = await send("Runtime.evaluate", {
      expression: expr,
      awaitPromise: true,
      returnByValue: true,
      userGesture: true,
    });
    if (res.error) {
      console.error("CDP error:", JSON.stringify(res.error));
      process.exit(2);
    }
    if (res.result.exceptionDetails) {
      console.error("EXCEPTION:", res.result.exceptionDetails.exception?.description ?? JSON.stringify(res.result.exceptionDetails));
      process.exit(3);
    }
    const v = res.result.result?.value;
    console.log(typeof v === "string" ? v : JSON.stringify(v, null, 2));
    ws.close();
  },

  async click() {
    const [needle, xArg, yArg] = rest;
    const x = Number(xArg);
    const y = Number(yArg);
    const page = findPage(await targets(), needle);
    const { ws, send } = await connect(page);
    await send("Input.dispatchMouseEvent", { type: "mouseMoved", x, y, button: "none", clickCount: 0 });
    await send("Input.dispatchMouseEvent", { type: "mousePressed", x, y, button: "left", clickCount: 1 });
    await new Promise((r) => setTimeout(r, 80));
    await send("Input.dispatchMouseEvent", { type: "mouseReleased", x, y, button: "left", clickCount: 1 });
    console.log(JSON.stringify({ clicked: true, x, y, url: page.url }));
    ws.close();
  },

  async shot() {
    const [needle, out] = rest;
    const page = findPage(await targets(), needle);
    const { ws, send } = await connect(page);
    const r = await send("Page.captureScreenshot", { format: "png" });
    fs.writeFileSync(out, Buffer.from(r.result.data, "base64"));
    console.log("wrote", out);
    ws.close();
  },

  async key() {
    const [needle, key, modArg] = rest;
    const modifiers = Number(modArg || 0);
    const code = { e: "KeyE", f: "KeyF", s: "KeyS", p: "KeyP", Escape: "Escape" }[key] || key;
    const keyCode = { e: 69, f: 70, s: 83, p: 80, Escape: 27 }[key] || 0;
    const page = findPage(await targets(), needle);
    const { ws, send } = await connect(page);
    await send("Input.dispatchKeyEvent", { type: "rawKeyDown", key, code, windowsVirtualKeyCode: keyCode, modifiers });
    await send("Input.dispatchKeyEvent", { type: "keyUp", key, code, windowsVirtualKeyCode: keyCode, modifiers });
    console.log("sent", key, modifiers);
    ws.close();
  },
};

if (!cmdline[cmd]) {
  console.error("usage: node cdp_eval.mjs targets|eval|click|shot|key ...");
  process.exit(2);
}
await cmdline[cmd]();
