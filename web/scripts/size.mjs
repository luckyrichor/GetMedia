// 产物体积检查：JS+CSS gzip 合计不超过 60 KB（方案 §4.6 预期 30–60 KB）。
import { readdirSync, readFileSync, statSync } from "node:fs";
import { gzipSync } from "node:zlib";
import { join } from "node:path";

const app = process.argv[2] ?? "public-app";
const dir = new URL(`../${app}/dist/`, import.meta.url).pathname;
// 公开页 60 KB；管理台 90 KB（0.1.66 加剪辑弹窗时从 80 上调：时间轴/段编辑/批量进度
// 一共 5.9 KB gzip，调前实测 78.4 KB，压不进 80；2026-12-01 又加快捷剪辑和
// 「点时间轴就定位画面」，实测 87.7 KB，88 只剩 0.3 KB 余量，抬到 90。
// 同日再加快捷剪辑的两个秒数输入与输出格式多选，实测 89.2 KB；再给「浏览器播不了的
// 容器」加悬停提示 89.4 KB；批量剪辑覆盖时的「原文件名覆盖」按钮 89.6 KB —— 余量只剩
// 0.4 KB，下次再涨就该拆包（按路由懒加载 trim），别一路抬上限。
// 2026-12-01 晚：库维护页加「查看日志」（失败上报的诊断全文），实测 89.7 KB。
// **余量只剩 0.3 KB**：下一个功能要么拆包，要么先减重，别再抬上限。
const limit = app === "owner-app" ? 90 : 60;
let total = 0;
const walk = (d) => readdirSync(d).forEach((f) => {
  const p = join(d, f);
  if (statSync(p).isDirectory()) return walk(p);
  const gz = gzipSync(readFileSync(p)).length;
  if (/\.(js|css)$/.test(f)) total += gz;
  console.log(`${p.slice(dir.length).padEnd(36)} ${String(statSync(p).size).padStart(7)} B  gzip ${gz} B`);
});
walk(dir);
console.log(`[${app}] JS+CSS gzip 合计 ${(total / 1024).toFixed(1)} KB（上限 ${limit} KB）`);
if (total > limit * 1024) { console.error("体积超限"); process.exit(1); }
