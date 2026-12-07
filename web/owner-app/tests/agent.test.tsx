/** 5d：提取 Agent。
 *
 * 这一版把页面重排成「标题行 + 引擎条 + 两栏」，所以断言以结构为主：
 * 弹窗是不是页面内的 `role="dialog"`、遮罩点不点得关、密钥按钮和模型下拉是否同步。
 */
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { act } from 'preact/test-utils';
import {
  button, calls, choose, cleanup, click, mount, ownerRoutes, server, text, until,
} from './harness';

const STATUS = 'GET /v2/agent/status';
const CONVS = 'GET /v2/agent/conversations';

const PROVIDERS = [
  { id: 'openai', label: 'OpenAI', base_url: 'https://api.openai.com/v1', hint: '' },
  { id: 'deepseek', label: 'DeepSeek', base_url: 'https://api.deepseek.com/v1', hint: '' },
  { id: 'custom', label: '自定义（OpenAI 兼容）', base_url: '', hint: '' },
];

/** 服务端没配密钥、也没自带密钥时的默认状态。 */
function statusOf(over: Record<string, unknown> = {}) {
  return {
    engine: 'rules', models: [], server_ready: false, calls_today: 3, daily_cap: 200,
    vault_ready: true, tier: 'full',
    limit: { unlimited: false, cap: 200, used: 3, reason: 'tier' },
    selection: { source: 'server', key_id: null, model: '' },
    keys: [], providers: PROVIDERS, can_edit_cap: false,
    ...over,
  };
}

const KEY_A = {
  id: 7, provider: 'openai', base_url: 'https://api.openai.com/v1', label: '',
  key_hint: 'sk-t…1234', models: ['gpt-4o-mini'], created_at: 1_800_000_000, updated_at: 1_800_000_000,
  last_used_at: null, last_error: '',
};
const KEY_B = {
  ...KEY_A, id: 8, provider: 'deepseek', base_url: 'https://api.deepseek.com/v1',
  label: '自己的 DeepSeek', key_hint: 'sk-d…9999', models: ['deepseek-flash', 'deepseek-v4-pro'],
};

const CONV = { id: 'c_1', title: '最近 20 条', created_at: 1_800_000_000, updated_at: 1_800_000_100 };

function detail(over: Record<string, unknown> = {}) {
  return {
    ...CONV,
    messages: [
      { id: 1, role: 'user', content: '把最近 20 条里时长超过 10 分钟的发我', meta: {}, created_at: 1_800_000_000 },
      { id: 2, role: 'assistant', content: '好，我记下了这条偏好。', meta: { engine: 'rules', action_id: 'a_1' }, created_at: 1_800_000_001 },
    ],
    actions: [{
      id: 'a_1', conversation_id: 'c_1', kind: 'extract', platform: 'bilibili',
      input_url: 'https://www.bilibili.com/video/BV1xx411c7mD', status: 'pending',
      mode: null, result: null, created_at: 1_800_000_001, claimed_at: null, finished_at: null,
    }],
    ...over,
  };
}

