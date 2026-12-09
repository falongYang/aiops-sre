/* 视觉验收 harness（第二轮 Q1）
 * 能力：以已登录态(headless Chrome)截图指定视口，并做尺寸/非空/主题断言。
 * 依赖：本机 Chrome（/Applications/Google Chrome.app）+ 本地服务（默认 8080）。
 * 用法：
 *   node visual-harness.cjs --out /tmp/x.png --w 1600 --h 1000 [--path /] [--dark] [--no-auth]
 * 输出：PNG + JSON 断言结果到 stdout。
 */
"use strict";
const http = require("http");
const fs = require("fs");
const { spawn } = require("child_process");

const CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const argv = (function () {
  const a = {}; const p = process.argv.slice(2);
  for (let i = 0; i < p.length; i++) {
    if (p[i] === "--dark") a.dark = true;
    else if (p[i] === "--no-auth") a.noauth = true;
    else if (p[i].startsWith("--")) a[p[i].slice(2)] = p[i + 1] && !p[i + 1].startsWith("--") ? p[++i] : true;
  }
  return a;
})();
const W = Number(argv.w || 1600), H = Number(argv.h || 1000);
const OUT = argv.out || "/tmp/ui-shots/harness.png";
const PATH = argv.path || "/";

function post(pathname, body) {
  return new Promise((resolve, reject) => {
    const r = http.request({ hostname: "127.0.0.1", port: 8080, path: pathname, method: "POST", headers: { "Content-Type": "application/json" } }, res => {
      let d = ""; res.on("data", c => d += c); res.on("end", () => resolve({ status: res.statusCode, body: d, raw: res.headers }));
    });
    r.on("error", reject); r.end(body);
  });
}

(async function main() {
  fs.mkdirSync(require("path").dirname(OUT), { recursive: true });
  let sid = "";
  if (!argv.noauth) {
    const login = await post("/api/login", JSON.stringify({ username: "admin", password: "Admin@123" }));
    if (login.status !== 200) throw new Error("login failed: " + login.status);
    const sc = String(login.raw["set-cookie"] || "");
    sid = (sc.match(/sid=([^;]+)/) || [])[1] || "";
    if (!sid) throw new Error("no sid cookie");
  }
  // 本地代理：注入 sid cookie（Chrome 的 --cookie 在 headless 下不生效）
  const proxy = http.createServer((req, res) => {
    const headers = Object.assign({}, req.headers, { host: "127.0.0.1:8080" });
    if (sid) headers.cookie = "sid=" + sid;
    const up = http.request({ hostname: "127.0.0.1", port: 8080, path: req.url, method: req.method, headers }, ur => {
      res.writeHead(ur.statusCode, ur.headers); ur.pipe(res);
    });
    up.on("error", e => { res.writeHead(502); res.end(String(e)); });
    req.pipe(up);
  });
  const PORT = 8123 + Math.floor(Math.random() * 300);
  await new Promise(r => proxy.listen(PORT, "127.0.0.1", r));
  const url = `http://127.0.0.1:${PORT}${PATH}`;
  const args = [
    "--headless=new", "--disable-gpu", "--no-sandbox", "--hide-scrollbars",
    "--disable-cache", "--disk-cache-size=1", `--user-data-dir=/tmp/ui-shots/.chrome-${Date.now()}`,
    `--window-size=${W},${H}`, "--virtual-time-budget=5000",
    `--screenshot=${OUT}`
  ];
  if (argv.dark) args.push("--force-dark-mode");
  args.push(url);
  await new Promise((resolve, reject) => {
    const child = spawn(CHROME, args, { stdio: "ignore" });
    const timer = setTimeout(() => { child.kill("SIGKILL"); reject(new Error("chrome timeout")); }, 45000);
    child.on("error", e => { clearTimeout(timer); reject(e); });
    child.on("close", () => { clearTimeout(timer); resolve(); });
  });
  proxy.close();
  // 断言：PNG 非空 + 尺寸头正确
  const buf = fs.readFileSync(OUT);
  const isPng = buf.slice(0, 8).equals(Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]));
  const w = buf.readUInt32BE(16), h = buf.readUInt32BE(20);
  const result = { out: OUT, bytes: buf.length, isPng, width: w, height: h, viewport: { w: W, h: H }, dark: !!argv.dark };
  result.ok = isPng && buf.length > 20000 && w >= W - 2 && h >= H - 2;
  console.log(JSON.stringify(result));
  if (!result.ok) process.exitCode = 1;
})().catch(e => { console.error("HARNESS_FAIL", e.message); process.exit(2); });
