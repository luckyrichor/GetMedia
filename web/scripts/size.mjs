// 产物体积检查：**首包**（index.html 直接引用的 JS/CSS）gzip 合计不超过上限。
// 公开页 60 KB；管理台 90 KB。
//
// 为什么只算首包：0.1.66 起剪辑弹窗拆成了动态 chunk（`trim-*.js`），只在用户点「剪辑」
// 时才下载，不该算进首屏预算——否则拆包毫无意义。按需 chunk 单独统计并打印，只做观察。
//
// 上限的来路（别一路往上抬，抬之前先拆）：
// 80 → 90：加剪辑弹窗时从 80 上调（时间轴 / 段编辑 / 批量进度一共 5.9 KB gzip，
//          调前实测 78.4 KB，压不进 80）；2026-12-01 加快捷剪辑和「点时间轴就定位画面」，
//          实测 87.7 KB，88 只剩 0.3 KB 余量，抬到 90。
// 同日再加快捷剪辑的两个秒数输入与输出格式多选 89.2 KB；播不了的容器加悬停提示 89.4 KB；
// 批量剪辑覆盖时的「原文件名覆盖」按钮 89.6 KB；库维护页「查看日志」89.7 KB —— 余量只剩
// 0.3 KB，于是把剪辑弹窗拆出去（首包回落到约 84 KB），而不是继续抬上限。
import { readFileSync, readdirSync, statSync } from "node:fs";
import { gzipSync } from "node:zlib";
import { join } from "node:path";

const app = process.argv[2] ?? "public-app";
const dir = new URL(`../${app}/dist/`, import.meta.url).pathname;
const limit = app === "owner-app" ? 90 : 60;

// index.html 里出现的资源就是首屏要下的（入口 JS + CSS，含 Vite 插的 modulepreload）
const html = readFileSync(join(dir, "index.html"), "utf8");
const initial = new Set(
  [...html.matchAll(/(?:src|href)="[^"]*?(assets\/[A-Za-z0-9._-]+\.(?:js|css))"/g)].map((m) => m[1]),
);

let first = 0;
let lazy = 0;
const walk = (d) => readdirSync(d).forEach((f) => {
  const p = join(d, f);
  if (statSync(p).isDirectory()) return walk(p);
  if (!/\.(js|css)$/.test(f)) return;
  const gz = gzipSync(readFileSync(p)).length;
  const rel = p.slice(dir.length);
  const isFirst = initial.has(rel);
  if (isFirst) first += gz; else lazy += gz;
  console.log(`${rel.padEnd(36)} ${String(statSync(p).size).padStart(7)} B  gzip ${String(gz).padStart(6)} B  ${isFirst ? "首包" : "按需"}`);
});
walk(dir);

console.log(`[${app}] 首包 gzip 合计 ${(first / 1024).toFixed(1)} KB（上限 ${limit} KB）`
  + (lazy ? `；按需 chunk ${(lazy / 1024).toFixed(1)} KB` : ""));
if (first > limit * 1024) { console.error("首包体积超限"); process.exit(1); }
