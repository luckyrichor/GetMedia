/** 概览页的 5 项运行上限：只有 admin 且 login_name=luckyrichor 能改，改完直接落到服务器。 */
import { act } from 'preact/test-utils';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import {
  ADMIN_ME, button, callKeys, calls, cleanup, click, mount, ownerRoutes, server, text, until,
} from './harness';

const GB = 1024 ** 3;

const LIMITS = {
  values: {
    cache_ttl_seconds: 86400,
    cache_quota_bytes: 5 * GB,
    archive_quota_bytes: 20 * GB,
    creator_max_items: 200,
    creator_max_start: 60,
  },
  ranges: {
    cache_ttl_seconds: { min: 3600, max: 30 * 86400, hint: '1 小时到 30 天' },
    cache_quota_bytes: { min: 0, max: 50 * GB, hint: '0 到 50 GB' },
    archive_quota_bytes: { min: 0, max: 50 * GB, hint: '0 到 50 GB' },
    creator_max_items: { min: 1, max: 200, hint: '1 到 200 条' },
    creator_max_start: { min: 1, max: 2000, hint: '1 到 2000 条' },
  },
  overrides: [],
};

const luckyRoutes = (extra: Parameters<typeof ownerRoutes>[0] = {}) =>
  ownerRoutes({ 'GET /account/me': { json: ADMIN_ME }, 'GET /v2/admin/limits': { json: LIMITS }, ...extra });

/** 卡片里那个「修改」：按卡片标题找，避免 5 个同名按钮分不清。 */
function editButton(label: string): HTMLButtonElement {
  const card = Array.from(document.querySelectorAll('.metric'))
    .find((m) => m.textContent?.includes(label));
  if (!card) throw new Error(`找不到卡片：${label}`);
  const btn = card.querySelector('button');
  if (!btn) throw new Error(`卡片没有「修改」：${label}`);
  return btn as HTMLButtonElement;
}

async function typeInto(el: HTMLInputElement, value: string) {
  await act(async () => {
    el.value = value;
    el.dispatchEvent(new Event('input', { bubbles: true }));
  });
}

