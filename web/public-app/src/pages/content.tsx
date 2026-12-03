import { useEffect } from 'preact/hooks';
import { api } from '@shared/api';
import { messageFor } from '@shared/errors';
import { Markdown } from '@shared/markdown';
import { useAsync } from '../hooks';
import { Link } from '../router';
import { useSession } from '../session';
import { Alert, Button, Page, Spinner } from '../ui';

const highlights = [
  { text: '提取 B 站、抖音公开作品', path: 'M12 3v12m-4-4 4 4 4-4M5 16v4h14v-4' },
  { text: '本地保存、整理、剪辑和播放', path: 'M4 7h6l2 2h8v11H4zM4 7V4h6l2 3' },
  { text: '本地文件由你保管', path: 'M12 3l7 3v5c0 5-3 8-7 10-4-2-7-5-7-10V6zM9 12l2 2 4-4' },
];

function DownloadCard({ name, variant, description, version, apk, loading }: {
  name: string; variant: 'full' | 'free'; description: string; version?: string;
  apk?: string | null; loading: boolean;
}) {
  return (
    <article class="card download-card" aria-busy={loading || undefined}>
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
    <Page title="GetMedia" layout="home" lead="把你有权访问的公开视频和音频，提取、保存、整理并播放在自己的手机上。">
      {s.flash ? <Alert kind={s.flash.kind}>{s.flash.text}</Alert> : null}
      <ul class="highlights">
        {highlights.map(({ text, path }) => (
          <li key={text}>
            <svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8"
                 stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d={path} /></svg>
            {text}
          </li>
        ))}
      </ul>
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
  // 文档首行是 "# GetMedia 用户协议"，与页面标题重复，去掉
  const body = d ? d.text.replace(/^\s*#\s+[^\n]*\n+/, '') : '';
  return (
    <Page title={meta.title} layout="article">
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
          <p class="muted small">
            另见：<Link to={doc === 'user-agreement' ? '/legal/privacy-policy' : '/legal/user-agreement'}>
              {doc === 'user-agreement' ? '隐私说明' : '用户协议'}
            </Link>
          </p>
        </>
      ) : null}
    </Page>
  );
}

export function NotFound() {
  return (
    <Page title="页面不存在" layout="article">
      <p><Link to="/">回到首页</Link></p>
    </Page>
  );
}
