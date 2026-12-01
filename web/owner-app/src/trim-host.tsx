/** 剪辑弹窗的按需加载壳。
 *
 * 为什么单开一个文件：`trim.tsx` 一家就占了首包约 6 KB gzip（时间轴画布、波形/雪碧图、
 * 段编辑、格式多选、批量进度），而打开媒体库的人绝大多数是来听歌的，不是来剪的。
 * 把它拆成动态 chunk，首包立刻轻 6 KB —— 管理台体积上限卡在 90 KB，这一下才有余量。
 *
 * 为什么不用 `preact/compat` 的 `lazy` + `Suspense`：compat 那一层自己就要几 KB，
 * 拆出来的空间正好被它吃回去，等于白拆。这里二十行的 loader 够用。
 *
 * 两级体验：
 * - chunk **已经**在手里（悬停按钮预热过、或这次会话开过一次）→ 第一次渲染就是弹窗，
 *   跟拆包前完全一样，没有空帧；
 * - 还没到手（手机上直接点）→ 先渲染 null，chunk 到了再出弹窗，通常几十毫秒。
 */
import { useEffect, useState } from 'preact/hooks';
import type { FunctionComponent } from 'preact';
import type { TrimProps } from './trim';

type TrimModule = typeof import('./trim');

let pending: Promise<TrimModule> | null = null;
/** chunk 到手后留一份：下次开弹窗就不用等，首帧直接渲染。 */
let ready: TrimModule | null = null;

/** 预热：按钮 hover / focus 时调一次，真正点开就不用等。重复调用只发一个请求。 */
export function prefetchTrim(): Promise<TrimModule> {
  pending ??= import('./trim').then((mod) => {
    ready = mod;
    return mod;
  });
  return pending;
}

export function TrimHost(props: TrimProps) {
  // 已经到手就同步拿到组件（惰性初始化），弹窗在这一次渲染里就出现
  const [Dialog, setDialog] = useState<FunctionComponent<TrimProps> | null>(
    () => ready?.TrimDialog ?? null,
  );

  useEffect(() => {
    if (ready) return;
    let alive = true;
    prefetchTrim().then((mod) => {
      // chunk 到手之前弹窗可能已经被关掉了（快速连点），这时别再 setState
      if (alive) setDialog(() => mod.TrimDialog);
    }).catch(() => {
      // 取不到 chunk 基本等于发布目录坏了；不弹错误，让用户再点一次（浏览器会重试）
    });
    return () => { alive = false; };
  }, []);

  return Dialog ? <Dialog {...props} /> : null;
}
