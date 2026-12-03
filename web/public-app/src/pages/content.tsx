import { useEffect } from 'preact/hooks';
import { api } from '@shared/api';
import { messageFor } from '@shared/errors';
import { Markdown } from '@shared/markdown';
import { useAsync } from '../hooks';
import { href, Link } from '../router';
import { useSession } from '../session';
import { Alert, Button, Page, Spinner } from '../ui';

const highlights = [
  { text: '提取 B 站、抖音公开作品', path: 'M12 3v12m-4-4 4 4 4-4M5 16v4h14v-4' },
  { text: '本地保存、整理、剪辑和播放', path: 'M4 7h6l2 2h8v11H4zM4 7V4h6l2 3' },
  { text: '本地文件由你保管', path: 'M12 3l7 3v5c0 5-3 8-7 10-4-2-7-5-7-10V6zM9 12l2 2 4-4' },
];

function ProductLine() {
  return <><span>把你有权访问的公开视频和音频，</span><span>提取、保存、整理并播放在自己的手机上。</span></>;
}

function Highlights() {
  return <ul class="highlights">
    {highlights.map(({ text, path }) => (
      <li key={text}>
        <svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8"
             stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d={path} /></svg>
        {text}
      </li>
    ))}
  </ul>;
}

export function AuthBrand() {
  return <aside class="auth-brand"><strong>GetMedia</strong><p class="product-line"><ProductLine /></p><Highlights /></aside>;
}

function PhonePreview() {
  return <svg class="hero-phone" viewBox="0 0 260 320" aria-hidden="true">
    <rect x="55" y="8" width="150" height="304" rx="25" fill="var(--surface)" stroke="var(--accent)" stroke-width="3" />
    <rect x="112" y="21" width="36" height="6" rx="3" fill="var(--accent)" />
    <rect x="72" y="46" width="116" height="74" rx="11" fill="var(--info-bg)" />
    <circle cx="130" cy="83" r="18" fill="var(--accent)" /><path d="m126 75 13 8-13 8z" fill="white" />
    {[133, 179, 225].map((y) => <g key={y}>
      <rect x="72" y={y} width="116" height="37" rx="9" fill="var(--info-bg)" />
      <rect x="81" y={y + 8} width="22" height="21" rx="5" fill="var(--accent)" opacity=".48" />
      <path d={`M112 ${y + 14}h52m-52 9h34`} stroke="var(--accent)" stroke-width="3" stroke-linecap="round" opacity=".58" />
    </g>)}
    <path d="M108 289h44" stroke="var(--accent)" stroke-width="4" stroke-linecap="round" />
  </svg>;
}

function DownloadCard({ name, variant, description, version, apk, loading }: {
  name: string; variant: 'full' | 'free'; description: string; version?: string;
  apk?: string | null; loading: boolean;
}) {
  return (
    <article id={`download-${variant}`} class="card download-card" aria-busy={loading || undefined}>
      <div class="download-heading">
        <h3>{name}</h3>
        {version ? <span class="small muted" data-testid="latest-version">v{version}</span> : null}
      </div>
      <p class="muted">{description}</p>
      {loading ? <div class="download-skeleton" aria-label="正在加载下载地址" role="status" />
        : apk ? <a class="btn btn-primary" href={apk} rel="noopener noreferrer" data-testid={`apk-link-${variant}`}>下载{name}</a>
        : <Button variant="secondary" disabled>暂未发布</Button>}
    </article>
  );
}

export function Home() {
  const s = useSession();
  const cfg = s.config;
  const setFlash = s.setFlash;
  useEffect(() => () => setFlash(null), [setFlash]);
  const latest = cfg?.latest;
  const loading = !cfg && !s.configError;

  return (
    <Page title="GetMedia" layout="home" lead={<ProductLine />} heroArt={<PhonePreview />}>
      {s.flash ? <Alert kind={s.flash.kind}>{s.flash.text}</Alert> : null}
      <Highlights />
      <section id="download" aria-labelledby="download-title">
        <h2 id="download-title">下载手机应用（Android）</h2>
        {s.configError ? (
          <Alert kind="warn">暂时无法获取版本信息。 <Button type="button" variant="secondary" onClick={s.reloadConfig}>重试</Button></Alert>
        ) : (
          <div class="download-grid">
            <DownloadCard name="完整版" variant="full" description="支持云端同步、原件归档和批量导出" version={latest?.version} apk={latest?.apk} loading={loading} />
            <DownloadCard name="免费版" variant="free" description="本地提取、整理、剪辑和播放" version={latest?.free?.apk ? latest.version : undefined} apk={latest?.free?.apk} loading={loading} />
          </div>
        )}
      </section>
      {s.state.status === 'anon' ? (
        <div class="account-prompt">
          <div><strong>使用前需要账号</strong>
            {cfg && !cfg.registration_open ? <div class="small muted">目前未开放自由注册，持有邀请码仍可注册。</div> : null}
          </div>
          <div class="page-actions"><Link class="btn btn-primary" to="/register">注册</Link><Link class="btn btn-secondary" to="/login">登录</Link></div>
        </div>
      ) : null}
    </Page>
  );
}

const DOCS = {
  'user-agreement': { key: 'user_agreement', title: '用户协议' },
  'privacy-policy': { key: 'privacy_policy', title: '隐私说明' },
} as const;

export function Legal({ doc }: { doc: keyof typeof DOCS }) {
  const meta = DOCS[doc];
  const legal = useAsync(() => api.legal(), []);
  const d = legal.data?.[meta.key];
  // 页面已从接口字段渲染标题、版本与生效日期。
  const body = d ? d.text.trimStart()
    .replace(/^(?:# [^\n]+\n+|版本：v\d+[^\n]*\n+){1,2}/, '') : '';
  return (
    <Page title={meta.title} layout="article" before={
      <a class="legal-back" href={href('/')} onClick={(e) => {
        if (history.length > 1 && (history.state?.getmediaPrevious || document.referrer.startsWith(location.origin + href('/')))) {
          e.preventDefault();
          history.back();
        }
      }}>← 返回</a>
    }>
      {legal.loading && !d ? <Spinner /> : null}
      {legal.error ? (
        <Alert>
          无法加载{meta.title}：{messageFor(legal.error)} <Button variant="secondary" onClick={legal.reload}>重试</Button>
        </Alert>
      ) : null}
      {d ? (
        <>
          <p class="muted small" data-testid="legal-meta">版本 v{d.version} · {d.effective_date} 生效</p>
          <Markdown text={body} headingOffset={0} />  {/* 已去掉文档自带的 # 标题；## 小节直接作为 h2，紧接页面 h1，不跳级 */}
        </>
      ) : null}
    </Page>
  );
}

export function NotFound() {
  return (
    <Page title="页面不存在" heading="404" layout="missing" lead="页面不存在。">
      <Link class="btn btn-primary" to="/">回到首页</Link>
    </Page>
  );
}
