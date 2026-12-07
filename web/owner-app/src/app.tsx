/** 管理台认证壳。页面登录跳转由边缘处理；接口的 404 仍可能是正常的资源错误。
 * 客户端只有在公开会话接口确认 401 后才提示会话已过期并返回登录页。
 */
import type { ComponentChildren } from 'preact';
import type { JSX } from 'preact';
import { useEffect, useRef, useState } from 'preact/hooks';
import { isApiError, messageFor } from '@shared/errors';
import { isAdmin } from '@shared/api';
import { LOGIN_URL, PUBLIC_BASE, SESSION_EXPIRED_EVENT, checkOwnerSession, ownerApi, type Me, type OwnerConfig } from './api';
import { Link, navigate, useRoute } from './router';
import { prefetchLists } from './swr';
import { Placeholder, sectionFor, visibleSections } from './sections';
import { Overview } from './pages/overview';
import { SectionIcon } from './icons';
import { FeedbackPage } from './pages/feedback';
import { LibraryPage } from './pages/library';
import { ExtractPage } from './pages/extract';
import { CreatorsPage } from './pages/creators';
import { SchedulesPage } from './pages/schedules';
import { AgentHost } from './pages/agent-host';
import { PlatformsPage } from './pages/platforms';
import { MaintenancePage } from './pages/maintenance';
import { AiPage } from './pages/ai';
import { FormatConvertHost } from './pages/format-convert-host';
import { TtsHost } from './pages/tts-host';
import { AccountsPage } from './pages/accounts';
import { InvitesPage } from './pages/invites';

/** 栏目路径 → 真实页面。十二个栏目都已接完；漏注册的栏目会落到 `Placeholder`（列出接口与"还差什么"）。
 *  `/accounts`、`/invites`、`/feedback`、`/maintenance` 只有 admin 能看到导航；
 *  `/tts` 更进一步，只对 admin 且 login_name=luckyrichor 开放。页面本身也会再拦一道。 */
const PAGES: Record<string, () => JSX.Element | null> = {
  '/accounts': AccountsPage,
  '/invites': InvitesPage,
  '/feedback': FeedbackPage,
  '/library': LibraryPage,
  '/extract': ExtractPage,
  '/creators': CreatorsPage,
  '/schedules': SchedulesPage,
  '/agent': AgentHost,
  '/platforms': PlatformsPage,
  '/maintenance': MaintenancePage,
  '/ai': AiPage,
  '/convert': FormatConvertHost,
  '/tts': TtsHost,
};

type Gate =
  | { k: 'loading' }
  | { k: 'login' }
  | { k: 'hidden' }
  | { k: 'forbidden' }
  | { k: 'error'; message: string }
  | { k: 'ready'; cfg: OwnerConfig; me: Me };

function useGate(): { gate: Gate; retry: () => void } {
  const [gate, setGate] = useState<Gate>({ k: 'loading' });
  const [tick, setTick] = useState(0);

  useEffect(() => {
    let alive = true;
    setGate({ k: 'loading' });
    (async () => {
      /** 两个请求**并行**发：探针和账号信息互不依赖，串行等于白等一个跨境往返。
       *  代价是「通道被隐藏」时也会多打一次 `/account/me`——边缘对这两条路径一律回 404，
       *  所以不会因此暴露管理台的存在（见 nginx 的 `getmedia-prefix.conf`）。
       *
       *  判定优先级沿用串行时的顺序：隐藏 > 未登录 > 无权限 > 其他错误，
       *  这样「两个都 404」和「404 + 401」都仍然落回「页面不存在」。 */
      const [cfgR, meR] = await ownerApi.enter();
      if (!alive) return;
      const errs = [cfgR, meR]
        .filter((r): r is PromiseRejectedResult => r.status === 'rejected')
        .map((r) => r.reason as unknown);
      const hit = (code: number) => errs.some((e) => isApiError(e) && e.status === code);
      if (hit(404)) setGate({ k: 'hidden' });
      else if (hit(401)) setGate({ k: 'login' });
      else if (hit(403)) setGate({ k: 'forbidden' });
      else if (errs.length > 0) setGate({ k: 'error', message: messageFor(errs[0]) });
      else {
        setGate({
          k: 'ready',
          cfg: (cfgR as PromiseFulfilledResult<OwnerConfig>).value,
          me: (meR as PromiseFulfilledResult<Me>).value,
        });
      }
    })();
    return () => {
      alive = false;
    };
  }, [tick]);

  return { gate, retry: () => setTick((n) => n + 1) };
}

