import { useEffect, useState } from 'preact/hooks';
import { api, canRedeemInvite, canUseConsole, type Device } from '@shared/api';
import { messageFor } from '@shared/errors';
import { formatDateTime } from '@shared/format';
import { normalizeLoginName, passwordProblem } from '@shared/validate';
import { useAsync } from '../hooks';
import { href, navigate } from '../router';
import { useSession } from '../session';
import { Alert, Button, Check, Field, Page, Spinner } from '../ui';

const accountSections = [
  ['devices', '登录的设备'],
  ['change-password', '修改密码'],
  ['delete-account', '注销账号'],
] as const;

export function Account() {
  const s = useSession();
  const [active, setActive] = useState<string>('devices');
  const me = s.state.status === 'authed' ? s.state.me : null;
  useEffect(() => {
    function updateSection() {
      let visible = 'devices';
      for (const [id] of accountSections) {
        const section = document.getElementById(id);
        if (section && section.getBoundingClientRect().top <= 120) visible = id;
      }
      if (window.scrollY > 0 && window.scrollY + window.innerHeight >= document.documentElement.scrollHeight - 2) {
        visible = 'delete-account';
      }
      setActive(visible);
    }
    window.addEventListener('scroll', updateSection, { passive: true });
    return () => window.removeEventListener('scroll', updateSection);
  }, []);
  if (!me) return null;
  return (
    <Page title="账号与安全">
      <div class="account-grid">
        <aside class="card account-sidebar">
          <section class="account-identity">
            <span class="avatar" aria-hidden="true">{[...me.login_name][0]?.toUpperCase()}</span>
            <div class="account-name">
              <strong data-testid="login-name">{me.login_name}</strong>
              <span class="badge" data-testid="tier">{tierLabel(me.tier)}</span>
              {me.tier === 'full' && me.tier_expires_at ? (
                <div class="small muted">有效期至 {formatDateTime(me.tier_expires_at)}</div>
              ) : null}
            </div>
            {canUseConsole(me.tier) ? <a class="btn btn-primary" href={href('/owner/')}>进入管理台</a> : null}
          </section>
          <nav aria-label="账号设置">
            {accountSections.map(([id, label]) => (
              <a key={id} href={`#${id}`} aria-current={active === id ? 'location' : undefined}
                onClick={() => setActive(id)}>{label}</a>
            ))}
          </nav>
        </aside>
        <div class="account-content" onFocusIn={(e) => {
          const section = (e.target as HTMLElement).closest<HTMLElement>('section[id], details[id]');
          if (section) setActive(section.id);
        }}>
          {canRedeemInvite(me.tier, me.tier_expires_at) ? <RedeemInvite onDone={() => void s.refresh()} /> : null}
          <Devices />
          <ChangePassword />
          <DeleteAccount />
        </div>
      </div>
    </Page>
  );
}

