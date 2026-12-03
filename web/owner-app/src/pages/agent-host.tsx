/** 提取 Agent 页的按需加载壳。
 *
 * 和 `tts-host.tsx` / `format-convert-host.tsx` 同一套思路：页面本体（引擎条、两栏会话、
 * 密钥弹窗）只有真正进入 `/agent` 时才拉，管理台首包不背它。这一页的样式也在同一个 chunk
 * 里按需注入。
 *
 * 不用 `preact/compat` 的 lazy + Suspense——那一层自己就要几 KB，拆出来的空间会被吃回去。
 */
import { useEffect, useState } from 'preact/hooks';
import type { FunctionComponent } from 'preact';
import { Loading } from '../ui';

type AgentModule = typeof import('./agent');

let pending: Promise<AgentModule> | null = null;
let ready: AgentModule | null = null;

export function prefetchAgent(): Promise<AgentModule> {
  pending ??= import('./agent').then((mod) => {
    ready = mod;
    return mod;
  });
  return pending;
}

export function AgentHost() {
  const [Page, setPage] = useState<FunctionComponent | null>(() => ready?.AgentPage ?? null);

  useEffect(() => {
    if (ready) return;
    let alive = true;
    prefetchAgent().then((mod) => {
      if (alive) setPage(() => mod.AgentPage);
    }).catch(() => {
      // 取不到 chunk 基本等于发布目录坏了；让用户刷新页面重试。
    });
    return () => { alive = false; };
  }, []);

  return Page ? <Page /> : <Loading what="Agent" />;
}