function Center({ children }: { children: ComponentChildren }) {
  return (
    <main class="center">
      <div class="panel">{children}</div>
    </main>
  );
}

/** 未登录：只给入口，不自动跳转（跳转是"这里需要登录"的信号，不需要给扫描器）。
 *  正常流程是先在公开站 /getmedia/login 登录，登录成功后由公开站读 tier、owner 才引导进 /owner/。
 */
function LoginNeeded() {
  return (
    <Center>
      <h1>需要先登录</h1>
      <p class="lead">管理台只对完整版与管理员账号开放。请先登录，登录后会按账号权限决定能不能进来。</p>
      <p>
        <a class="btn" href={LOGIN_URL}>去登录</a>
      </p>
      <p class="small muted">
        登录后仍回到这一页，通常是浏览器禁用了 Cookie —— 管理台依赖 HttpOnly 会话 Cookie，
        没有它无法保持登录。
      </p>
      <p class="small"><Link to={PUBLIC_BASE}>返回公开站</Link></p>
    </Center>
  );
}

/** 404：边缘对"匿名"和"非 owner"都给这个状态，对外不区分，所以文案也不能替它区分。 */
function Hidden() {
  return (
    <Center>
      <h1>页面不存在</h1>
      <p class="lead">这个地址下没有内容。</p>
      <p class="small muted">如果你是从书签或历史记录进来的，可能是旧链接。</p>
      <p>
        <a class="btn btn-ghost" href={PUBLIC_BASE}>返回公开站</a>
      </p>
    </Center>
  );
}

function Forbidden() {
  return (
    <Center>
      <h1>当前账号没有完整版权限</h1>
      <p class="lead">这个账号可以正常使用手机应用与公开网页，但管理台只对完整版与管理员开放。</p>
      <p class="small muted">
        如果你认为这是误判：确认登录的是正确的账号（右上角没有切换账号的入口，需要先在公开站退出再登录）。
      </p>
      <p>
        <a class="btn" href={`${PUBLIC_BASE}account`}>查看当前账号</a>{' '}
        <a class="btn btn-ghost" href={PUBLIC_BASE}>返回公开站</a>
      </p>
    </Center>
  );
}

function Failed({ message, retry }: { message: string; retry: () => void }) {
  return (
    <Center>
      <h1>管理台暂时打不开</h1>
      <div class="alert warn">{message}</div>
      <p class="small muted">
        常见原因：API 未启动、nginx owner 通道未配置、或服务器正在维护。重试不会改变任何数据。
      </p>
      <p>
        <button type="button" class="btn" onClick={retry}>重试</button>{' '}
        <a class="btn btn-ghost" href={PUBLIC_BASE}>返回公开站</a>
      </p>
    </Center>
  );
}

function Header({ me, page }: { me: Me; page?: string }) {
  const [busy, setBusy] = useState(false);
  async function logout() {
    setBusy(true);
    try {
      await ownerApi.logout();
    } catch {
      /* 会话已失效也算退出成功 */
    } finally {
      location.replace(PUBLIC_BASE);
    }
  }
  return (
    <header class={page ? 'top top-tts' : 'top'}>
      <div class="brand">
        <span class="brand-name">GetMedia</span>{' '}
        {page ? (
          <>
            <span class="top-sep" aria-hidden="true">/</span>
            <span class="top-page">{page}</span>
          </>
        ) : (
          <span class="tag owner">管理台</span>
        )}
      </div>
      <div class="who">
        {/* 只有管理员加绿色标识；免费版/完整版不加任何标签，免得把"有效期"之类的事混进页头 */}
        {isAdmin(me.tier) ? <span class="tag admin">管理员</span> : null}
        <span class="who-name">{me.login_name}</span>
        {/* 退出是低频动作，用低调的文字按钮：不跟页面里的主按钮抢注意力 */}
        <button type="button" class="text-btn muted logout" disabled={busy} onClick={() => void logout()}>
          退出
        </button>
      </div>
    </header>
  );
}

