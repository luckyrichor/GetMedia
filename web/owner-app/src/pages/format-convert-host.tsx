/** 格式转换页的按需加载壳。
 *
 * 和 `trim-host.tsx` 同一套思路：页面本体（输入白名单展示、目标多选、任务卡、
 * 下载与确认保存）只在真正进入 `/convert` 时才拉，管理台首包不背它。
 *
 * 不用 `preact/compat` 的 lazy + Suspense——那一层自己就要几 KB，拆出来的空间会被吃回去。
 */
import { useEffect, useState } from 'preact/hooks';
import type { FunctionComponent } from 'preact';

type ConvertModule = typeof import('./format-convert');

let pending: Promise<ConvertModule> | null = null;
let ready: ConvertModule | null = null;

export function prefetchFormatConvert(): Promise<ConvertModule> {
  pending ??= import('./format-convert').then((mod) => {
    ready = mod;
    return mod;
  });
  return pending;
}

export function FormatConvertHost() {
  const [Page, setPage] = useState<FunctionComponent | null>(() => ready?.FormatConvertPage ?? null);

  useEffect(() => {
    if (ready) return;
    let alive = true;
    prefetchFormatConvert().then((mod) => {
      if (alive) setPage(() => mod.FormatConvertPage);
    }).catch(() => {
      // chunk 取不到通常是发布目录不完整；保持空白，下一次导航会再试。
    });
    return () => { alive = false; };
  }, []);

  return Page ? <Page /> : null;
}
