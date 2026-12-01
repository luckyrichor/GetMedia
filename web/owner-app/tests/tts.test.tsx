/** 5h：语音合成（仅 admin 且 login_name=luckyrichor）。 */
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { act } from 'preact/test-utils';
import {
  ADMIN_ME,
  button,
  calls,
  cleanup,
  click,
  choose,
  mount,
  ownerRoutes,
  server,
  text,
  until,
  type Reply,
} from './harness';

/** "hello" 的 SHA-256；下载/上传用例都用同一段字节。 */
const HELLO = 'hello';
const HELLO_SHA = '2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824';

const CAPS = {
  separation: [{ id: 'mdx', label: 'MDX 分离', stems: ['vocals', 'drums'] }],
  voice: [{ id: 'v1', label: '测试音色', index: true }],
  pretrained: [{ id: 'p1', label: '基础底模', sample_rate: 44100 }],
  f0_methods: ['rmvpe'],
  formats: ['wav', 'flac'],
};

const WORKER = { online: true, active_job: null, gpu: { name: 'RTX 4090', memory_total: 24 * 1024 ** 3 }, capabilities: CAPS };

function file(over: Record<string, unknown> = {}) {
  return {
    id: 'f1', name: 'clip.wav', path: 'input/clip.wav', size: 5, sha256: HELLO_SHA,
    ready: true, kind: 'input', job_id: null, staged: true, ...over,
  };
}

function job(over: Record<string, unknown> = {}) {
  return {
    id: 'j1', task_id: 't1', kind: 'separate', status: 'running', progress: 40, phase: '分离中',
    created_at: 1_800_000_000, started_at: 1_800_000_001, ended_at: null, error: null,
    params: { model: 'mdx', stem: 'all', format: 'wav' }, input_ids: ['f1'],
    cancel_requested: false, ...over,
  };
}

function task(over: Record<string, unknown> = {}) {
  return {
    id: 't1', name: '旁白第一版', created_at: 1_800_000_000,
    files: [file()], jobs: [job()], status: 'running', ...over,
  };
}

function state(over: Record<string, unknown> = {}) {
  return { worker: WORKER, tasks: [task()], staging: { used: 10 * 1024 ** 2, limit: 100 * 1024 ** 2 }, ...over };
}

/** 搜索只加 hidden，不卸载卡片；按可见性取任务名，顺便验证展开内容没有被清掉。 */
function visibleTaskNames(): string[] {
  return Array.from(document.querySelectorAll('li.job'))
    .filter((el) => !(el as HTMLElement).hidden)
    .map((el) => el.querySelector('.tts-task-title h3')?.textContent?.trim() ?? '');
}

async function typeInto(el: HTMLInputElement, value: string) {
  await act(async () => {
    el.value = value;
    el.dispatchEvent(new Event('input', { bubbles: true }));
  });
}

/** 选中任务卡片里的唯一输入素材（测试数据只有 clip.wav）。 */
async function pickClip() {
  await click(document.querySelector('button[aria-label="输入素材"]')!);
  const opt = Array.from(document.querySelectorAll('[role="option"]'))
    .find((o) => o.textContent?.includes('clip.wav'));
  await click(opt!);
}

const STATE = 'GET /v2/tts/state';

/** 语音合成只对 admin 且 login_name=luckyrichor 开放：把默认的 full 身份换掉。 */
function ttsRoutes(extra: Record<string, Reply | (() => Reply | Promise<Reply>)> = {}) {
  return ownerRoutes({ 'GET /account/me': { json: ADMIN_ME }, ...extra });
}

beforeEach(() => {
  vi.spyOn(window, 'scrollTo').mockImplementation(() => undefined);
  vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:tts');
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => undefined);
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  delete (window as Window & { showSaveFilePicker?: unknown }).showSaveFilePicker;
});

