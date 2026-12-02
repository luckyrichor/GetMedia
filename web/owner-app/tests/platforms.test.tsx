/** 5e：平台授权。 */
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { act } from 'preact/test-utils';
import {
  button, calls, cleanup, click, CONFIG, mount, ownerRoutes, server, text, until,
} from './harness';

const PLATFORMS = {
  json: {
    // 服务端不再下发 hint（App 里不需要说明文字），页面自己决定每张卡下面写什么
    platforms: [
      { platform: 'bilibili', name: '哔哩哔哩', methods: ['qr', 'cookie'], hint: '', oauth: 'unconfigured' },
      { platform: 'douyin', name: '抖音', methods: ['app', 'cookie'], hint: '', oauth: 'unconfigured' },
    ],
    oauth_configured: false,
  },
};

const BINDINGS = {
  json: {
    bindings: [{ platform: 'bilibili', bound_at: 1_800_000_000, source: 'cookie', status: 'active', label: '3 个 Cookie', updated_at: 1_800_000_000 }],
    credentials: [{ platform: 'bilibili', status: 'active', label: '3 个 Cookie', updated_at: 1_800_000_000, decryptable: true }],
  },
};

const SESSION = {
  json: { session_id: 'as_1234567890abcdef', platform: 'bilibili', method: 'cookie', status: 'pending', expires_at: 1_800_000_600 },
};

const QR_SESSION = {
  json: {
    session_id: 'as_qr_1234567890abcdef', platform: 'bilibili', method: 'qr', status: 'pending',
    expires_at: 1_800_000_600, qr_state: 'waiting',
    qr_url: 'https://account.bilibili.com/h5/account-h5/auth/scan-web?qrcode_key=KEY1',
    qr_image: 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUg==',
  },
};

const buttonsWith = (label: string) =>
  Array.from(document.querySelectorAll('button')).filter((x) => x.textContent?.trim() === label);

async function typeCookie(v: string) {
  const ta = document.querySelector('.panel-card textarea') as HTMLTextAreaElement;
  await act(async () => {
    ta.value = v;
    ta.dispatchEvent(new Event('input', { bubbles: true }));
  });
  return ta;
}