beforeEach(() => {
  vi.spyOn(window, 'scrollTo').mockImplementation(() => undefined);
  if (!Element.prototype.scrollIntoView) Element.prototype.scrollIntoView = () => undefined;
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

/** 引擎条左边那个「密钥」按钮（文案不是固定值，按类名找）。 */
const keyBtn = () => document.querySelector('.agent-bar-key') as HTMLButtonElement;
const dialog = () => document.querySelector('[role="dialog"]');
/** 叠着两层弹窗时（我的密钥 + 删除确认），最上面那层才是要断言的。 */
const topDialog = () => {
  const all = document.querySelectorAll('[role="dialog"]');
  return all[all.length - 1] ?? null;
};

describe('提取 Agent', () => {
  test('标题行与引擎条：引擎标签、今日用量、密钥来源、添加按钮都在', async () => {
    server(ownerRoutes({
      [STATUS]: { json: statusOf({ engine: 'model', server_ready: true, models: ['deepseek-flash'] }) },
      [CONVS]: { json: { conversations: [] } },
    }));
    mount('/agent');
    await until(() => document.querySelector('.agent-bar') !== null);

    expect(document.querySelector('.agent-head h1')?.textContent).toBe('Agent');
    expect(text()).toContain('模型');           // 应答引擎小标签
    expect(text()).toContain('今日 3 / 200');
    expect(keyBtn().textContent).toContain('服务器默认');
    expect(text()).toContain('添加 API Key');
    // 4 张统计大卡片已经并进标题行 / 引擎条
    expect(document.querySelector('.cards')).toBeNull();
    // 偏好记忆整块撤掉，也不再请求 /v2/memories
    expect(text()).not.toContain('偏好记忆');
    expect(text()).not.toContain('还没有记忆');
    expect(calls.some((c) => c.path.includes('/memories'))).toBe(false);
  });

  test('模型下拉：列官方名称，选中后提交 API 模型名', async () => {
    server(ownerRoutes({
      [STATUS]: { json: statusOf({
        engine: 'model', server_ready: true, models: ['deepseek-flash', 'deepseek-v4-pro'],
        selection: { source: 'server', key_id: null, model: 'deepseek-flash' },
      }) },
      [CONVS]: { json: { conversations: [] } },
      'PUT /v2/agent/model': { json: { selection: { source: 'server', key_id: null, model: 'deepseek-v4-pro' } } },
    }));
    mount('/agent');
    await until(() => document.querySelector('button[aria-label="切换模型"]') !== null);

    // 页面写官方名称，不写 API 模型名
    expect(text()).toContain('DeepSeek-V4.1-Flash');
    await click(document.querySelector('button[aria-label="切换模型"]')!);
    const opts = Array.from(document.querySelectorAll('[role="option"]')).map((li) => li.textContent?.trim());
    expect(opts).toEqual(['DeepSeek-V4.1-Flash', 'DeepSeek-V4-Pro']);

    await click(Array.from(document.querySelectorAll('[role="option"]'))
      .find((li) => li.textContent?.includes('V4-Pro'))!);
    await until(() => calls.some((c) => c.path === '/v2/agent/model'));
    expect(calls.find((c) => c.path === '/v2/agent/model')!.body)
      .toEqual({ source: 'server', model: 'deepseek-v4-pro' });
  });

  test('当前密钥没有模型：下拉占位「暂无模型」，点开只有「去刷新模型」，点它打开我的密钥', async () => {
    server(ownerRoutes({
      [STATUS]: { json: statusOf({
        engine: 'model', keys: [{ ...KEY_A, models: [] }], selection: { source: 'own', key_id: 7, model: '' },
        limit: { unlimited: true, cap: 0, used: 0, reason: 'own_key' },
      }) },
      [CONVS]: { json: { conversations: [] } },
    }));
    mount('/agent');
    await until(() => document.querySelector('button[aria-label="切换模型"]') !== null);

    const trigger = document.querySelector('button[aria-label="切换模型"]') as HTMLButtonElement;
    expect(trigger.textContent).toContain('暂无模型');
    await click(trigger);
    expect(Array.from(document.querySelectorAll('[role="option"]')).map((o) => o.textContent?.trim()))
      .toEqual(['去刷新模型']);
    await click(document.querySelector('[role="option"]')!);
    await until(() => dialog() !== null);
    expect(dialog()!.textContent).toContain('服务器默认密钥');
  });

  test('我的密钥：服务器默认项在第一位，用户密钥带掩码与模型数', async () => {
    server(ownerRoutes({
      [STATUS]: { json: statusOf({
        engine: 'model', server_ready: true, models: ['deepseek-flash'],
        keys: [KEY_A, KEY_B], selection: { source: 'own', key_id: 8, model: 'deepseek-flash' },
        limit: { unlimited: true, cap: 0, used: 0, reason: 'own_key' },
      }) },
      [CONVS]: { json: { conversations: [] } },
    }));
    mount('/agent');
    await until(() => keyBtn() !== null);
    expect(keyBtn().textContent).toContain('自己的 DeepSeek');   // 有备注用备注

    await click(keyBtn());
    await until(() => dialog() !== null);
    const body = dialog()!.textContent ?? '';
    expect(body).toContain('服务器默认密钥');
    expect(body).toContain('内置');
    expect(body).toContain('sk-t…1234');
    expect(body).toContain('自己的 DeepSeek');
    expect(body).toContain('模型（2）：DeepSeek-V4.1-Flash、DeepSeek-V4-Pro');
    // 正在用的那一项标「使用中」
    expect(body).toContain('使用中');
  });

  test('我的密钥：点「使用」弹窗不关，密钥按钮与模型下拉同步更新', async () => {
    // statusOf 的返回是字面量类型（key_id: null），这里换成可变的那份好跟着 PUT 更新
    type Status = Omit<ReturnType<typeof statusOf>, 'selection'> & {
      selection: { source: string; key_id: number | null; model: string };
    };
    let st = statusOf({
      engine: 'model', server_ready: true, models: ['deepseek-flash'],
      keys: [KEY_A, KEY_B], selection: { source: 'own', key_id: 7, model: 'gpt-4o-mini' },
      limit: { unlimited: true, cap: 0, used: 0, reason: 'own_key' },
    }) as Status;
    server(ownerRoutes({
      [STATUS]: () => ({ json: st }),
      [CONVS]: { json: { conversations: [] } },
      'PUT /v2/agent/model': () => {
        const body = calls.at(-1)!.body as
          { source: 'server' | 'own'; key_id?: number | null; model: string };
        st = { ...st, selection: { source: body.source, key_id: body.key_id ?? null, model: body.model } };
        return { json: { selection: st.selection } };
      },
    }));
    mount('/agent');
    await until(() => keyBtn() !== null);
    expect(keyBtn().textContent).toContain('OpenAI · sk-t…1234');

    await click(keyBtn());
    await until(() => dialog() !== null);

    // 切到 KEY_B
    const cardB = Array.from(document.querySelectorAll('.agent-key-card'))
      .find((c) => c.textContent?.includes('自己的 DeepSeek'))!;
    await click(Array.from(cardB.querySelectorAll('button')).find((b) => b.textContent?.trim() === '使用')!);
    await until(() => (keyBtn().textContent ?? '').includes('自己的 DeepSeek'));

    expect(calls.find((c) => c.path === '/v2/agent/model')!.body)
      .toEqual({ source: 'own', key_id: 8, model: 'deepseek-flash' });
    // 弹窗仍然开着，那一项变成「使用中」
    expect(dialog()).not.toBeNull();
    expect(cardB.textContent).toContain('使用中');
    // 模型下拉跟着换成这把密钥的模型
    expect((document.querySelector('button[aria-label="切换模型"]') as HTMLButtonElement).textContent)
      .toContain('DeepSeek-V4.1-Flash');

    // 再切回服务器默认
    const serverCard = document.querySelector('.agent-key-card')!;
    await click(Array.from(serverCard.querySelectorAll('button')).find((b) => b.textContent?.trim() === '使用')!);
    await until(() => (keyBtn().textContent ?? '').includes('服务器默认'));
    expect(calls.filter((c) => c.path === '/v2/agent/model').at(-1)!.body)
      .toEqual({ source: 'server', model: 'deepseek-flash' });
  });

  test('添加 API Key：只负责添加，不列已保存的密钥；保存后关闭并提示', async () => {
    server(ownerRoutes({
      [STATUS]: { json: statusOf({ keys: [KEY_A], selection: { source: 'own', key_id: 7, model: 'gpt-4o-mini' } }) },
      [CONVS]: { json: { conversations: [] } },
      'POST /v2/agent/keys': { status: 201, json: { key: KEY_B, warning: '' } },
    }));
    mount('/agent');
    await until(() => text().includes('添加 API Key'));

    await click(button('添加 API Key'));
    await until(() => dialog() !== null);
    const body = dialog()!.textContent ?? '';
    expect(body).toContain('接口地址');
    expect(body).toContain('只支持 OpenAI 兼容接口');
    // 只用来添加：不出现已保存的密钥，也没有「添加新的密钥」小标题
    expect(body).not.toContain('sk-t…1234');
    expect(body).not.toContain('已保存的密钥');
    expect(body).not.toContain('添加新的密钥');

    const pw = document.querySelector('.agent-key-input input') as HTMLInputElement;
    expect(pw.type).toBe('password');
    // 眼睛按钮能切换明文
    await click(document.querySelector('.agent-key-eye')!);
    expect((document.querySelector('.agent-key-input input') as HTMLInputElement).type).toBe('text');

    await act(async () => {
      pw.value = 'sk-test-abcdefgh1234';
      pw.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await click(button('保存密钥'));
    await until(() => calls.some((c) => c.method === 'POST' && c.path === '/v2/agent/keys'));

    expect(calls.find((c) => c.path === '/v2/agent/keys')!.body).toMatchObject({
      provider: 'openai', base_url: 'https://api.openai.com/v1', api_key: 'sk-test-abcdefgh1234',
    });
    await until(() => dialog() === null);
    await until(() => text().includes('已保存'));
  });

  test('删除会话：走页面内确认框，不调原生 confirm，点遮罩不关、点 ✕ 才关', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(true);
    server(ownerRoutes({
      [STATUS]: { json: statusOf() },
      [CONVS]: { json: { conversations: [CONV] } },
      'DELETE /v2/agent/conversations/c_1': {},
    }));
    mount('/agent');
    await until(() => document.querySelector('.agent-conv-del') !== null);

    const del = document.querySelector('.agent-conv-del[aria-label^="删除会话"]') as HTMLButtonElement;
    expect(del.getAttribute('aria-label')).toBe('删除会话「最近 20 条」');
    await click(del);

    await until(() => dialog() !== null);
    expect(dialog()!.textContent).toContain('删除会话「最近 20 条」？消息会一起删掉。');
    expect(confirmSpy).not.toHaveBeenCalled();

    // 点遮罩：不关
    await click(document.querySelector('.modal-mask')!);
    expect(dialog()).not.toBeNull();

    // 右上角的 ✕ 才关
    await click(document.querySelector('.modal-x')!);
    expect(dialog()).toBeNull();
    expect(calls.some((c) => c.method === 'DELETE')).toBe(false);

    // 再开一次，走确认键
    await click(del);
    await until(() => dialog() !== null);
    await click(button('删除'));
    await until(() => calls.some((c) => c.method === 'DELETE'));
    expect(calls.find((c) => c.method === 'DELETE')!.path).toBe('/v2/agent/conversations/c_1');
  });

  test('删除密钥：确认框说明后果，确认后才发 DELETE', async () => {
    server(ownerRoutes({
      [STATUS]: { json: statusOf({
        engine: 'model', keys: [KEY_B], selection: { source: 'own', key_id: 8, model: 'deepseek-flash' },
      }) },
      [CONVS]: { json: { conversations: [] } },
      'DELETE /v2/agent/keys/8': {},
    }));
    mount('/agent');
    await until(() => keyBtn() !== null);
    await click(keyBtn());
    await until(() => dialog() !== null);

    await click(button('删除'));
    await until(() => (topDialog()?.textContent ?? '').includes('删除密钥'));
    expect(topDialog()!.textContent).toContain('删掉后这条路上的模型就不能用了');

    await click(Array.from(topDialog()!.querySelectorAll('button'))
      .find((b) => b.textContent?.trim() === '删除')!);
    await until(() => calls.some((c) => c.method === 'DELETE'));
    expect(calls.find((c) => c.method === 'DELETE')!.path).toBe('/v2/agent/keys/8');
  });

  test('输入区：textarea 与发送按钮在同一个圆角容器里，空内容时发送禁用', async () => {
    server(ownerRoutes({
      [STATUS]: { json: statusOf() },
      [CONVS]: { json: { conversations: [] } },
    }));
    mount('/agent');
    await until(() => document.querySelector('.agent-composer') !== null);

    const composer = document.querySelector('.agent-composer')!;
    const area = composer.querySelector('textarea') as HTMLTextAreaElement;
    const send = composer.querySelector('button.agent-send') as HTMLButtonElement;
    expect(area).not.toBeNull();
    expect(send).not.toBeNull();
    expect(area.getAttribute('rows')).toBe('2');
    expect(area.getAttribute('rows')).toBe('2');
    expect(area.getAttribute('maxlength')).toBe('4000');
    expect(send.disabled).toBe(true);
    expect(area.getAttribute('placeholder')).toBe('说一句你要什么…');
    // 占位里不再劝「不要粘贴 Cookie 或令牌」
    expect(area.getAttribute('placeholder')).not.toContain('Cookie');
    expect(area.getAttribute('title')).toContain('Enter 发送');
    expect(area.getAttribute('title')).toContain('换行');
  });

  test('快捷键：Enter 直接发送，⌘ / Ctrl + Enter 只换行不发', async () => {
    server(ownerRoutes({
      [STATUS]: { json: statusOf() },
      [CONVS]: { json: { conversations: [CONV] } },
      'GET /v2/agent/conversations/c_1': { json: detail() },
      'POST /v2/agent/chat': {
        json: {
          conversation_id: 'c_1', reply: '收到', created_at: 1_800_000_002,
          engine: 'rules', model: null, reason: null, action: null,
        },
      },
    }));
    mount('/agent');
    await until(() => document.querySelector('.agent-conv-main') !== null);
    await click(document.querySelector('.agent-conv-main')!);
    await until(() => document.querySelector('.agent-composer textarea') !== null);

    const box = document.querySelector('.agent-composer textarea') as HTMLTextAreaElement;
    const key = (init: KeyboardEventInit) => act(async () => {
      box.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true, ...init }));
    });

    // 先填一句话
    await act(async () => {
      box.value = '第一行';
      box.dispatchEvent(new Event('input', { bubbles: true }));
    });

    // ⌘ / Ctrl + 回车：只换行，不发请求。
    // 浏览器不会替我们插（Chromium 把 ⌘+Enter 吞了），页面自己插，所以这里能直接看到 \n
    await key({ metaKey: true });
    expect(box.value).toBe('第一行\n');
    await key({ ctrlKey: true });
    expect(box.value).toBe('第一行\n\n');
    expect(calls.some((c) => c.path === '/v2/agent/chat')).toBe(false);

    // 纯回车：发送
    await key({});
    await until(() => calls.some((c) => c.path === '/v2/agent/chat'));
    expect(calls.find((c) => c.path === '/v2/agent/chat')!.body)
      .toEqual({ message: '第一行', conversation_id: 'c_1' });
  });

  test('额度显示：管理员看到的是「完整版每日 N 次」这个参数，不是自己的用量', async () => {
    server(ownerRoutes({
      [STATUS]: {
        json: statusOf({
          tier: 'admin', can_edit_cap: true, calls_today: 2, daily_cap: 50,
          limit: { unlimited: true, cap: 0, used: 2, reason: 'admin' },
        }),
      },
      [CONVS]: { json: { conversations: [] } },
    }));
    mount('/agent');
    await until(() => document.querySelector('.agent-cap') !== null);

    const cap = document.querySelector('.agent-cap')!;
    expect(cap.textContent).toBe('完整版每日 50 次');
    // 管理员不限次：既不说「今日用了几次」，也不出现「x / y」的配额感
    expect(cap.textContent).not.toContain('今日');
    expect(cap.textContent).not.toContain('/');
    expect(cap.textContent).not.toContain('不限次');
  });

  test('额度显示：完整版按每日上限显示「x / y」，自有密钥说不计次', async () => {
    server(ownerRoutes({
      [STATUS]: {
        json: statusOf({
          tier: 'full', calls_today: 12, daily_cap: 50,
          limit: { unlimited: false, cap: 50, used: 12, reason: 'tier' },
        }),
      },
      [CONVS]: { json: { conversations: [] } },
    }));
    mount('/agent');
    await until(() => document.querySelector('.agent-cap') !== null);
    expect(document.querySelector('.agent-cap')!.textContent).toBe('今日 12 / 50');

    cleanup();
    server(ownerRoutes({
      [STATUS]: {
        json: statusOf({
          tier: 'full', calls_today: 0, daily_cap: 50,
          limit: { unlimited: true, cap: 0, used: 0, reason: 'own_key' },
        }),
      },
      [CONVS]: { json: { conversations: [] } },
    }));
    mount('/agent');
    await until(() => document.querySelector('.agent-cap') !== null);
    expect(document.querySelector('.agent-cap')!.textContent).toBe('自有密钥 · 不计次');
  });

  test('空会话：三条示例，点一下只填进输入框，不自动发送', async () => {
    server(ownerRoutes({
      [STATUS]: { json: statusOf() },
      [CONVS]: { json: { conversations: [] } },
    }));
    mount('/agent');
    await until(() => document.querySelectorAll('.agent-example').length > 0);

    const examples = Array.from(document.querySelectorAll('.agent-example')) as HTMLButtonElement[];
    expect(examples.length).toBe(3);
    for (const e of examples) expect((e.textContent ?? '').length).toBeLessThanOrEqual(20);

    await click(examples[0]!);
    const area = document.querySelector('.agent-composer textarea') as HTMLTextAreaElement;
    expect(area.value).toBe(examples[0]!.textContent);
    expect(calls.some((c) => c.path === '/v2/agent/chat')).toBe(false);
    // 有内容之后发送键可用了
    expect((document.querySelector('.agent-send') as HTMLButtonElement).disabled).toBe(false);
  });

  test('发消息：带上会话号，回来后消息与折叠的动作都在', async () => {
    server(ownerRoutes({
      [STATUS]: { json: statusOf() },
      [CONVS]: { json: { conversations: [CONV] } },
      'GET /v2/agent/conversations/c_1': { json: detail() },
      'POST /v2/agent/chat': {
        json: {
          conversation_id: 'c_1', reply: '好，我记下了这条偏好。', created_at: 1_800_000_001,
          engine: 'rules', model: null, reason: null,
          action: { id: 'a_1', conversation_id: 'c_1', kind: 'extract', platform: 'bilibili',
            input_url: 'https://www.bilibili.com/video/BV1xx411c7mD', status: 'pending', mode: null,
            result: null, created_at: 1_800_000_001, claimed_at: null, finished_at: null },
        },
      },
    }));
    mount('/agent');
    await until(() => document.querySelector('.agent-conv-main') !== null);

    await click(document.querySelector('.agent-conv-main')!);
    await until(() => text().includes('把最近 20 条里时长超过 10 分钟的发我'));

    const box = document.querySelector('.agent-composer textarea') as HTMLTextAreaElement;
    await act(async () => {
      box.value = '再来一条';
      box.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await click(button('发送'));
    await until(() => calls.some((c) => c.path === '/v2/agent/chat'));

    expect(calls.find((c) => c.path === '/v2/agent/chat')!.body)
      .toEqual({ message: '再来一条', conversation_id: 'c_1' });
    expect(text()).toContain('好，我记下了这条偏好');

    // 动作默认折叠在每条回复下面
    const acts = document.querySelector('.agent-acts') as HTMLDetailsElement;
    expect(acts).not.toBeNull();
    expect(acts.open).toBe(false);
    expect(acts.querySelector('summary')!.textContent).toBe('查看这一轮的动作（1）');
    await click(acts.querySelector('summary')!);
    expect(text()).toContain('由手机端领取并回报结果');
  });

  test('管理员改每日上限：点「修改」开弹窗，只提交 llm_daily_cap', async () => {
    server(ownerRoutes({
      [STATUS]: { json: statusOf({
        tier: 'admin', can_edit_cap: true, calls_today: 0, daily_cap: 200,
        limit: { unlimited: true, cap: 0, used: 0, reason: 'admin' },
      }) },
      [CONVS]: { json: { conversations: [] } },
      'PUT /v2/admin/limits': { json: { values: {}, ranges: {}, overrides: [] } },
    }));
    mount('/agent');
    await until(() => text().includes('完整版每日 200 次'));

    await click(button('修改'));
    await until(() => text().includes('修改完整版每日上限'));

    const input = document.querySelector('input[aria-label="完整版每日上限"]') as HTMLInputElement;
    await act(async () => {
      input.value = '55';
      input.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await click(button('保存'));
    await until(() => calls.some((c) => c.method === 'PUT' && c.path === '/v2/admin/limits'));
    expect(calls.find((c) => c.path === '/v2/admin/limits')!.body).toEqual({ llm_daily_cap: 55 });
    await until(() => dialog() === null);
  });

  test('桌面：收起会话时移除列表和分隔线，展开时保留调整后的宽度', async () => {
    const widthKey = 'gmo.agent-convs-width';
    localStorage.removeItem(widthKey);
    try {
      server(ownerRoutes({
        [STATUS]: { json: statusOf() },
        [CONVS]: { json: { conversations: [CONV] } },
      }));
      mount('/agent');
      const divider = () => document.querySelector('.agent-main [role="separator"]');
      await until(() => divider() !== null);
      const initial = Number(divider()!.getAttribute('aria-valuenow'));
      await act(async () => {
        divider()!.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }));
      });
      expect(divider()!.getAttribute('aria-valuenow')).toBe(String(initial + 8));
      expect(localStorage.getItem(widthKey)).toBe(String(initial + 8));

      await click(document.querySelector('.agent-conv-collapse')!);
      expect(divider()).toBeNull();
      expect(document.querySelector('.agent-main .agent-conv')).toBeNull();
      const expand = document.querySelector('.agent-chat-head .agent-conv-expand')!;
      const title = document.querySelector('.agent-chat-title')!;
      expect(expand.textContent?.trim()).toBe('展开会话');
      expect(expand.compareDocumentPosition(title) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      await click(expand);
      expect(divider()!.getAttribute('aria-valuenow')).toBe(String(initial + 8));
    } finally {
      localStorage.removeItem(widthKey);
    }
  });

  test('窄屏：标题旁的「展开会话」打开抽屉', async () => {
    server(ownerRoutes({
      [STATUS]: { json: statusOf() },
      [CONVS]: { json: { conversations: [CONV] } },
    }));
    mount('/agent');
    await until(() => document.querySelector('.agent-conv-toggle') !== null);

    expect(document.querySelector('.agent-chat-head .agent-conv-toggle')!.textContent?.trim()).toBe('展开会话');
    // 抽屉里是同一份列表；点开才有，点会话就收起
    expect(document.querySelector('.agent-conv-pop')).toBeNull();
    await click(document.querySelector('.agent-conv-toggle')!);
    await until(() => document.querySelector('.agent-conv-pop') !== null);
    expect(document.querySelector('.agent-conv-pop')!.textContent).toContain('最近 20 条');
    await click(document.querySelector('.agent-conv-pop .agent-conv-main')!);
    await until(() => document.querySelector('.agent-conv-pop') === null);
  });
});

test('刷新恢复确认卡，允许后通过 SSE 恢复并更新会话', async () => {
  let resumed = false;
  const pending = {
    confirmation_id: 'cf_1', tool: 'admin_account_tier_set', args: { body: { tier: 'full' } },
    targets: { 'path.uid': 'sample_user' }, risk: 'high', notices: ['target_from_untrusted'],
    expires_at: Math.floor(Date.now() / 1000) + 300, allow_session: false,
  };
  const done = 'event: message_start\ndata: {"run_id":"r_1","session_id":"c_1"}\n\n'
    + 'event: message_stop\ndata: {"status":"done"}\n\n';
  server(ownerRoutes({
    [STATUS]: { json: statusOf({ streaming: true }) },
    [CONVS]: { json: { conversations: [CONV] } },
    'GET /v2/agent/sessions/c_1': () => ({ json: detail({
      mode: 'full_access', pending_confirmation: resumed ? null : pending, active_run: resumed ? null : 'r_1',
    }) }),
    'PUT /v2/agent/sessions/c_1/mode': { json: { mode: 'confirm_each' } },
    'POST /v2/agent/confirmations/cf_1': () => {
      resumed = true;
      return { raw: done, headers: { 'Content-Type': 'text/event-stream' } };
    },
  }));
  mount('/agent');
  await until(() => text().includes('sample_user'));
  expect(text()).toContain('目标没有出现在你发送的话里');
  expect(text()).toContain('完全访问：Agent 的所有操作');
  expect(text()).not.toContain('会话内同类免确认');
  await choose('Agent 操作模式', '逐项确认');
  await until(() => !text().includes('完全访问：Agent 的所有操作'));
  await click(button('允许'));
  await until(() => resumed && !document.querySelector('.agent-confirmation'));
  expect(calls.find((call) => call.path.endsWith('/cf_1'))?.body).toEqual({ decision: 'allow', reason: '' });
});

test('助手文本只渲染安全外链并显示域名，不载入远程图片或 HTML', async () => {
  server(ownerRoutes({
    [STATUS]: { json: statusOf({ streaming: true }) },
    [CONVS]: { json: { conversations: [CONV] } },
    'GET /v2/agent/sessions/c_1': { json: detail({ messages: [{
      id: 1, role: 'assistant', created_at: CONV.created_at, meta: {},
      content: '[站点](https://example.org/view) ![预览](https://example.net/view.png) <img src=x> **重点**',
    }] }) },
  }));
  mount('/agent');
  await until(() => text().includes('重点'));
  const body = document.querySelector('.agent-msg-body');
  expect(body?.querySelector('img')).toBeNull();
  expect(body?.querySelectorAll('a')).toHaveLength(1);
  const link = body?.querySelector('a');
  expect(link?.textContent).toBe('站点 (example.org)');
  expect(link?.getAttribute('rel')).toBe('noopener noreferrer');
});

test('rename updates the open conversation and reloads the persisted title', async () => {
  let title = CONV.title;
  server(ownerRoutes({
    [STATUS]: { json: statusOf({ streaming: true }) },
    [CONVS]: () => ({ json: { conversations: [{ ...CONV, title }] } }),
    'GET /v2/agent/sessions/c_1': () => ({ json: detail({ title }) }),
    'PATCH /v2/agent/conversations/c_1': () => {
      title = '提取音频';
      return { json: { ...CONV, title } };
    },
  }));
  mount('/agent');
  await until(() => document.querySelector('.agent-chat-title strong')?.textContent === CONV.title);
  await click(button('重命名'));
  const input = dialog()?.querySelector('input');
  expect(input).toBeTruthy();
  await act(async () => {
    input!.value = ' 提取音频 ';
    input!.dispatchEvent(new Event('input', { bubbles: true }));
  });
  await click(button('保存'));
  await until(() => document.querySelector('.agent-chat-title strong')?.textContent === title && !dialog());
  expect(calls.find((call) => call.method === 'PATCH')?.body).toEqual({ title: '提取音频' });
  cleanup();
  mount('/agent');
  await until(() => document.querySelector('.agent-chat-title strong')?.textContent === '提取音频');
});

test.each([false, true])('conversation title saves in place on blur (drawer: %s)', async (drawer) => {
  const original = CONV.title;
  const next = '最新会话标题';
  server(ownerRoutes({
    [STATUS]: { json: statusOf({ streaming: true }) },
    [CONVS]: { json: { conversations: [CONV] } },
    'GET /v2/agent/sessions/c_1': { json: detail() },
    'PATCH /v2/agent/conversations/c_1': { json: { ...CONV, title: next } },
  }));
  mount('/agent');
  await until(() => document.querySelector('.agent-chat-title strong')?.textContent === original);
  if (drawer) await click(document.querySelector('.agent-conv-toggle')!);
  const list = document.querySelector(drawer ? '.agent-conv-pop' : '#agent-conversations')!;
  const row = list.querySelector('.agent-conv-item')!;
  const title = row.querySelector('.agent-conv-title')!;
  expect(row.textContent).toBe(original + '✎');
  expect(row.querySelector('.agent-conv-rename')).not.toBeNull();
  await act(async () => {
    for (const [name, detail] of [['click', 1], ['click', 2], ['dblclick', 2]] as const) {
      title.dispatchEvent(new MouseEvent(name, { detail, bubbles: true }));
    }
  });
  const input = row.querySelector<HTMLInputElement>('input')!;
  expect(input.value).toBe(original);
  expect(input.selectionEnd).toBe(original.length);
  expect(dialog()).toBeNull();
  await act(async () => {
    input.value = ` ${next} `;
    input.blur();
  });
  await until(() => document.querySelector('.agent-chat-title strong')?.textContent === next);
  expect(row.querySelector('.agent-conv-title')?.textContent).toBe(next);
  await act(async () => {
    row.querySelector('.agent-conv-title')!.dispatchEvent(new MouseEvent('dblclick', { bubbles: true }));
  });
  const discard = row.querySelector<HTMLInputElement>('input')!;
  await act(async () => {
    discard.value = '这次放弃';
    discard.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
  });
  expect(row.querySelector('.agent-conv-title')?.textContent).toBe(next);
  expect(calls.filter((call) => call.method === 'PATCH').map((call) => call.body)).toEqual([{ title: next }]);
});

test('Agent renders browser-owned media and page actions from saved tool results', async () => {
  const actions = [
    { kind: 'media', track_id: 42, media_type: 'audio' },
    { kind: 'convert' },
    { kind: 'invites' },
  ];
  server(ownerRoutes({
    [STATUS]: { json: statusOf({ streaming: true }) },
    [CONVS]: { json: { conversations: [CONV] } },
    'GET /v2/agent/sessions/c_1': { json: detail({ messages: actions.map((action, index) => ({
      id: index + 1, role: 'tool', content: '', meta: {}, created_at: CONV.created_at,
      blocks: [{ type: 'tool_result', tool: 'test', call_id: String(index), ok: true,
        summary: '完成', browser_action: action }],
    })) }) },
  }));
  mount('/agent');
  await until(() => text().includes('打开播放器'));
  expect(document.querySelector('audio')).toBeNull();
  await click(button('打开播放器'));
  expect(document.querySelector('audio')?.getAttribute('src')).toMatch(/\/api\/v2\/media\/42$/);
  const links = Array.from(document.querySelectorAll<HTMLAnchorElement>('.agent-msgs a'));
  expect(links.find((link) => link.textContent === '下载媒体')?.getAttribute('href')).toMatch(/\/media\/42\?download=1$/);
  expect(links.find((link) => link.textContent === '打开格式转换')?.getAttribute('href')).toMatch(/\/convert$/);
  expect(links.find((link) => link.textContent === '打开邀请码页面')?.getAttribute('href')).toMatch(/\/invites$/);
});

test('renders Agent Markdown tables and code without activating raw HTML or unsafe links', async () => {
  const { AgentText } = await import('../src/pages/agent-flow');
  const { render } = await import('preact');
  const host = document.createElement('div');
  const reply = [
    '| 项目 | 内容 |', '| --- | --- |', '| 曲目 | **一首** |',
    '', '```html', '<img src=x onerror=alert(1)>', '```',
    '', '<script>alert(1)</script> [运行](javascript:alert(1)) [查看](https://example.com/)',
  ].join('\n');
  render(<AgentText content={reply} />, host);
  expect(host.querySelector('th')?.textContent).toBe('项目');
  expect(host.querySelector('td strong')?.textContent).toBe('一首');
  expect(host.querySelector('pre code')?.textContent).toBe('<img src=x onerror=alert(1)>');
  expect(host.querySelector('script, img, [onerror]')).toBeNull();
  expect(Array.from(host.querySelectorAll('a'), (node) => node.getAttribute('href'))).toEqual(['https://example.com/']);
  render(null, host);
});
