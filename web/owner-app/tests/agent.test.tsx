/** 5d：提取 Agent。 */
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { act } from 'preact/test-utils';
import {
  button, calls, choose, cleanup, click, mount, ownerRoutes, server, text, until,
} from './harness';

const STATUS = 'GET /v2/agent/status';
const CONVS = 'GET /v2/agent/conversations';
const MEMS = 'GET /v2/memories';

const PROVIDERS = [
  { id: 'openai', label: 'OpenAI', base_url: 'https://api.openai.com/v1', hint: '' },
  { id: 'custom', label: '自定义（OpenAI 兼容）', base_url: '', hint: '填写以 /v1 结尾的地址' },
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

const KEY = {
  id: 7, provider: 'openai', base_url: 'https://api.openai.com/v1', label: '',
  key_hint: 'sk-t…1234', models: ['gpt-4o-mini'], created_at: 1_800_000_000, updated_at: 1_800_000_000,
  last_used_at: null, last_error: '',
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
  // jsdom 没实现它；页面用它把视口带到最新一条消息
  if (!Element.prototype.scrollIntoView) Element.prototype.scrollIntoView = () => undefined;
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('提取 Agent', () => {
  test('没有密钥时如实说明，并显示今日用量与上限', async () => {
    server(ownerRoutes({ [STATUS]: { json: statusOf() }, [CONVS]: { json: { conversations: [] } }, [MEMS]: { json: { memories: [] } } }));
    mount('/agent');
    await until(() => text().includes('还没有可用的密钥'));

    expect(text()).toContain('3 / 200');
    expect(text()).toContain('未配置');
    // 旧的"对话式找作品…"引导语与"当前是规则应答"提示都已删掉
    expect(text()).not.toContain('对话式找作品');
    expect(text()).not.toContain('当前是规则应答');
    expect(text()).toContain('还没有会话');
  });

  test('模型生效时显示当前模型，并标出"使用中"', async () => {
    server(ownerRoutes({
      [STATUS]: { json: statusOf({
        engine: 'model', models: ['doubao-a', 'doubao-b'], server_ready: true,
        selection: { source: 'server', key_id: null, model: 'doubao-a' },
        limit: { unlimited: false, cap: 200, used: 0, reason: 'tier' },
      }) },
      [CONVS]: { json: { conversations: [] } },
      [MEMS]: { json: { memories: [] } },
    }));
    mount('/agent');
    await until(() => text().includes('doubao-a'));
    expect(text()).toContain('当前模型');
    expect(text()).toContain('已配置');
  });

  test('管理员看到的是完整版每日上限，而不是"不限次"', async () => {
    server(ownerRoutes({
      [STATUS]: { json: statusOf({
        tier: 'admin', can_edit_cap: true, calls_today: 7, daily_cap: 200,
        limit: { unlimited: true, cap: 0, used: 7, reason: 'admin' },
      }) },
      [CONVS]: { json: { conversations: [] } },
      [MEMS]: { json: { memories: [] } },
    }));
    mount('/agent');
    await until(() => text().includes('7 / 200'));
    expect(text()).not.toContain('不限次');
    expect(text()).toContain('修改');
  });

  test('管理员改每日上限：点「修改」开弹窗，只提交 llm_daily_cap', async () => {
    server(ownerRoutes({
      [STATUS]: { json: statusOf({
        tier: 'admin', can_edit_cap: true, calls_today: 0, daily_cap: 200,
        limit: { unlimited: true, cap: 0, used: 0, reason: 'admin' },
      }) },
      [CONVS]: { json: { conversations: [] } },
      [MEMS]: { json: { memories: [] } },
      'PUT /v2/admin/limits': { json: { values: {}, ranges: {}, overrides: [] } },
    }));
    mount('/agent');
    await until(() => text().includes('0 / 200'));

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
  });

  test('添加自己的密钥：提交平台、地址、密钥与模型', async () => {
    server(ownerRoutes({
      [STATUS]: { json: statusOf() },
      [CONVS]: { json: { conversations: [] } },
      [MEMS]: { json: { memories: [] } },
      'POST /v2/agent/keys': { status: 201, json: { key: KEY, warning: '' } },
    }));
    mount('/agent');
    await until(() => text().includes('添加 API Key'));

    await click(button('添加 API Key'));
    await until(() => document.querySelector('input[type="password"]') !== null);

    const pw = document.querySelector('input[type="password"]') as HTMLInputElement;
    await act(async () => {
      pw.value = 'sk-test-abcdefgh1234';
      pw.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await click(button('保存密钥'));
    await until(() => calls.some((c) => c.path === '/v2/agent/keys'));

    const post = calls.find((c) => c.method === 'POST' && c.path === '/v2/agent/keys')!;
    expect(post.body).toMatchObject({
      provider: 'openai', base_url: 'https://api.openai.com/v1', api_key: 'sk-test-abcdefgh1234',
    });
    await until(() => text().includes('已保存'));
  });

  test('切换模型：下拉框里选完提交 source 与模型名', async () => {
    server(ownerRoutes({
      [STATUS]: { json: statusOf({
        engine: 'model', models: ['doubao-a'], server_ready: true,
        selection: { source: 'server', key_id: null, model: '' },
      }) },
      [CONVS]: { json: { conversations: [] } },
      [MEMS]: { json: { memories: [] } },
      'PUT /v2/agent/model': { json: { selection: { source: 'server', key_id: null, model: 'doubao-a' } } },
    }));
    mount('/agent');
    await until(() => document.querySelector('button[aria-label="切换模型"]') !== null);
    await choose('切换模型', 'doubao-a');
    await until(() => calls.some((c) => c.path === '/v2/agent/model'));
    expect(calls.find((c) => c.path === '/v2/agent/model')!.body).toEqual({ source: 'server', model: 'doubao-a' });
  });

  test('自有密钥：显示首尾掩码，模型进下拉框', async () => {
    server(ownerRoutes({
      [STATUS]: { json: statusOf({
        engine: 'model', keys: [KEY], selection: { source: 'own', key_id: 7, model: 'gpt-4o-mini' },
        limit: { unlimited: true, cap: 0, used: 0, reason: 'own_key' },
      }) },
      [CONVS]: { json: { conversations: [] } },
      [MEMS]: { json: { memories: [] } },
    }));
    mount('/agent');
    await until(() => text().includes('当前密钥：OpenAI sk-t…1234'));
    // 下拉框里就是这个密钥的模型
    await choose('切换模型', 'gpt-4o-mini');
  });

  test('发消息：带上会话号，回来刷新会话列表与消息', async () => {
    server(ownerRoutes({
      [STATUS]: { json: statusOf() },
      [CONVS]: { json: { conversations: [CONV] } },
      [MEMS]: { json: { memories: [] } },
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
    await until(() => document.querySelector('.conv-main') !== null);

    await click(document.querySelector('.conv-main')!);
    await until(() => text().includes('把最近 20 条里时长超过 10 分钟的发我'));

    const box = document.querySelector('.composer textarea') as HTMLTextAreaElement;
    await act(async () => {
      box.value = '再来一条';
      box.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await click(button('发送'));
    await until(() => calls.some((c) => c.path === '/v2/agent/chat'));

    const post = calls.find((c) => c.path === '/v2/agent/chat')!;
    expect(post.body).toEqual({ message: '再来一条', conversation_id: 'c_1' });
    expect(text()).toContain('好，我记下了这条偏好');
  });

  test('动作只读：写明由手机执行，页面上没有领取按钮', async () => {
    server(ownerRoutes({
      [STATUS]: { json: statusOf() },
      [CONVS]: { json: { conversations: [CONV] } },
      [MEMS]: { json: { memories: [] } },
      'GET /v2/agent/conversations/c_1': { json: detail() },
    }));
    mount('/agent');
    await until(() => document.querySelector('.conv-main') !== null);
    await click(document.querySelector('.conv-main')!);
    await until(() => text().includes('这一轮的动作'));

    expect(text()).toContain('待领取');
    expect(text()).toContain('由手机端领取并回报结果');
    // 没有"领取"按钮，也没有发过 claim 请求：代领会把状态推到 running 却没人执行
    const labels = Array.from(document.querySelectorAll('button')).map((b) => b.textContent ?? '');
    expect(labels.some((l) => l.includes('领取'))).toBe(false);
    expect(calls.some((c) => c.path.includes('/claim'))).toBe(false);
  });

  test('偏好记忆：保存与删除', async () => {
    server(ownerRoutes({
      [STATUS]: { json: statusOf() },
      [CONVS]: { json: { conversations: [] } },
      [MEMS]: { json: { memories: [{ key: 'prefer_audio', value: 'true', created_at: 1, updated_at: 1 }] } },
      'PUT /v2/memories/prefer_audio': { json: { key: 'prefer_audio', value: 'false', updated_at: 2 } },
      'DELETE /v2/memories/prefer_audio': {},
    }));
    mount('/agent');
    await until(() => text().includes('prefer_audio'));

    // 记忆区在左栏最后：按 placeholder 找，别被上面的密钥表单干扰
    const keyInput = document.querySelector('input[placeholder="键"]') as HTMLInputElement;
    const valInput = document.querySelector('input[placeholder="值"]') as HTMLInputElement;
    await act(async () => {
      keyInput.value = 'prefer_audio';
      keyInput.dispatchEvent(new Event('input', { bubbles: true }));
      valInput.value = 'false';
      valInput.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await click(button('保存记忆'));
    await until(() => calls.some((c) => c.method === 'PUT'));

    const put = calls.find((c) => c.method === 'PUT')!;
    expect(put.path).toBe('/v2/memories/prefer_audio');
    expect(put.body).toEqual({ value: 'false' });

    await click(button('删'));
    await until(() => calls.some((c) => c.method === 'DELETE'));
    expect(calls.find((c) => c.method === 'DELETE')!.path).toBe('/v2/memories/prefer_audio');
  });
});
