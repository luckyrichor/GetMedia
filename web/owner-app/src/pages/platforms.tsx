/** 5e：平台授权。
 *
 * 这里经手的只有"状态"和"会话号"：Cookie 文本只在提交那一刻穿过内存，提交后立刻从页面清掉，
 * 服务端也只回状态与数量（密文在库里，文件是 600 的 Netscape 格式）。
 * 保险箱不可用时整页只读并说明原因——没有密钥，导进来的 Cookie 也解不开。
 *
 * 只剩两种方式：扫码（服务端拿平台的登录二维码，手机扫完平台把 Cookie 交回服务端，
 * 这里每 3 秒问一次状态）和粘贴 Cookie（人自己完成）。原来的「手机网页登录授权」已删除——
 * 它只是建一个会话占位，服务端不参与任何一步，点完只能干等。
 *
 * 注意：抖音现在的主力路径是**手机 App 内登录**（App 用 WebView 跑抖音自己的登录页，
 * 再把登录态交给服务器）。这一页看不到那个过程，只会看到绑定来源显示「App 内登录」，
 * 所以顶部有一段指引，避免用户以为这里少了一个按钮。
 */
import { useEffect, useRef, useState } from 'preact/hooks';
import { messageFor } from '@shared/errors';
import {
  ownerApi, type AuthSession, type Binding, type CredentialState, type OwnerConfig, type PlatformInfo,
} from '../api';
import { platformName } from '../labels';
import { ErrorBox, Field, fmtTime, Loading } from '../ui';

interface Data {
  platforms: PlatformInfo[];
  // 抖音开放平台 OAuth 是否配好（服务端 /platforms 的 oauth_configured），页面顶部那行提示用
  oauth: boolean;
  bindings: Binding[];
  creds: CredentialState[];
  cfg: OwnerConfig;
}

const QR_STATE_TEXT: Record<string, string> = {
  waiting: '等待扫码：用手机 B 站 App 扫上面的二维码',
  scanned: '已扫码，请在手机上点「确认登录」',
  done: '扫码确认完成，授权已保存',
  expired: '二维码已失效（3 分钟有效），请点「重新生成二维码」',
  failed: '扫码成功了，但平台没把登录凭据交回来，这次作废——请点「重新生成二维码」再扫一次',
};

const SOURCE_TEXT: Record<string, string> = {
  qr: '扫码登录',
  // App 内网页登录：Cookie 由手机 App 直接交给服务器，不经过这台浏览器
  app: 'App 内登录',
  cookie: '导入 Cookie',
  // 老数据里可能还留着 source=webview 的绑定（这个方式已删），照样给个人话名字
  webview: '网页登录（旧）',
};