/** 侧栏宽度：拖动或方向键改，刷新保留。限宽是为了窄屏不把内容挤没、宽屏不出现一条大空白。 */
const SIDE_MIN = 176;
const SIDE_MAX = 380;
const SIDE_DEFAULT = 220;
const SIDE_KEY = 'gmo.side-width';

function clampSide(n: number): number {
  return Math.min(SIDE_MAX, Math.max(SIDE_MIN, Math.round(n)));
}

function readSideWidth(): number {
  try {
    const saved = Number(localStorage.getItem(SIDE_KEY));
    return Number.isFinite(saved) && saved > 0 ? clampSide(saved) : SIDE_DEFAULT;
  } catch {
    return SIDE_DEFAULT; // 隐私模式/禁用存储：本次会话用默认值，不影响其它功能
  }
}

function saveSideWidth(n: number): void {
  try {
    localStorage.setItem(SIDE_KEY, String(clampSide(n)));
  } catch {
    /* 存不了就只保留在内存里 */
  }
}

/** 拖动条：鼠标/触屏拖，方向键微调（Shift 加大步长），Home/End 到两端，双击复位。
 *  窄屏（<768px）由 CSS 隐藏——那里侧栏已经变成顶部横向导航，没有再拖的必要。 */
function SideResizer({ width, onWidth }: { width: number; onWidth: (n: number) => void }) {
  const drag = useRef<{ x: number; start: number } | null>(null);
  const [active, setActive] = useState(false);
  const latest = useRef(width);
  latest.current = width;

  useEffect(() => {
    if (!active) return;
    const move = (e: PointerEvent) => {
      if (!drag.current) return;
      const next = clampSide(drag.current.start + e.clientX - drag.current.x);
      latest.current = next;
      onWidth(next);
    };
    const up = () => {
      drag.current = null;
      setActive(false);
      saveSideWidth(latest.current);
    };
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', up);
    window.addEventListener('pointercancel', up);
    return () => {
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', up);
      window.removeEventListener('pointercancel', up);
    };
  }, [active, onWidth]);

  function nudge(delta: number) {
    const next = clampSide(latest.current + delta);
    onWidth(next);
    saveSideWidth(next);
  }

  return (
    <div
      class={active ? 'side-resizer active' : 'side-resizer'}
      role="separator"
      aria-orientation="vertical"
      aria-label="调整侧栏宽度"
      aria-valuemin={SIDE_MIN}
      aria-valuemax={SIDE_MAX}
      aria-valuenow={width}
      tabIndex={0}
      title="拖动调整侧栏宽度；方向键微调，双击复位"
      onPointerDown={(e) => {
        if (e.button !== 0) return;
        e.preventDefault();
        drag.current = { x: e.clientX, start: width };
        setActive(true);
      }}
      onKeyDown={(e) => {
        if (e.key === 'ArrowLeft') { e.preventDefault(); nudge(e.shiftKey ? -32 : -8); }
        else if (e.key === 'ArrowRight') { e.preventDefault(); nudge(e.shiftKey ? 32 : 8); }
        else if (e.key === 'Home') { e.preventDefault(); onWidth(SIDE_MIN); saveSideWidth(SIDE_MIN); }
        else if (e.key === 'End') { e.preventDefault(); onWidth(SIDE_MAX); saveSideWidth(SIDE_MAX); }
      }}
      onDblClick={() => { onWidth(SIDE_DEFAULT); saveSideWidth(SIDE_DEFAULT); }}
    />
  );
}

/** 左侧导航：图标 + 文字，选中项淡蓝底 + 主色字（不再用左边那条 3px 色条）。
 *  高度撑满视口、内部滚动，内容再长也不会在中间断开（见 styles.css 的 .side）。 */
