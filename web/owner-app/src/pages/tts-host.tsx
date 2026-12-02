/** 语音合成页的按需加载壳。
 *
 * TTS 只对唯一管理员开放，但页面代码（五目标向导、Run 步骤条、参数编辑器）不小，
 * 放进首包会让其他栏目的首屏一起变慢。这里用二十行 loader 把它拆成动态 chunk，
 * 不用 `preact/compat` 的 lazy+Suspense（compat 自己就要几 KB，拆出来的空间会被吃回去）。
 */
import { useEffect, useState } from 'preact/hooks';
import type { FunctionComponent } from 'preact';
import { Loading } from '../ui';

type TtsModule = typeof import('./tts');

let pending: Promise<TtsModule> | null = null;
let ready: TtsModule | null = null;

export function prefetchTts(): Promise<TtsModule> {
  pending ??= import('./tts').then((mod) => {
    ready = mod;
    return mod;
  });
  return pending;
}

export function TtsHost() {
  const [Page, setPage] = useState<FunctionComponent | null>(() => ready?.TtsPage ?? null);

  useEffect(() => {
    if (ready) return;
    let alive = true;
    prefetchTts().then((mod) => {
      if (alive) setPage(() => mod.TtsPage);
    }).catch(() => {
      // 取不到 chunk 基本等于发布目录坏了；让用户刷新页面重试。
    });
    return () => { alive = false; };
  }, []);

  return Page ? <Page /> : <Loading what="语音合成" />;
}