export function PlatformsPage() {
  const [data, setData] = useState<Data | null>(null);
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);
  const [session, setSession] = useState<AuthSession | null>(null);
  const [cookie, setCookie] = useState('');
  const [note, setNote] = useState('');
  const pollTimer = useRef<number | null>(null);
  const polling = useRef(false);          // 一次只允许一个轮询在飞（定时器与手动点击不并发）

  async function load() {
    setErr('');
    try {
      const [p, b, cfg] = await Promise.all([ownerApi.platforms(), ownerApi.bindings(), ownerApi.config()]);
      setData({ platforms: p.platforms, oauth: p.oauth_configured, bindings: b.bindings, creds: b.credentials, cfg });
    } catch (e) {
      setErr(messageFor(e));
    }
  }

  useEffect(() => {
    void load();
  }, []);

  const vaultOff = data ? !data.cfg.credential_vault : false;

  async function start(platform: string, method: 'qr' | 'cookie') {
    setBusy(true);
    setErr('');
    setNote('');
    setCookie('');
    try {
      const s = await ownerApi.startAuth(platform, method);
      setSession(s);
      setNote(
        method === 'qr'
          ? '二维码已生成：用手机 B 站 App 扫一下并在手机上确认，这里会自动刷新状态。'
          : '会话已建。把该平台的登录 Cookie 粘贴到下面再提交；提交成功后这段文本会立刻从页面清掉。',
      );
    } catch (e) {
      setErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  async function check(silent = false) {
    if (!session || polling.current) return;
    polling.current = true;
    if (!silent) {
      setBusy(true);
      setErr('');
    }
    try {
      const s = await (session.method === 'qr'
        ? ownerApi.qrPoll(session.session_id)
        : ownerApi.authStatus(session.session_id));
      setSession({ ...session, ...s });
      setNote(
        s.status === 'done'
          ? '授权完成，绑定已更新。'
          : s.status === 'pending'
            ? session.method === 'qr'
              ? QR_STATE_TEXT[s.qr_state || 'waiting'] || '等待扫码'
              : '还在等待（会话 10 分钟内有效）。'
            : s.status === 'expired' || s.status === 'failed'
              ? QR_STATE_TEXT[s.status] || '这次授权没完成，请重新发起。'
              : `当前状态：${s.status}`,
      );
      if (s.status === 'done') await load();
    } catch (e) {
      // 自动轮询失败不弹红框（大多是网络抖动），但也不能一声不响——写在提示行里
      if (silent) setNote(`查询扫码状态失败，正在重试…（${messageFor(e)}）`);
      else setErr(messageFor(e));
    } finally {
      polling.current = false;
      if (!silent) setBusy(false);
    }
  }

  // 扫码时自动问状态：3 秒一次（B 站二维码 3 分钟有效，约 60 次足够），到点就停
  const qrLive = session?.method === 'qr' && session.status === 'pending';
  useEffect(() => {
    if (!qrLive) return;
    pollTimer.current = window.setInterval(() => void check(true), 3000);
    return () => {
      if (pollTimer.current) window.clearInterval(pollTimer.current);
      pollTimer.current = null;
    };
  }, [qrLive, session?.session_id, session?.status]);

  async function submit() {
    if (!session || !cookie.trim()) {
      setErr('先粘贴 Cookie');
      return;
    }
    if (!confirm('确认把这段 Cookie 提交给服务器保存？提交后页面会立刻清空这段文本。')) return;
    setBusy(true);
    setErr('');
    try {
      await ownerApi.submitCookie(session.session_id, cookie.trim());
      setCookie('');
      setNote('已保存。页面不再保留这段文本，服务端只回显状态。');
      setSession(null);
      await load();
    } catch (e) {
      setErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  async function cancel() {
    if (!session) return;
    setBusy(true);
    try {
      await ownerApi.cancelAuth(session.session_id);
      setSession(null);
      setCookie('');
      setNote('已取消这次授权会话。');
    } catch (e) {
      setErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  async function unbind(p: PlatformInfo) {
    if (!confirm(`解绑${p.name}？会删除服务器上的凭据与 Cookie 文件，媒体库不受影响。`)) return;
    setBusy(true);
    setErr('');
    try {
      await ownerApi.unbind(p.platform);
      setNote(`已解绑${p.name}。`);
      await load();
    } catch (e) {
      setErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  if (!data && !err) return <Loading what="平台授权状态" />;

  return (
    <>
      <h1>平台授权</h1>
      {err && <ErrorBox message={err} retry={() => void load()} />}

      {vaultOff && (
        <div class="alert warn">
          <strong>凭据保险箱不可用</strong>（服务器未配置 GETMEDIA_CRED_KEY）。这一页只能看状态：
          新的 Cookie 存不进去，已有的也解不开。需要先在服务器上配置密钥并重启 API。
        </div>
      )}

      {data && (
        <>
          <div class="alert info small">
            <div>
              <strong>推荐在 App 里授权</strong>：手机 App「我的 → 平台授权」里，B 站扫码、抖音在
              App 内登录，登录态由 App 直接交给服务器并存到这个账号名下，不用手动碰 Cookie。
            </div>
            <div>
              这一页保留两种备用方式：扫码（B 站）与粘贴 Cookie（两个平台都行）。
              抖音开放平台 OAuth：{data.oauth ? '已配置' : '未配置（回调用不了，用上面两种方式）'}。
            </div>
          </div>

          <ul class="jobs">
            {data.platforms.map((p) => {
              const b = data.bindings.find((x) => x.platform === p.platform);
              return (
                <li class="job">
                  <div class="job-head">
                    <span class={`tag ${b ? 'ok' : ''}`}>{b ? '已绑定' : '未绑定'}</span>
                    <span class="grow ellipsis">{p.name}</span>
                  </div>
                  <div class="small muted">{p.hint}</div>

                  {b && (
                    <div class="kv-grid">
                      <Field label="绑定来源" value={SOURCE_TEXT[b.source] || b.source || '未知'} />
                      {/* 只留具体时间：用户不要「（1 分钟前）」这种相对时间 */}
                      <Field label="绑定时间" value={fmtTime(b.bound_at)} />
                      {/* 这里只展示"从哪来、什么时候绑的"。「凭据 N 个 Cookie · active」是内部状态
                          （active 只表示服务器上有这份记录且没解绑，不代表平台那边还有效），
                          「能否解密」是故障诊断位，「凭据更新时间」与绑定时间永远相同
                          （服务端 _save 用同一个 now 写两张表，重新绑定是唯一写入路径）——都不展示。 */}
                    </div>
                  )}

                  <div class="row-actions">
                    {p.methods.includes('qr') && (
                      <button type="button" class="btn btn-ghost small" disabled={busy || vaultOff}
                              onClick={() => void start(p.platform, 'qr')}>
                        扫码登录授权
                      </button>
                    )}
                    <button type="button" class="btn btn-ghost small" disabled={busy || vaultOff}
                            onClick={() => void start(p.platform, 'cookie')}>
                      粘贴 Cookie 授权
                    </button>
                    <button type="button" class="btn btn-ghost small" disabled={busy || !b}
                            onClick={() => void unbind(p)}>
                      解绑
                    </button>
                  </div>
                </li>
              );
            })}
          </ul>

          {session && (
            <div class="panel-card">
              <div class="job-head">
                <strong>{platformName(session.platform)} 授权会话</strong>
                <span class={`tag ${session.status === 'done' ? 'ok' : ''}`}>{session.status}</span>
                <span class="grow" />
                <span class="small muted">{session.session_id}</span>
              </div>
              <p class="small muted">
                {session.method === 'qr'
                  ? `二维码 3 分钟内有效（到 ${fmtTime(session.expires_at)} 失效）。方式：扫码登录。`
                  : `会话 10 分钟内有效，到 ${fmtTime(session.expires_at)} 失效。方式：${
                      SOURCE_TEXT[session.method] ?? session.method}。`}
              </p>

              {session.method === 'qr' && (
                <>
                  <div class="qr-wrap">
                    {session.status === 'pending' && session.qr_image ? (
                      <img class="qr-img" src={session.qr_image} alt="扫码登录二维码" width={192} height={192} />
                    ) : (
                      <span class="small muted">二维码已不可用，点「重新生成二维码」再试。</span>
                    )}
                    <div class="small">
                      <div>{QR_STATE_TEXT[session.qr_state || session.status] || session.status}</div>
                      <div class="muted">
                        手机 B 站 App → 我的 → 扫一扫。扫完在手机上点「确认登录」，这页会自动变成「已绑定」。
                      </div>
                      <div class="muted">二维码由服务器向 B 站申请，登录凭据直接落到服务器，不经过这台浏览器。</div>
                      {session.status !== 'pending' && (
                        <div class="row-actions">
                          <button type="button" class="btn small" disabled={busy || vaultOff}
                                  onClick={() => void start(session.platform, 'qr')}>
                            重新生成二维码
                          </button>
                        </div>
                      )}
                    </div>
                  </div>
                </>
              )}

              <div class="row-actions">
                <button type="button" class="btn small" disabled={busy} onClick={() => void check()}>检查状态</button>
                <button type="button" class="btn btn-ghost small" disabled={busy} onClick={() => void cancel()}>取消会话</button>
              </div>

              {session.method === 'cookie' && (
                <>
                  <label class="field">
                    <span>粘贴 Cookie（只在提交时经过内存，页面不保存）</span>
                    <textarea
                      rows={4}
                      maxLength={16384}
                      spellcheck={false}
                      autocomplete="off"
                      placeholder="SESSDATA=…; bili_jct=…; 或浏览器导出的多行形式"
                      value={cookie}
                      onInput={(e) => setCookie((e.target as HTMLTextAreaElement).value)}
                    />
                  </label>
                  <div class="row-actions">
                    <button type="button" class="btn small" disabled={busy || !cookie.trim()} onClick={() => void submit()}>
                      提交并保存
                    </button>
                    <span class="small muted">提交后这段文本会从页面清空。</span>
                  </div>
                  <p class="small muted">
                    B 站至少要 SESSDATA；抖音至少要 sessionid / sessionid_ss / ttwid 之一。缺了会被服务端拒绝。
                  </p>
                </>
              )}
            </div>
          )}

          {note && <div class="alert info small">{note}</div>}
        </>
      )}
    </>
  );
}