describe('语音合成', () => {
  test('唯一管理员：导航与概览卡在 AI 视频之后、反馈邮件箱之前，页面能读取状态', async () => {
    server(ttsRoutes({ [STATE]: { json: state({ tasks: [] }) } }));
    mount('/');
    await until(() => text().includes('概览'));

    const labels = Array.from(document.querySelectorAll('.sec-card .sec-name')).map((n) => n.textContent);
    const at = labels.indexOf('语音合成');
    expect(at).toBeGreaterThan(labels.indexOf('AI 视频'));
    expect(labels[at + 1]).toBe('反馈邮件箱');

    cleanup();
    mount('/tts');
    await until(() => text().includes('还没有语音任务'));
    expect(text()).toContain('Worker');
    expect(text()).toContain('RTX 4090');
    expect(text()).toContain('分离 1 · 音色 1 · 预训练 1');
  });

  test('任务名搜索：本地过滤、保留展开状态，并正确显示服务端任务状态', async () => {
    server(ttsRoutes({
      [STATE]: {
        json: state({
          tasks: [
            task({ id: 't1', name: '旁白第一版', status: 'draft', files: [], jobs: [] }),
            task({ id: 't2', name: 'Episode Intro', status: 'done', files: [], jobs: [] }),
          ],
        }),
      },
    }));
    mount('/tts');
    await until(() => text().includes('Episode Intro'));

    // 服务端任务是 draft / done，页面应显示中文，而不是英文原值
    expect(text()).toContain('草稿');
    expect(text()).toContain('已完成');
    expect(text()).not.toContain('draft');

    await click(button('展开'));
    await until(() => text().includes('素材与产物'));

    const search = document.querySelector('input[aria-label="搜索任务名"]') as HTMLInputElement;
    await typeInto(search, 'episode');
    expect(visibleTaskNames()).toEqual(['Episode Intro']);
    expect(text()).toContain('匹配 1 / 2 个任务');

    await typeInto(search, '不存在的名字');
    expect(visibleTaskNames()).toEqual([]);
    expect(text()).toContain('没有匹配的任务');

    await typeInto(search, '');
    expect(visibleTaskNames()).toEqual(['旁白第一版', 'Episode Intro']);
    // 搜索只是 hidden，第一张卡片没有卸载，展开内容还在
    expect(text()).toContain('素材与产物');
  });

  test('系统状态：当前执行卡统计全部任务的排队/执行中作业，不受搜索影响', async () => {
    server(ttsRoutes({
      [STATE]: {
        json: state({
          worker: { ...WORKER, active_job: 'j1' },
          tasks: [
            task({
              id: 't1', name: '甲任务', status: 'running',
              jobs: [
                job({ id: 'j1', status: 'running', progress: 40 }),
                job({ id: 'j2', status: 'queued', progress: null }),
              ],
            }),
            task({
              id: 't2', name: '乙任务', status: 'queued', files: [],
              jobs: [job({ id: 'j3', task_id: 't2', status: 'queued', progress: null })],
            }),
          ],
        }),
      },
    }));
    mount('/tts');
    await until(() => text().includes('乙任务'));
    expect(text()).toContain('排队作业 2 个 · 执行中 1 个');
    expect(text()).toContain('1 个文件 · 2 个作业');

    const search = document.querySelector('input[aria-label="搜索任务名"]') as HTMLInputElement;
    await typeInto(search, '乙');
    expect(visibleTaskNames()).toEqual(['乙任务']);
    // 甲任务被搜索结果藏起来了，当前执行卡仍按全部任务统计
    expect(text()).toContain('排队作业 2 个 · 执行中 1 个');
  });

  test('worker 离线：不声称能力列表为空，保留最后一次能力上报', async () => {
    server(ttsRoutes({
      [STATE]: { json: state({ worker: { ...WORKER, online: false, active_job: null } }) },
    }));
    mount('/tts');
    await until(() => text().includes('worker 没有心跳'));
    expect(text()).toContain('能力列表可能停留在最后一次上报');
    expect(text()).not.toContain('能力列表为空');
    expect(text()).toContain('分离 1 · 音色 1 · 预训练 1 · 格式 2');
  });

  test('搜索状态下新建任务：清空关键字、展开新任务且不收起已展开项', async () => {
    let created = false;
    const old = task({ id: 't1', name: '旧任务', status: 'draft', files: [], jobs: [] });
    const fresh = task({ id: 't9', name: '新任务', status: 'draft', files: [], jobs: [] });
    server(ttsRoutes({
      [STATE]: () => ({ json: state({ tasks: created ? [old, fresh] : [old] }) }),
      'POST /v2/tts/tasks': () => {
        created = true;
        return { json: fresh };
      },
    }));
    mount('/tts');
    await until(() => text().includes('旧任务'));
    await click(button('展开'));
    await until(() => text().includes('素材与产物'));

    const search = document.querySelector('input[aria-label="搜索任务名"]') as HTMLInputElement;
    await typeInto(search, '旧');
    expect(visibleTaskNames()).toEqual(['旧任务']);

    await typeInto(
      document.querySelector('#tts-task-name') as HTMLInputElement,
      '新任务',
    );
    await click(button('新建任务'));
    await until(() => text().includes('已新建任务「新任务」'));
    await until(() => visibleTaskNames().includes('新任务'));
    const cleared = document.querySelector('input[aria-label="搜索任务名"]') as HTMLInputElement;
    expect(cleared.value).toBe('');
    // 旧任务保持展开，新任务也自动展开
    expect(text().match(/素材与产物/g)?.length).toBe(2);
  });

  test('新建任务、上传时核对 sha256、按能力选项入队分离任务', async () => {
    let uploaded = false;
    server(ttsRoutes({
      [STATE]: () => ({ json: state({ tasks: [task({ files: uploaded ? [file()] : [] })] }) }),
      'POST /v2/tts/tasks': { json: task({ status: 'created' }) },
      'PUT /v2/tts/tasks/t1/files?name=clip.wav': {
        json: file({ ready: false }),
      },
      'POST /v2/tts/tasks/t1/jobs': { json: job({ status: 'queued' }) },
    }));
    mount('/tts');
    await until(() => text().includes('旁白第一版'));

    // 新建任务
    const name = document.querySelector('#tts-task-name') as HTMLInputElement;
    await act(async () => {
      name.value = '旁白';
      name.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await click(button('新建任务'));
    await until(() => calls.some((c) => c.path === '/v2/tts/tasks' && c.method === 'POST'));
    expect(calls.find((c) => c.path === '/v2/tts/tasks')!.body).toEqual({ name: '旁白' });

    // 上传：body 是原始文件，name 走查询串；返回的 sha256 与浏览器计算的一致
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    uploaded = true;
    const f = new File([HELLO], 'clip.wav', { type: 'audio/wav' });
    Object.defineProperty(input, 'files', { value: [f], configurable: true });
    await act(async () => {
      input.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await until(() => text().includes('sha256 已核对'));
    expect(calls.some((c) => c.method === 'PUT' && c.path === '/v2/tts/tasks/t1/files' && c.search === '?name=clip.wav')).toBe(true);

    // 新建任务后自动展开，直接选素材入队
    await until(() => document.querySelector('button[aria-label="输入素材"]') !== null);
    await click(document.querySelector('button[aria-label="输入素材"]')!);
    const opt = Array.from(document.querySelectorAll('[role="option"]')).find((o) => o.textContent?.includes('clip.wav'));
    await click(opt!);
    await click(button('加入队列'));
    await until(() => calls.some((c) => c.path === '/v2/tts/tasks/t1/jobs'));
    expect(calls.find((c) => c.path === '/v2/tts/tasks/t1/jobs')!.body).toEqual({
      kind: 'separate', input_ids: ['f1'], params: { model: 'mdx', stem: 'all', format: 'wav' },
    });
  });

  test('已就绪的 MP4 可作为分离和转换素材，训练会提示所需格式', async () => {
    server(ttsRoutes({
      [STATE]: { json: state({ tasks: [task({ files: [file({ name: '声源.MP4' })], jobs: [] })] }) },
      'POST /v2/tts/tasks/t1/jobs': { json: job({ kind: 'separate', status: 'queued' }) },
    }));
    mount('/tts');
    await until(() => text().includes('旁白第一版'));
    await click(button('展开'));
    for (const kind of ['分离音轨', '转换音色']) {
      await choose('任务类型', kind);
      await click(document.querySelector('button[aria-label="输入素材"]')!);
      const option = Array.from(document.querySelectorAll('[role="option"]'))
        .find((entry) => entry.textContent?.includes('声源.MP4'));
      expect(option).toBeDefined();
      await click(option!);
      await click(document.querySelector('button[aria-label="输入素材"]')!);
    }
    await choose('任务类型', '训练模型');
    expect(text()).toContain('没有适用于此类型的素材');
    expect(text()).toContain('请上传音频或 ZIP 数据集。');
    expect(button('加入队列').disabled).toBe(true);
    await choose('任务类型', '分离音轨');
    await click(document.querySelector('button[aria-label="输入素材"]')!);
    await click(Array.from(document.querySelectorAll('[role="option"]'))
      .find((entry) => entry.textContent?.includes('声源.MP4'))!);
    await click(button('加入队列'));
    await until(() => calls.some(({ path }) => path === '/v2/tts/tasks/t1/jobs'));
    expect(calls.find(({ path }) => path === '/v2/tts/tasks/t1/jobs')?.body).toMatchObject({
      kind: 'separate', input_ids: ['f1'],
    });
  });

  test('转换任务默认参数对齐文档与服务端：0.75、rmvpe、0.5、WAV', async () => {
    server(ttsRoutes({
      [STATE]: { json: state() },
      'POST /v2/tts/tasks/t1/jobs': { json: job({ kind: 'convert', status: 'queued' }) },
    }));
    mount('/tts');
    await until(() => text().includes('旁白第一版'));
    await click(button('展开'));
    await until(() => document.querySelector('button[aria-label="任务类型"]') !== null);

    await choose('任务类型', '转换音色');
    await pickClip();
    await click(button('加入队列'));
    await until(() => calls.some((c) => c.path === '/v2/tts/tasks/t1/jobs'));
    expect(calls.find((c) => c.path === '/v2/tts/tasks/t1/jobs')!.body).toEqual({
      kind: 'convert',
      input_ids: ['f1'],
      params: {
        model: 'v1', pitch: 0, index_rate: 0.75, f0_method: 'rmvpe', protect: 0.5, format: 'wav',
      },
    });
  });

  test('训练任务默认 40 kHz 等参数；轮数少于保存间隔仍可提交', async () => {
    server(ttsRoutes({
      [STATE]: { json: state() },
      'POST /v2/tts/tasks/t1/jobs': { json: job({ kind: 'train', status: 'queued' }) },
    }));
    mount('/tts');
    await until(() => text().includes('旁白第一版'));
    await click(button('展开'));
    await until(() => document.querySelector('button[aria-label="任务类型"]') !== null);

    await choose('任务类型', '训练模型');
    await typeInto(
      document.querySelector('input[placeholder="训练完成后的模型名"]') as HTMLInputElement,
      '我的模型',
    );
    const epochs = document.querySelector('input[type="number"][min="1"][max="2000"]') as HTMLInputElement;
    expect(epochs.value).toBe('20');
    // 服务端 save_every 只要求 1–100，不要求不超过总轮数；页面不应误挡
    await typeInto(epochs, '3');
    await pickClip();
    await click(button('加入队列'));
    await until(() => calls.some((c) => c.path === '/v2/tts/tasks/t1/jobs'));
    expect(calls.find((c) => c.path === '/v2/tts/tasks/t1/jobs')!.body).toEqual({
      kind: 'train',
      input_ids: ['f1'],
      params: {
        name: '我的模型', sample_rate: 40000, epochs: 3, batch_size: 2, save_every: 5, pretrained: 'default',
      },
    });
  });

  test('刷新状态不丢展开状态与已取到的 job 日志', async () => {
    let n = 0;
    server(ttsRoutes({
      [STATE]: () => ({
        json: state({
          tasks: [task({
            status: n === 0 ? 'running' : 'succeeded',
            jobs: [job({ status: n === 0 ? 'running' : 'succeeded', progress: n === 0 ? 40 : 100, ended_at: n === 0 ? null : 1_800_000_900 })],
          })],
        }),
      }),
      'GET /v2/tts/jobs/j1': { json: job({ status: 'running', log: '第一行\n第二行' }) },
    }));
    mount('/tts');
    await until(() => text().includes('旁白第一版'));
    await click(button('展开'));
    await until(() => text().includes('日志'));
    await click(button('日志'));
    await until(() => text().includes('第一行'));

    n = 1;
    await click(button('刷新'));
    await until(() => text().includes('已完成'));
    // 轮询替换了任务数据，但已经取到的日志仍在原位
    expect(text()).toContain('第一行');
    expect(text()).toContain('第二行');
    expect(calls.filter((c) => c.path === '/v2/tts/state').length).toBeGreaterThanOrEqual(2);
  });

  test('未配置（503）：说明原因，不当成页面故障', async () => {
    server(ttsRoutes({
      [STATE]: { status: 503, json: { detail: 'TTS 服务尚未配置', code: 'tts_unconfigured' } },
    }));
    mount('/tts');
    await until(() => text().includes('语音合成当前不可用'));
    expect(text()).toContain('TTS 服务尚未配置');
    expect(text()).toContain('这不是页面故障');
  });

  test('blob 下载：sha256 校验通过后仍要用户确认保存，确认前不 ack', async () => {
    server(ttsRoutes({
      [STATE]: { json: state({ tasks: [task({ status: 'succeeded', jobs: [job({ status: 'succeeded' })], files: [file({ id: 'o1', name: 'out.wav', kind: 'output', staged: true })] })] }) },
      'GET /v2/tts/files/o1/download': { raw: HELLO },
      'POST /v2/tts/files/o1/ack': { json: { ok: true } },
    }));
    mount('/tts');
    await until(() => text().includes('旁白第一版'));
    await click(button('展开'));
    await until(() => text().includes('下载'));
    await click(button('下载'));
    await until(() => text().includes('已交给浏览器保存：out.wav'));

    expect(calls.some((c) => c.path === '/v2/tts/files/o1/ack')).toBe(false);
    await click(button('确认已保存，清理服务器暂存'));
    await until(() => calls.some((c) => c.path === '/v2/tts/files/o1/ack'));
    expect(calls.find((c) => c.path === '/v2/tts/files/o1/ack')!.body).toEqual({ size: 5, sha256: HELLO_SHA });
  });

  test('下载内容哈希不符：不保存、不 ack', async () => {
    server(ttsRoutes({
      [STATE]: { json: state({ tasks: [task({ status: 'succeeded', jobs: [job({ status: 'succeeded' })], files: [file({ id: 'o1', name: 'out.wav', kind: 'output', size: 8 })] })] }) },
      'GET /v2/tts/files/o1/download': { raw: 'tampered' },
      'POST /v2/tts/files/o1/ack': { json: { ok: true } },
    }));
    mount('/tts');
    await until(() => text().includes('旁白第一版'));
    await click(button('展开'));
    await until(() => text().includes('下载'));
    await click(button('下载'));
    await until(() => text().includes('下载大小或 SHA-256 校验失败'));
    expect(text()).not.toContain('已交给浏览器保存');
    expect(calls.some((c) => c.path === '/v2/tts/files/o1/ack')).toBe(false);
  });

  test('支持原生保存选择器时：流式写盘、校验通过后直接 ack', async () => {
    const write = vi.fn(async () => undefined);
    const close = vi.fn(async () => undefined);
    const abort = vi.fn(async () => undefined);
    (window as Window & { showSaveFilePicker?: unknown }).showSaveFilePicker = vi.fn(async () => ({
      createWritable: async () => ({ write, close, abort }),
    }));
    server(ttsRoutes({
      [STATE]: { json: state({ tasks: [task({ status: 'succeeded', jobs: [job({ status: 'succeeded' })], files: [file({ id: 'o1', name: 'out.wav', kind: 'output' })] })] }) },
      'GET /v2/tts/files/o1/download': { raw: HELLO },
      'POST /v2/tts/files/o1/ack': { json: { ok: true } },
    }));
    mount('/tts');
    await until(() => text().includes('旁白第一版'));
    await click(button('展开'));
    await until(() => text().includes('下载'));
    await click(button('下载'));
    await until(() => calls.some((c) => c.path === '/v2/tts/files/o1/ack'));

    expect(write).toHaveBeenCalled();
    expect(close).toHaveBeenCalled();
    expect(abort).not.toHaveBeenCalled();
    expect(text()).not.toContain('请确认保存成功');
  });

  test('新建任务名：坏字符直接提示，不发创建请求', async () => {
    server(ttsRoutes({ [STATE]: { json: state({ tasks: [] }) } }));
    mount('/tts');
    await until(() => text().includes('还没有语音任务'));
    const input = document.querySelector('#tts-task-name') as HTMLInputElement;

    await typeInto(input, '任务/续');
    await click(button('新建任务'));
    expect(text()).toContain('任务名只能包含文字、数字、空格、连字符、下划线和中点。');
    expect(calls.some((c) => c.path === '/v2/tts/tasks')).toBe(false);

    await typeInto(input, '任务 ');
    await click(button('新建任务'));
    expect(text()).toContain('任务名首尾不能有空白。');

    await typeInto(input, '-_-');
    await click(button('新建任务'));
    expect(text()).toContain('任务名不能只有符号或空格。');
    expect(calls.some((c) => c.path === '/v2/tts/tasks')).toBe(false);
  });

  test('刷新按钮：点击立刻显示刷新中，完成移除加载态，失败留在页面上', async () => {
    let stateCalls = 0;
    let release!: () => void;
    const gate = new Promise<void>((resolve) => { release = resolve; });
    server(ttsRoutes({
      [STATE]: async () => {
        stateCalls += 1;
        if (stateCalls === 1) return { json: state() };
        await gate;
        return { json: state({ tasks: [task({ status: 'done', jobs: [job({ status: 'succeeded' })] })] }) };
      },
    }));
    mount('/tts');
    await until(() => text().includes('旁白第一版'));

    await click(button('刷新'));
    expect(text()).toContain('刷新中…');
    expect(text()).not.toContain('已刷新');
    release();
    await until(() => !text().includes('刷新中…'));
    expect(text()).not.toContain('已刷新');
    expect(text()).not.toContain('刷新中…');

    // 第二次手动刷新失败：保留任务列表，但给出可见反馈
    server(ttsRoutes({
      [STATE]: () => ({ status: 500, json: { detail: '服务器忙', code: 'busy' } }),
    }));
    await click(button('刷新'));
    await until(() => text().includes('刷新失败：服务器忙'));
    expect(text()).toContain('旁白第一版');
  });

  test('任务编号稳定：搜索只隐藏，不改变原序号；标题旁常显总数', async () => {
    const ids = ['a'.repeat(32), 'b'.repeat(32), 'c'.repeat(32)];
    server(ttsRoutes({
      [STATE]: { json: state({ tasks: [
        task({ id: ids[0], name: '甲任务', files: [], jobs: [] }),
        task({ id: ids[1], name: '乙任务', files: [], jobs: [] }),
        task({ id: ids[2], name: '丙任务', files: [], jobs: [] }),
      ] }) },
    }));
    mount('/tts');
    await until(() => text().includes('丙任务'));
    const numbers = () => Array.from(document.querySelectorAll('.tts-task-no'))
      .filter((el) => !(el.closest('li.job') as HTMLElement)?.hidden)
      .map((el) => el.textContent?.trim());

    expect(text()).toContain('共 3 个任务');
    expect(numbers()).toEqual(['1', '2', '3']);
    const search = document.querySelector('input[aria-label="搜索任务名"]') as HTMLInputElement;
    await typeInto(search, '乙');
    expect(visibleTaskNames()).toEqual(['乙任务']);
    expect(numbers()).toEqual(['2']);
    expect(text()).not.toContain(ids[1]!.slice(0, 8));
  });

  test('可同时展开多个任务，收起一个不影响另一个', async () => {
    server(ttsRoutes({
      [STATE]: { json: state({ tasks: [
        task({ id: 't1', name: '甲任务', files: [], jobs: [] }),
        task({ id: 't2', name: '乙任务', files: [], jobs: [] }),
      ] }) },
    }));
    mount('/tts');
    await until(() => text().includes('乙任务'));
    const panels = () => text().match(/素材与产物/g)?.length ?? 0;
    expect(panels()).toBe(0);

    await click(button('展开'));
    await until(() => panels() === 1);
    await click(button('展开'));
    await until(() => panels() === 2);
    expect(button('加入队列').disabled).toBe(true);
    expect(text()).toContain('请先上传可用素材，并等待就绪。');

    await click(button('收起'));
    await until(() => panels() === 1);
    expect(text()).toContain('乙任务');
    await click(button('全部收起'));
    await until(() => panels() === 0);
    expect(button('全部收起').disabled).toBe(true);
  });

  test('执行记录不显示短作业 ID，去掉重复阶段，已登记与错误可见', async () => {
    const taskId = '0123456789abcdef0123456789abcdef';
    const jobId = 'badc0ffee0ddf00d0123456789abcdef';
    server(ttsRoutes({
      [STATE]: { json: state({ tasks: [task({
        id: taskId, name: '记录检查', status: 'running',
        files: [],
        jobs: [job({
          id: jobId, kind: 'train', status: 'succeeded', phase: 'succeeded',
          registered_at: 1_800_000_500, error: null,
        })],
      })] }) },
    }));
    mount('/tts');
    await until(() => text().includes('记录检查'));
    await click(button('展开'));
    await until(() => text().includes('执行记录'));

    expect(text()).not.toContain(taskId.slice(0, 8));
    expect(text()).not.toContain(jobId.slice(0, 8));
    expect(text()).toContain('已完成');
    expect(text()).toContain('训练模型');
    expect(text()).toContain('已登记');
    expect(text()).not.toContain('succeeded');
  });
});