function Nav({ path, tier, loginName }: { path: string; tier: string; loginName: string }) {
  const items = [
    { path: '/', label: '概览' },
    ...visibleSections(tier, loginName).map((s) => ({ path: s.path, label: s.label })),
  ];
  return (
    <nav class="side" aria-label="管理台导航">
      <ul class="nav-list">
        {items.map((it) => {
          const on = path === it.path;
          return (
            <li>
              <Link to={it.path} class={on ? 'nav-item on' : 'nav-item'} aria-current={on ? 'page' : undefined}>
                <span class="nav-ico"><SectionIcon path={it.path} /></span>
                <span class="nav-label">{it.label}</span>
              </Link>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}

/** 内容区的内边距档：表格页（列多、要铺满）左右只留 12px，其余页 28px。
 *  内容区本身不再设 max-width——1280 屏上这 16px 的差别就是「表格要不要横向滚」的分界。 */
const COMPACT: Record<string, string> = {
  '/accounts': 'content content-compact',
  '/invites': 'content content-compact',
  '/creators': 'content content-compact',
  '/extract': 'content content-compact',
};

function Shell({ cfg, me }: { cfg: OwnerConfig; me: Me }) {
  const path = useRoute();
  const section = sectionFor(path);
  const Page = PAGES[path];
  const [sideW, setSideW] = useState(readSideWidth);
  // 管理员专属的栏目（权限管理 / 邀请码 / 反馈邮件箱 / 库维护）：导航里不显示，
  // 手输地址也不给看——一律按「页面不存在」处理，与边缘对匿名返回 404 的做法一致。
  // 语音合成再收紧一层：只有 admin 且 login_name=luckyrichor 才放行。
  const lockedLogin = section?.adminLogin != null && section.adminLogin !== me.login_name;
  const hidden = (section?.adminOnly === true && !isAdmin(me.tier)) || lockedLogin;
  const body = hidden
    ? <Missing />
    : path === '/' ? <Overview cfg={cfg} tier={me.tier} loginName={me.login_name} /> : Page ? <Page /> : section ? <Placeholder section={section} /> : <Missing />;
  return (
    <>
      <Header me={me} page={path === '/tts' ? '语音合成' : undefined} />
      <div class={path === '/agent' ? 'layout agent-layout' : 'layout'} style={`--side-w: ${sideW}px`}>
        <Nav path={path} tier={me.tier} loginName={me.login_name} />
        <SideResizer width={sideW} onWidth={setSideW} />
        <main class={COMPACT[path] ?? 'content'}>{body}</main>
      </div>
    </>
  );
}

function Missing() {
  const path = useRoute();
  return (
    <Center>
      <h1>页面不存在</h1>
      <p class="lead">
        <code>{path}</code> 不在管理台的栏目表里。
      </p>
      <p><Link to="/">回到概览</Link></p>
    </Center>
  );
}

export function App() {
  const { gate, retry } = useGate();
  const [expired, setExpired] = useState(false);
  useEffect(() => {
    const onExpired = () => setExpired(true);
    const onChunkError = () => { void checkOwnerSession(); };
    window.addEventListener(SESSION_EXPIRED_EVENT, onExpired);
    window.addEventListener('vite:preloadError', onChunkError);
    return () => {
      window.removeEventListener(SESSION_EXPIRED_EVENT, onExpired);
      window.removeEventListener('vite:preloadError', onChunkError);
    };
  }, []);
  useEffect(() => {
    if (!expired) return;
    const timer = window.setTimeout(goLogin, 900);
    return () => window.clearTimeout(timer);
  }, [expired]);

  useEffect(() => {
    // 从栏目页直接刷新时，路由已经在 URL 里；这里只保证首屏不滚到中间
    window.scrollTo(0, 0);
  }, []);

  /** 身份一确认就空闲预取三个列表页的数据（媒体库 / 单个提取 / 批量提取）。
   *  它们是最常切过去的页面，提前拉好，第一次点进去也不用干等一个来回。
   *  失败静默：页面自己挂载时还会再拉。 */
  useEffect(() => {
    if (gate.k === 'ready') prefetchLists();
  }, [gate.k]);

  if (expired) return (
    <Center>
      <div role="alert">
        <h1>登录已过期</h1>
        <p class="lead">正在前往登录页…</p>
      </div>
      <a class="btn" href={LOGIN_URL}>去登录</a>
    </Center>
  );

  switch (gate.k) {
    case 'loading':
      return (
        <Center>
          <p class="muted">正在确认身份…</p>
        </Center>
      );
    case 'login':
      return <LoginNeeded />;
    case 'hidden':
      return <Hidden />;
    case 'forbidden':
      return <Forbidden />;
    case 'error':
      return <Failed message={gate.message} retry={retry} />;
    case 'ready':
      return <Shell cfg={gate.cfg} me={gate.me} />;
  }
}

// 供 5c 起的页面复用：401/403 时把壳切回对应状态（现在只导出，避免各页各写一套）
export function goLogin(): void {
  location.replace(LOGIN_URL);
}
export function goHome(): void {
  navigate('/');
}