function Devices() {
  const s = useSession();
  const list = useAsync<Device[]>(() => api.devices(), []);
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const others = (list.data ?? []).filter((d) => !d.current);

  async function run(key: string, fn: () => Promise<void>) {
    setBusy(key);
    setErr(null);
    setNote(null);
    try {
      await fn();
      list.reload();
    } catch (ex) {
      setErr(s.fail(ex));
    } finally {
      setBusy(null);
    }
  }

  return (
    <section class="card" id="devices">
      <h2>登录的设备</h2>
      <p class="muted">手机最多 5 台，网页最多 3 个。看到不认识的设备，请退出并修改密码。</p>
      {list.loading && !list.data ? <Spinner /> : null}
      {list.error ? <Alert>{s.fail(list.error)}</Alert> : null}
      {list.data ? (
        <ul class="devices">
          {list.data.map((d) => (
            <li key={d.id}>
              <div class="device-name">
                <strong>{d.device || '未命名设备'}</strong>
                {d.current ? <span class="badge">当前设备</span> : null}
                <div class="muted small">
                  {d.channel === 'web' ? '网页' : '手机应用'}{d.app_version ? ` ${d.app_version}` : ''} · 最近使用 {recentDeviceTime(d.last_used_at)}
                </div>
              </div>
              {!d.current ? (
                <Button variant="secondary" busy={busy === d.id} onClick={() => {
                  if (confirm('确定让这台设备退出登录吗？')) void run(d.id, async () => { await api.revokeDevice(d.id); setNote('已退出该设备'); });
                }}>退出</Button>
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}
      {others.length > 0 ? (
        <Button variant="secondary" busy={busy === 'others'} onClick={() => {
          if (confirm(`确定退出其他 ${others.length} 台设备吗？当前设备不受影响。`)) {
            void run('others', async () => { const r = await api.revokeOthers(); setNote(`已退出其他 ${r.revoked} 台设备`); });
          }
        }}>退出其他所有设备</Button>
      ) : null}
      {note ? <Alert kind="ok">{note}</Alert> : null}
      {err ? <Alert>{err}</Alert> : null}
    </section>
  );
}

function ChangePassword() {
  const s = useSession();
  const login = s.state.status === 'authed' ? s.state.me.login_name : '';
  const [oldPw, setOld] = useState('');
  const [pw, setPw] = useState('');
  const [pw2, setPw2] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [ok, setOk] = useState(false);
  const [touched, setTouched] = useState(false);
  const pwErr = touched ? passwordProblem(pw, normalizeLoginName(login)) : null;
  const pw2Err = touched && pw !== pw2 ? '两次输入的密码不一致' : null;

  async function submit(e: Event) {
    e.preventDefault();
    setTouched(true);
    setErr(null);
    setOk(false);
    if (!oldPw) return setErr('请输入当前密码');
    if (passwordProblem(pw, normalizeLoginName(login)) || pw !== pw2) return;
    setBusy(true);
    try {
      await api.changePassword(oldPw, pw);
      setOk(true);
      setOld('');
      setPw('');
      setPw2('');
      setTouched(false);
    } catch (ex) {
      setErr(s.fail(ex));
    } finally {
      setBusy(false);
    }
  }

  return (
    <details class="card account-details" id="change-password">
      <summary>修改密码</summary>
      <form onSubmit={submit} noValidate>
        <p class="muted">修改成功后，其他设备会退出登录，当前设备保持登录。</p>
        <input type="text" name="username" value={login} autoComplete="username" readOnly hidden aria-hidden="true" tabIndex={-1} />
        <Field label="当前密码" type="password" value={oldPw} onInput={setOld} autoComplete="current-password" name="current-password" maxLength={256} />
        <div class="new-password-fields">
        <Field label="新密码" type="password" value={pw} onInput={setPw} autoComplete="new-password" name="new-password" maxLength={128} error={pwErr} hint="8–128 位，不能与登录名相同" />
        <Field label="再次输入新密码" type="password" value={pw2} onInput={setPw2} autoComplete="new-password" name="confirm-password" maxLength={128} error={pw2Err} />
        </div>
        {ok ? <Alert kind="ok">密码已修改，其他设备已退出登录。</Alert> : null}
        {err ? <Alert>{err}</Alert> : null}
        <Button type="submit" busy={busy}>修改密码</Button>
      </form>
    </details>
  );
}

function DeleteAccount() {
  const s = useSession();
  const [pw, setPw] = useState('');
  const [sure, setSure] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  async function submit(e: Event) {
    e.preventDefault();
    setErr(null);
    if (!pw) return setErr('请输入密码确认');
    if (!sure) return setErr('请先勾选确认');
    setBusy(true);
    try {
      const r = await api.deleteAccount(pw);
      s.setPendingRecovery(null);
      s.setFlash({
        kind: 'ok',
        text: `注销申请已提交。账号已停用并退出所有设备；${formatDateTime(r.delete_at)} 之后，账号与反馈内容会被永久删除。冻结期内如需恢复，请联系管理员。`,
      });
      await s.refresh();
      navigate('/login', true);
    } catch (ex) {
      setErr(s.fail(ex));
    } finally {
      setBusy(false);
    }
  }

  return (
    <details class="card account-details danger-zone" id="delete-account">
      <summary>注销账号</summary>
      <form onSubmit={submit} noValidate>
        <p>
          提交后账号立即停用并退出所有设备。<strong>7 天冻结期</strong>结束后，账号、登录设备记录和你提交过的反馈（含图片）会被永久删除，无法恢复。
          冻结期内如需撤销，请联系管理员。你保存在手机里的媒体文件不受影响。
        </p>
        <input type="text" name="username" value={s.state.status === 'authed' ? s.state.me.login_name : ''} autoComplete="username" readOnly hidden aria-hidden="true" tabIndex={-1} />
        <Field label="输入密码确认" type="password" value={pw} onInput={setPw} autoComplete="current-password" name="current-password" maxLength={256} />
        <Check checked={sure} onChange={setSure}>我了解注销后数据将被永久删除</Check>
        {err ? <Alert>{err}</Alert> : null}
        <Button type="submit" variant="danger" busy={busy}>注销账号</Button>
      </form>
    </details>
  );
}

function recentDeviceTime(seconds: number): string {
  const date = new Date(seconds * 1000);
  const today = new Date();
  const yesterday = new Date();
  yesterday.setDate(yesterday.getDate() - 1);
  const day = date.toDateString();
  const label = day === today.toDateString() ? '今天' : day === yesterday.toDateString() ? '昨天'
    : `${date.getMonth() + 1}月${date.getDate()}日`;
  const time = new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
  return `${label} ${time.format(date)}`;
}

function tierLabel(tier: string): string {
  if (tier === 'admin') return '管理员';
  if (tier === 'full') return '完整版';
  return '免费版';
}

/** 邀请码兑换：free 升为完整版 6 个月；有时限的完整版则在原到期日上顺延 6 个月。
 *  永久完整版不显示这个入口（`canRedeemInvite`），服务端也会拒。 */
function RedeemInvite({ onDone }: { onDone: () => void }) {
  const [code, setCode] = useState('');
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null);

  async function submit(e: Event) {
    e.preventDefault();
    if (!code.trim()) return setMsg({ kind: 'err', text: '请输入邀请码' });
    setBusy(true);
    setMsg(null);
    try {
      const r = await api.redeemInvite(code.trim());
      setMsg({
        kind: 'ok',
        text: r.tier_expires_at
          ? `兑换成功，有效期至 ${formatDateTime(r.tier_expires_at)}。手机端请安装完整版应用。`
          : '兑换成功。手机端请安装完整版应用。',
      });
      setCode('');
      onDone();
    } catch (ex) {
      setMsg({ kind: 'err', text: messageFor(ex) });
    } finally {
      setBusy(false);
    }
  }

  return (
    <div class="card">
      <h2>邀请码</h2>
      <p class="muted">
        填写邀请码延长有效期 6 个月。
        功能需要安装完整版应用，免费版应用里没有这些界面。
      </p>
      <form onSubmit={submit} noValidate>
        <Field label="邀请码" value={code} onInput={setCode} autoComplete="off" maxLength={64}
               hint="一次性使用，请连同连字符一起粘贴" />
        {msg ? <Alert kind={msg.kind === 'ok' ? 'ok' : 'error'}>{msg.text}</Alert> : null}
        <Button type="submit" busy={busy}>兑换</Button>
      </form>
    </div>
  );
}