beforeEach(() => {
  vi.spyOn(window, 'scrollTo').mockImplementation(() => undefined);
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('平台授权', () => {
  test('显示绑定来源与时间，不露出凭据内部状态与任何 Cookie 内容', async () => {
    server(ownerRoutes({ 'GET /account/platforms': PLATFORMS, 'GET /account/platform-bindings': BINDINGS }));
    mount('/platforms');
    await until(() => text().includes('哔哩哔哩'));

    expect(text()).toContain('已绑定');
    expect(text()).toContain('未绑定');           // 抖音
    expect(text()).toContain('导入 Cookie');      // 绑定来源
    // 抖音那张卡下面只留一句指向 App 的引导（网页端做不到 App 内登录）；
    // 顶部那段「推荐在 App 里授权 + 备用方式 + OAuth 未配置」整块已删除
    expect(text()).toContain('推荐在 App「我的 → 平台授权」里登录抖音进行授权');
    expect(text()).not.toContain('OAuth');
    // 内部状态一律不展示：凭据条数 + active、能否解密、与绑定时间永远相同的「凭据更新时间」
    expect(text()).not.toContain('个 Cookie');
    expect(text()).not.toContain('能否解密');
    expect(text()).not.toContain('凭据更新时间');
    // 卡片右上角只留中文名，不再露出 bilibili / douyin 这种平台 id
    expect(text()).not.toContain('bilibili');
    expect(text()).not.toContain('douyin');
  });

  test('保险箱不可用：警示 + 授权按钮禁用', async () => {
    server(ownerRoutes({
      'GET /v2/config/owner': { json: { ...CONFIG, credential_vault: false } },
      'GET /account/platforms': PLATFORMS,
      'GET /account/platform-bindings': BINDINGS,
    }));
    mount('/platforms');
    await until(() => text().includes('凭据保险箱不可用'));

    expect(text()).toContain('GETMEDIA_CRED_KEY');
    const btn = button('粘贴 Cookie 授权');
    expect(btn.disabled).toBe(true);
  });

  test('导入 Cookie：会话 → 粘贴 → 提交；成功后清空，页面不保留明文', async () => {
    server(ownerRoutes({
      'GET /account/platforms': PLATFORMS,
      'GET /account/platform-bindings': BINDINGS,
      'POST /account/platform-auth/start': SESSION,
      'POST /account/platform-auth/cookie': { json: { platform: 'bilibili', status: 'done' } },
    }));
    vi.stubGlobal('confirm', () => true);
    mount('/platforms');
    await until(() => text().includes('哔哩哔哩'));

    await click(button('粘贴 Cookie 授权'));
    await until(() => text().includes('as_1234567890abcdef'));

    const secret = 'SESSDATA=abc123secret';
    await typeCookie(secret);
    await click(button('提交并保存'));
    await until(() => text().includes('页面不再保留这段文本'));

    const post = calls.find((c) => c.path.endsWith('/platform-auth/cookie'))!;
    expect(post.body).toEqual({ session_id: 'as_1234567890abcdef', cookie: secret });
    // 提交后页面里不再有这段文本
    expect(text()).not.toContain(secret);
    expect(document.querySelector('.panel-card textarea')).toBeNull();
  });

  test('服务端拒绝（缺 SESSDATA）时显示原因，不假装成功', async () => {
    server(ownerRoutes({
      'GET /account/platforms': PLATFORMS,
      'GET /account/platform-bindings': BINDINGS,
      'POST /account/platform-auth/start': SESSION,
      'POST /account/platform-auth/cookie': { status: 400, json: { detail: 'B 站 Cookie 里没有 SESSDATA，请重新登录后再复制', code: 'missing_cookie' } },
    }));
    vi.stubGlobal('confirm', () => true);
    mount('/platforms');
    await until(() => text().includes('哔哩哔哩'));
    await click(button('粘贴 Cookie 授权'));
    await until(() => text().includes('as_1234567890abcdef'));
    await typeCookie('foo=bar');
    await click(button('提交并保存'));
    await until(() => text().includes('没有 SESSDATA'));
    expect(text()).not.toContain('已保存');
  });

  test('解绑要二次确认，确认后刷新状态', async () => {
    let round = 0;
    server(ownerRoutes({
      'GET /account/platforms': PLATFORMS,
      'GET /account/platform-bindings': () => (round++ === 0 ? BINDINGS
        : { json: { bindings: [], credentials: [] } }),
      'POST /account/platform-bindings/bilibili/unbind': { json: { platform: 'bilibili', unbound: true } },
    }));
    mount('/platforms');
    await until(() => text().includes('哔哩哔哩'));

    vi.stubGlobal('confirm', () => false);
    await click(button('解绑'));
    expect(calls.some((c) => c.path.endsWith('/unbind'))).toBe(false);

    vi.stubGlobal('confirm', () => true);
    await click(button('解绑'));
    await until(() => text().includes('已解绑'));
    expect(calls.some((c) => c.path === '/account/platform-bindings/bilibili/unbind')).toBe(true);
    expect(text()).not.toContain('3 个 Cookie');
  });

  test('扫码按钮只出现在真的支持扫码的平台（抖音没有）', async () => {
    server(ownerRoutes({ 'GET /account/platforms': PLATFORMS, 'GET /account/platform-bindings': BINDINGS }));
    mount('/platforms');
    await until(() => text().includes('抖音'));
    // 两个平台各一组按钮，但只有 B 站那组里有「扫码登录授权」
    expect(buttonsWith('扫码登录授权')).toHaveLength(1);
    expect(buttonsWith('粘贴 Cookie 授权')).toHaveLength(2);
  });

  test('扫码：显示二维码，轮询到确认后绑定来源变成「扫码登录」', async () => {
    let round = 0;
    server(ownerRoutes({
      'GET /account/platforms': PLATFORMS,
      // 第一次是「没绑定」，扫码成功后重新拉，变成 source=qr
      'GET /account/platform-bindings': () => (round++ === 0
        ? { json: { bindings: [], credentials: [] } }
        : { json: {
            bindings: [{ platform: 'bilibili', bound_at: 1_800_000_100, source: 'qr', status: 'active', label: '5 个 Cookie', updated_at: 1_800_000_100 }],
            credentials: [{ platform: 'bilibili', status: 'active', label: '5 个 Cookie', updated_at: 1_800_000_100, decryptable: true }],
          } }),
      'POST /account/platform-auth/start': QR_SESSION,
      'POST /account/platform-auth/qr/poll': {
        json: { session_id: 'as_qr_1234567890abcdef', platform: 'bilibili', method: 'qr',
                status: 'done', qr_state: 'done', bound: true, cookie_count: 5 },
      },
    }));
    mount('/platforms');
    await until(() => text().includes('哔哩哔哩'));

    await click(button('扫码登录授权'));
    await until(() => text().includes('等待扫码'));
    const img = document.querySelector('.qr-img') as HTMLImageElement;
    expect(img).not.toBeNull();
    expect(img.getAttribute('src')).toContain('data:image/png;base64,');
    expect(text()).toContain('扫一扫');

    await click(button('检查状态'));
    await until(() => text().includes('授权完成'));
    expect(calls.some((c) => c.path === '/account/platform-auth/qr/poll')).toBe(true);
    expect(text()).toContain('扫码登录');       // 绑定来源
    expect(text()).toContain('已绑定');
  });

  test('扫码：二维码失效就如实说失效，并给「重新生成」', async () => {
    server(ownerRoutes({
      'GET /account/platforms': PLATFORMS,
      'GET /account/platform-bindings': { json: { bindings: [], credentials: [] } },
      'POST /account/platform-auth/start': QR_SESSION,
      'POST /account/platform-auth/qr/poll': {
        json: { session_id: 'as_qr_1234567890abcdef', platform: 'bilibili', method: 'qr',
                status: 'expired', qr_state: 'expired' },
      },
    }));
    mount('/platforms');
    await until(() => text().includes('哔哩哔哩'));
    await click(button('扫码登录授权'));
    await until(() => text().includes('等待扫码'));
    await click(button('检查状态'));
    await until(() => text().includes('二维码已失效'));
    expect(buttonsWith('重新生成二维码')).toHaveLength(1);
    // 失效后二维码图不再展示（避免又去扫一张死码）
    expect(document.querySelector('.qr-img')).toBeNull();
  });

  test('扫码：平台没交回凭据时说明这次作废，不假装还在等', async () => {
    server(ownerRoutes({
      'GET /account/platforms': PLATFORMS,
      'GET /account/platform-bindings': { json: { bindings: [], credentials: [] } },
      'POST /account/platform-auth/start': QR_SESSION,
      'POST /account/platform-auth/qr/poll': {
        status: 502,
        json: { detail: '扫码成功了，但平台没把登录凭据交回来（这次作废），请重新生成二维码再扫一次', code: 'qr_no_cookie' },
      },
    }));
    mount('/platforms');
    await until(() => text().includes('哔哩哔哩'));
    await click(button('扫码登录授权'));
    await until(() => text().includes('等待扫码'));
    await click(button('检查状态'));
    await until(() => text().includes('没把登录凭据交回来'));
    expect(text()).not.toContain('授权完成');
  });

  test('扫码：自动轮询失败时写在提示行里，不静默', async () => {
    server(ownerRoutes({
      'GET /account/platforms': PLATFORMS,
      'GET /account/platform-bindings': { json: { bindings: [], credentials: [] } },
      'POST /account/platform-auth/start': QR_SESSION,
      'POST /account/platform-auth/qr/poll': {
        status: 502, json: { detail: '查询扫码状态失败，请稍后再试', code: 'qr_poll_failed' },
      },
    }));
    mount('/platforms');
    await until(() => text().includes('哔哩哔哩'));
    await click(button('扫码登录授权'));
    await until(() => text().includes('等待扫码'));
    // 不点「检查状态」，等自动轮询（3 秒一次）
    await until(() => text().includes('查询扫码状态失败，正在重试'), 6000);
  });
});