beforeEach(() => {
  vi.spyOn(window, 'scrollTo').mockImplementation(() => undefined);
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('概览：可改的运行上限', () => {
  test('普通完整版账号：五张卡只读，也不会去读可改范围', async () => {
    server(ownerRoutes());
    mount();
    await until(() => text().includes('概览'));
    expect(document.querySelectorAll('.metric')).toHaveLength(5);
    expect(document.querySelector('.metric button')).toBeNull();
    expect(callKeys().some((k) => k.includes('/v2/admin/limits'))).toBe(false);
  });

  test('其他管理员（登录名不是 luckyrichor）同样只读', async () => {
    server(ownerRoutes({
      'GET /account/me': { json: { ...ADMIN_ME, login_name: 'another_admin' } },
    }));
    mount();
    await until(() => text().includes('概览'));
    expect(document.querySelector('.metric button')).toBeNull();
    expect(callKeys().some((k) => k.includes('/v2/admin/limits'))).toBe(false);
  });

  test('luckyrichor：五张卡都有「修改」，改完发 PUT 并就地刷新', async () => {
    const after = { ...LIMITS, values: { ...LIMITS.values, cache_quota_bytes: 2 * GB }, overrides: ['cache_quota_bytes'] };
    server(luckyRoutes({ 'PUT /v2/admin/limits': { json: after } }));
    mount();
    await until(() => document.querySelectorAll('.metric button').length === 5);

    await click(editButton('媒体缓存上限'));
    await until(() => !!document.querySelector('.modal'));
    const input = document.querySelector('.modal input[type="number"]') as HTMLInputElement;
    expect(input.value).toBe('5');
    await typeInto(input, '2');
    await click(button('保存'));

    await until(() => !document.querySelector('.modal'));
    const put = calls.find((c) => c.method === 'PUT');
    expect(put?.path).toBe('/v2/admin/limits');
    // 只提交改的那一项（服务端是部分更新），字节口径由前端换算
    expect(put?.body).toEqual({ cache_quota_bytes: 2 * GB });
    await until(() => text().includes('2 GB'));
    expect(text()).toContain('已保存，服务器已同步');
  });

  test('缓存时间可以按天或按小时填，提交的是秒', async () => {
    const after = { ...LIMITS, values: { ...LIMITS.values, cache_ttl_seconds: 12 * 3600 }, overrides: ['cache_ttl_seconds'] };
    server(luckyRoutes({ 'PUT /v2/admin/limits': { json: after } }));
    mount();
    await until(() => document.querySelectorAll('.metric button').length === 5);

    await click(editButton('媒体缓存时间'));
    await until(() => !!document.querySelector('.modal'));
    // 打开时按当前值选中「天」，切成「小时」后填 12
    await click(document.querySelector('.modal button[aria-label="时间单位"]') as HTMLElement);
    const opt = Array.from(document.querySelectorAll('[role="option"]'))
      .find((o) => o.textContent?.trim() === '小时');
    if (!opt) throw new Error('找不到「小时」选项');
    await click(opt);
    await typeInto(document.querySelector('.modal input[type="number"]') as HTMLInputElement, '12');
    await click(button('保存'));

    await until(() => !document.querySelector('.modal'));
    expect(calls.find((c) => c.method === 'PUT')?.body).toEqual({ cache_ttl_seconds: 12 * 3600 });
    await until(() => text().includes('12 小时'));
  });

  test('弹窗只有右上角的叉、底部取消与 Esc 能关，点遮罩不关', async () => {
    server(luckyRoutes());
    mount();
    await until(() => document.querySelectorAll('.metric button').length === 5);

    await click(editButton('媒体缓存上限'));
    await until(() => !!document.querySelector('.modal'));

    // 1) 点遮罩：不动（改到一半误点不该把值丢掉）
    await click(document.querySelector('.modal-mask') as HTMLElement);
    expect(document.querySelector('.modal')).not.toBeNull();

    // 2) 右上角的叉
    const x = document.querySelector('.modal .modal-x');
    expect(x?.getAttribute('aria-label')).toBe('关闭');
    await click(x as HTMLElement);
    await until(() => !document.querySelector('.modal'));

    // 3) Esc 也能关（对应手机端的返回键）
    await click(editButton('媒体缓存上限'));
    await until(() => !!document.querySelector('.modal'));
    await act(async () => {
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
    });
    await until(() => !document.querySelector('.modal'));

    // 全程没有发出任何写请求
    expect(calls.some((c) => c.method === 'PUT')).toBe(false);
  });

  test('越界时本地就拦住，不发请求', async () => {
    server(luckyRoutes());
    mount();
    await until(() => document.querySelectorAll('.metric button').length === 5);

    await click(editButton('媒体存储上限'));
    await until(() => !!document.querySelector('.modal'));
    await typeInto(document.querySelector('.modal input[type="number"]') as HTMLInputElement, '80');
    await click(button('保存'));

    await until(() => text().includes('只能在 0 到 50 GB之间'));
    expect(calls.some((c) => c.method === 'PUT')).toBe(false);
    expect(document.querySelector('.modal')).not.toBeNull();
  });

  test('「条」类上限只收整数：填 2.5 就拦住，不会悄悄存成 3', async () => {
    server(luckyRoutes());
    mount();
    await until(() => document.querySelectorAll('.metric button').length === 5);

    await click(editButton('最近 N 条上限'));
    await until(() => !!document.querySelector('.modal'));
    await typeInto(document.querySelector('.modal input[type="number"]') as HTMLInputElement, '2.5');
    await click(button('保存'));

    // `storageOf` 里对 count 是 Math.round：不拦的话 2.5 会静默变成 3
    await until(() => text().includes('要填整数条'));
    expect(calls.some((c) => c.method === 'PUT')).toBe(false);
    expect(document.querySelector('.modal')).not.toBeNull();

    // 整数照常放行
    await typeInto(document.querySelector('.modal input[type="number"]') as HTMLInputElement, '3');
    await click(button('保存'));
    await until(() => calls.some((c) => c.method === 'PUT'));
    expect(calls.find((c) => c.method === 'PUT')?.body).toEqual({ creator_max_items: 3 });
  });

  test('时长上限可以填小数：1.5 天照常提交成 129600 秒', async () => {
    server(luckyRoutes({
      'PUT /v2/admin/limits': {
        json: { ...LIMITS, values: { ...LIMITS.values, cache_ttl_seconds: 129600 }, overrides: ['cache_ttl_seconds'] },
      },
    }));
    mount();
    await until(() => document.querySelectorAll('.metric button').length === 5);

    await click(editButton('媒体缓存时间'));
    await until(() => !!document.querySelector('.modal'));
    // 默认按「天」填，1.5 天是合理的时长
    await typeInto(document.querySelector('.modal input[type="number"]') as HTMLInputElement, '1.5');
    await click(button('保存'));
    await until(() => calls.some((c) => c.method === 'PUT'));
    expect(calls.find((c) => c.method === 'PUT')?.body).toEqual({ cache_ttl_seconds: 129600 });
  });

  test('读不到可改范围时退回只读并说明原因', async () => {
    server(ownerRoutes({
      'GET /account/me': { json: ADMIN_ME },
      'GET /v2/admin/limits': { status: 500, json: { detail: '服务器出错了', code: 'internal' } },
    }));
    mount();
    await until(() => text().includes('读不到可改范围'));
    expect(document.querySelector('.metric button')).toBeNull();
    // 数值仍然按 /v2/config/owner 展示，页面没有塌
    expect(text()).toContain('5 GB');
  });
});
