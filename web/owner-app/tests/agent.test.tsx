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
    await until(() => text().includes('3 / 200'));

    expect(text()).toContain('未配置');
    // 旧的"对话式找作品…"引导语与"当前是规则应答"提示都已删掉
    expect(text()).not.toContain('对话式找作品');
    expect(text()).not.toContain('当前是规则应答');
    // 「当前使用服务端密钥 / 当前密钥：…」那句也删了，密钥情况进弹窗看
    expect(text()).not.toContain('当前使用服务端密钥');
    expect(text()).not.toContain('还没有可用的密钥');
    expect(text()).toContain('还没有会话');
  });

  test('对话区只剩输入框：没有空状态块、没有快捷键提示、占位是一句话', async () => {
    server(ownerRoutes({ [STATUS]: { json: statusOf() }, [CONVS]: { json: { conversations: [] } }, [MEMS]: { json: { memories: [] } } }));
    mount('/agent');
    await until(() => document.querySelector('.composer textarea') !== null);

    const box = document.querySelector('.composer textarea') as HTMLTextAreaElement;
    expect(box.getAttribute('placeholder')).toBe('发一句话开始');
    // 「发一句话开始」原来是上方一块空状态区域，现在只剩输入框里的占位
    expect(document.querySelector('.empty')).toBeNull();
    expect(text()).not.toContain('Ctrl');
    expect(text()).not.toContain('粘贴 Cookie');
    expect(text()).not.toContain('说一句你要什么');
  });

  test('模型生效时显示当前模型，切换模型下拉列出全部模型', async () => {
    server(ownerRoutes({
      [STATUS]: { json: statusOf({
        engine: 'model', models: ['deepseek-flash', 'deepseek-v4-pro'], server_ready: true,
        selection: { source: 'server', key_id: null, model: 'deepseek-flash' },
        limit: { unlimited: false, cap: 200, used: 0, reason: 'tier' },
      }) },
      [CONVS]: { json: { conversations: [] } },
      [MEMS]: { json: { memories: [] } },
    }));
    mount('/agent');
    await until(() => text().includes('deepseek-flash'));
    expect(text()).toContain('当前模型');
    expect(text()).toContain('已配置');

    // 服务端给了几个模型，下拉里就得有几个（DeepSeek 这两把都在）
    await click(document.querySelector('button[aria-label="切换模型"]')!);
    const opts = Array.from(document.querySelectorAll('[role="option"]')).map((li) => li.textContent?.trim());
    expect(opts).toEqual(['deepseek-flash', 'deepseek-v4-pro']);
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

    // 这个弹窗只负责"加一把新的"：顶部那个"已添加 N 个"不再出现在这里
    expect(text()).not.toContain('已添加');
    // 括号里的「Bearer 头」也去掉了
    expect(text()).toContain('只支持 OpenAI 兼容接口');
    expect(text()).not.toContain('Bearer');
    // 平台的提示语（「模型名填接入点 ID」）已删
    expect(text()).not.toContain('模型名填接入点 ID');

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
    // 回执落在弹窗里（不是遮罩背后），并且带一个关闭按钮
    await until(() => text().includes('已保存'));
    expect(document.querySelector('.modal .alert-tip .alert-x')).not.toBeNull();
  });

  test('密钥弹窗：点遮罩不关，只有右上角的叉能关；平台下拉选完自己收起', async () => {
    server(ownerRoutes({
      [STATUS]: { json: statusOf() },
      [CONVS]: { json: { conversations: [] } },
      [MEMS]: { json: { memories: [] } },
    }));
    mount('/agent');
    await until(() => text().includes('添加 API Key'));
    await click(button('添加 API Key'));
    await until(() => document.querySelector('.modal') !== null);

    // 点到弹窗外面：不能消失（里面有正在填的密钥，手一滑就得重填）
    await click(document.querySelector('.modal-mask')!);
    expect(document.querySelector('.modal')).not.toBeNull();

    // 平台下拉选完就收起来，不留在那里挡着下面的输入框
    await choose('平台', '自定义（OpenAI 兼容）');
    expect(document.querySelectorAll('[role="option"]').length).toBe(0);
    expect((document.querySelector('button[aria-label="平台"]') as HTMLButtonElement).textContent)
      .toContain('自定义');

    // 右上角的叉才是出口
    await click(document.querySelector('.modal-x')!);
    expect(document.querySelector('.modal')).toBeNull();
  });

  test('页面提示条：右侧有关闭按钮，点掉就没了', async () => {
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
    await click(button('保存'));
    await until(() => text().includes('完整版每日上限已保存'));

    const tip = document.querySelector('.alert-tip')!;
    expect(tip.querySelector('.alert-x')).not.toBeNull();
    await click(tip.querySelector('.alert-x')!);
    expect(text()).not.toContain('完整版每日上限已保存');
  });

  test('页面提示条：5 秒后自己消失', async () => {
    // `shouldAdvanceTime` 让假计时器跟着真实时间走：`until` 里那个 5ms 的轮询还能用，
    // 而 `advanceTimersByTime` 又能一步拨到 5 秒，不必真等。
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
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
      await click(button('保存'));
      await until(() => text().includes('完整版每日上限已保存'));

      // 只拨计时器，不去等真的 5 秒
      await act(async () => { vi.advanceTimersByTime(4999); });
      expect(text()).toContain('完整版每日上限已保存');
      await act(async () => { vi.advanceTimersByTime(1); });
      expect(text()).not.toContain('完整版每日上限已保存');
    } finally {
      vi.useRealTimers();
    }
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

  test('自有密钥：掩码进弹窗的下拉，模型进「切换模型」', async () => {
    server(ownerRoutes({
      [STATUS]: { json: statusOf({
        engine: 'model', keys: [KEY], selection: { source: 'own', key_id: 7, model: 'gpt-4o-mini' },
        limit: { unlimited: true, cap: 0, used: 0, reason: 'own_key' },
      }) },
      [CONVS]: { json: { conversations: [] } },
      [MEMS]: { json: { memories: [] } },
    }));
    mount('/agent');
    await until(() => text().includes('gpt-4o-mini'));

    // 下拉框里就是这个密钥的模型
    await choose('切换模型', 'gpt-4o-mini');

    // 已保存的密钥不摆在页面上，进弹窗从下拉里看：只有首尾几位
    await click(button('添加 API Key（1）'));
    await until(() => text().includes('已保存的密钥'));
    expect(text()).toContain('sk-t…1234');
    expect(text()).not.toContain('sk-test-abcdefgh1234');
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
