/** 语音合成（目标流水线阶段 1）：细状态栏、草稿、关卡三分支、历史作业、归档与缺失模型。
 *
 * 直接走管理台壳 `/tts`，因此顺带覆盖按需加载与唯一管理员权限。
 */
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { act } from 'preact/test-utils';
import type {
  TtsCapabilities,
  TtsFile,
  TtsJob,
  TtsParamSchema,
  TtsPipeline,
  TtsRun,
  TtsState,
  TtsTask,
} from '../src/api';
import {
  ADMIN_ME,
  button,
  calls,
  cleanup,
  click,
  mount,
  ownerRoutes,
  server,
  text,
  until,
  type Reply,
} from './harness';

const HELLO = 'hello';
const HELLO_SHA = '2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824';

const CAPS: TtsCapabilities = {
  separation: [{ id: 'sep-1', label: 'MDX 分离', purpose: 'separation', stems: ['vocals', 'instrumental'] }],
  voice: [{ id: 'v1', label: '测试音色', index: true }],
  pretrained: [{ id: 'p1', label: '基础底模', sample_rate: 44100 }],
  f0_methods: ['rmvpe'],
  formats: ['wav', 'flac'],
};

const WORKER = {
  online: true, active_job: null,
  gpu: { name: 'RTX 4090', memory_total: 24 * 1024 ** 3 }, capabilities: CAPS,
};

function file(over: Partial<TtsFile> = {}): TtsFile {
  return {
    id: 'f1', name: 'clip.wav', path: 'opaque', size: 5, sha256: HELLO_SHA,
    ready: true, kind: 'input', job_id: null, staged: true, ...over,
  };
}

function job(over: Partial<TtsJob> = {}): TtsJob {
  return {
    id: 'j1', task_id: 't1', kind: 'separate', status: 'succeeded', progress: 100, phase: '',
    created_at: 1_800_000_000, started_at: 1_800_000_001, ended_at: 1_800_000_900,
    error: null, params: {}, input_ids: [], cancel_requested: false, ...over,
  };
}

function task(over: Partial<TtsTask> = {}): TtsTask {
  return {
    id: 't1', name: '旁白第一版', created_at: 1_800_000_000, files: [file()], jobs: [job()],
    status: 'ready', ...over,
  };
}

function state(tasks: TtsTask[], caps: TtsCapabilities = CAPS): TtsState {
  return {
    worker: { ...WORKER, capabilities: caps },
    tasks,
    staging: { used: 10 * 1024 ** 2, limit: 100 * 1024 ** 2 },
  };
}

function pipeline(over: Partial<TtsPipeline> = {}): TtsPipeline {
  return { runs: [], archived: [], schema: {}, presets: {}, ...over };
}

const PREVIEW_SCHEMA: TtsParamSchema = {
  separate_vocals: [
    { key: 'model', label: '分离模型', type: 'model', default: 'sep-1', level: 'common' },
  ],
  preview_clip: [
    { key: 'start_seconds', label: '起点（秒）', type: 'number', default: 0, min: 0, level: 'common' },
    { key: 'duration_seconds', label: '时长（秒）', type: 'number', default: 30, min: 1, level: 'common' },
  ],
};

function waitingRun(): TtsRun {
  return {
    id: 'run-1', task_id: 't1', target: 'cover', preset: 'standard', status: 'waiting_user',
    input_ids: ['f-in'], created_at: 1_800_000_000, updated_at: 1_800_000_200,
    steps: [
      {
        id: 's-sep', kind: 'separate_vocals', status: 'succeeded', params: {}, input_ids: ['f-in'],
        output_ids: ['f-voc'], job_id: 'j-sep', error: null,
      },
      {
        id: 's-back', kind: 'remove_backing', status: 'skipped', params: {}, input_ids: [],
        output_ids: [], job_id: null, error: null, decision: 'skip',
      },
      {
        id: 's-reverb', kind: 'remove_reverb', status: 'skipped', params: {}, input_ids: [],
        output_ids: [], job_id: null, error: null,
      },
      {
        id: 's-prev', kind: 'preview_clip', status: 'waiting_user', params: { duration_seconds: 30 },
        input_ids: ['f-voc'], output_ids: ['f-prev'], job_id: 'j-prev', error: null,
      },
      {
        id: 's-conv', kind: 'convert', status: 'pending', params: {}, input_ids: [],
        output_ids: [], job_id: null, error: null,
      },
      {
        id: 's-mix', kind: 'mix', status: 'pending', params: {}, input_ids: [],
        output_ids: [], job_id: null, error: null,
      },
    ],
  };
}

const STATE = 'GET /v2/tts/state';
const PIPE = 'GET /v2/tts/pipeline';

function ttsRoutes(extra: Record<string, Reply | (() => Reply | Promise<Reply>)> = {}) {
  return ownerRoutes({
    'GET /account/me': { json: ADMIN_ME },
    [PIPE]: { json: pipeline() },
    ...extra,
  });
}

function visibleCards(): HTMLElement[] {
  return Array.from(document.querySelectorAll<HTMLElement>('li.job'))
    .filter((el) => !el.hidden);
}

function visibleTaskNames(): string[] {
  return visibleCards().map((el) => el.querySelector('.tts-task-title h3')?.textContent?.trim() ?? '');
}

function last(method: string, path: string) {
  return [...calls].reverse().find((c) => c.method === method && c.path === path);
}

function ctlBody() {
  return last('POST', '/v2/tts/runs/run-1/control')?.body as
    { action?: string; step_id?: string; params?: Record<string, unknown> } | undefined;
}

function segButton(label: string): HTMLButtonElement {
  const el = Array.from(document.querySelectorAll<HTMLButtonElement>('.seg-btn'))
    .find((b) => b.textContent?.includes(label));
  if (!el) throw new Error(`找不到筛选段：${label}`);
  return el;
}

async function typeInto(el: HTMLInputElement | HTMLTextAreaElement, value: string) {
  await act(async () => {
    el.value = value;
    el.dispatchEvent(new Event('input', { bubbles: true }));
  });
}

async function expandVisible() {
  const card = visibleCards()[0];
  if (!card) throw new Error('没有可见项目');
  const btn = Array.from(card.querySelectorAll<HTMLButtonElement>('button'))
    .find((b) => b.textContent?.trim() === '展开');
  if (!btn) throw new Error('可见项目没有展开按钮');
  await click(btn);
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

describe('状态栏与项目筛选', () => {
  test('细状态栏保留 Worker/GPU/队列/暂存/能力；搜索与序号不因隐藏而改变', async () => {
    server(ttsRoutes({
      [STATE]: {
        json: state([
          task({ id: 't1', name: '甲项目', status: 'running', files: [], jobs: [] }),
          task({ id: 't2', name: 'Episode Intro', status: 'done', files: [], jobs: [] }),
        ]),
      },
    }));
    mount('/tts');
    await until(() => text().includes('Episode Intro'));

    expect(text()).toContain('Worker');
    expect(text()).toContain('RTX 4090');
    expect(text()).toContain('能力与模型库');
    expect(text()).toContain('基础底模');
    expect(text()).toContain('运行 0 · 等待确认 0');
    expect(text()).toContain('共 2 个 · 当前显示 2 个');

    const search = document.querySelector('input[aria-label="搜索项目名"]') as HTMLInputElement;
    await typeInto(search, 'episode');
    expect(visibleTaskNames()).toEqual(['Episode Intro']);
    const numbers = () => Array.from(document.querySelectorAll('.tts-task-no'))
      .filter((el) => !(el.closest('li.job') as HTMLElement)?.hidden)
      .map((el) => el.textContent?.trim());
    expect(numbers()).toEqual(['2']);

    await typeInto(search, '不存在');
    expect(visibleTaskNames()).toEqual([]);
    expect(text()).toContain('没有匹配的项目');
  });
});

describe('历史作业', () => {
  test('保留日志、取消、注册与下载/恢复；旧的新建表单已退场', async () => {
    const taskId = '0123456789abcdef0123456789abcdef';
    const jobId = 'badc0ffee0ddf00d0123456789abcdef';
    server(ttsRoutes({
      [STATE]: {
        json: state([task({
          id: taskId, name: '历史项目',
          files: [
            file({ id: 'f-in', name: 'source.wav' }),
            file({ id: 'f-out', name: 'result.wav', kind: 'output', job_id: jobId }),
            file({ id: 'f-restore', name: 'old.wav', kind: 'output', staged: false }),
          ],
          jobs: [
            job({ id: jobId, kind: 'train', params: { name: '训练一' } }),
            job({ id: 'j-sep' }),
          ],
        })]),
      },
      'GET /v2/tts/jobs/j-sep': { json: job({ id: 'j-sep', log: 'SEP-LOG' }) },
      [`GET /v2/tts/jobs/${jobId}`]: { json: job({ id: jobId, kind: 'train', log: 'TRAIN-LOG' }) },
      'GET /v2/tts/files/f-out/download': { raw: HELLO },
      'POST /v2/tts/files/f-out/ack': { json: { ok: true } },
      'POST /v2/tts/files/f-restore/restore': {},
    }));

    mount('/tts');
    await until(() => text().includes('历史项目'));
    await expandVisible();
    await until(() => text().includes('历史作业'));

    expect(text()).toContain('训练模型');
    expect(text()).toContain('分离音轨');
    expect(text()).not.toContain('已登记');
    expect(button('注册模型')).toBeTruthy();
    expect(button('下载')).toBeTruthy();
    expect(button('重新获取')).toBeTruthy();
    expect(text()).not.toContain(taskId.slice(0, 8));
    expect(text()).not.toContain(jobId.slice(0, 8));
    expect(text()).not.toContain('任务类型');
    expect(text()).not.toContain('加入队列');

    await click(button('日志'));
    await until(() => text().includes('TRAIN-LOG'));
    expect(text()).not.toContain('succeeded');

    await click(button('下载'));
    await until(() => text().includes('已交给浏览器保存：result.wav'));
    expect(calls.some((c) => c.path.endsWith('/ack'))).toBe(false);
    await click(button('确认已保存，清理服务器暂存'));
    await until(() => calls.some((c) => c.path === '/v2/tts/files/f-out/ack'));
    expect(last('POST', '/v2/tts/files/f-out/ack')!.body).toEqual({ size: 5, sha256: HELLO_SHA });

    await click(button('重新获取'));
    await until(() => calls.some((c) => c.path === '/v2/tts/files/f-restore/restore'));
  });
});

describe('草稿与目标切换', () => {
  test('切换目标并返回后保留项目名；没素材不能提交', async () => {
    server(ttsRoutes({
      [STATE]: { json: state([]) },
      [PIPE]: { json: pipeline({ schema: PREVIEW_SCHEMA }) },
    }));

    mount('/tts');
    await until(() => text().includes('新建项目'));
    await click(button('＋ 新建项目'));
    await until(() => text().includes('新建项目草稿'));

    await click(document.querySelector('[data-goal="custom"]')!);
    await typeInto(document.querySelector('input[placeholder*="某个歌手"]') as HTMLInputElement, '草稿项目');

    await click(button('下一步：设定'));
    await until(() => text().includes('提取音轨'));
    expect(button('提交并开始').disabled).toBe(true);

    await click(button('返回重选'));
    await click(document.querySelector('[data-goal="cover"]')!);
    const nameInput = document.querySelector('input[placeholder*="某个歌手"]') as HTMLInputElement;
    expect(nameInput.value).toBe('草稿项目');

    await click(button('下一步：设定'));
    expect(button('提交并开始').disabled).toBe(true);
    expect(text()).toContain('先选择至少一个要上传的素材文件');
  });

  test('cover 先上传草稿，等待 Worker 就绪后才提交 Run', async () => {
    let created = false;
    let ready = false;
    server(ttsRoutes({
      [STATE]: () => ({
        json: state(created ? [task({ id: 't1', name: '翻唱项目', status: 'draft', files: [file({ id: 'f-up', ready })], jobs: [] })] : []),
      }),
      [PIPE]: { json: pipeline({ schema: PREVIEW_SCHEMA }) },
      'POST /v2/tts/tasks': () => {
        created = true;
        return { json: task({ id: 't1', name: '翻唱项目', status: 'created', files: [], jobs: [] }) };
      },
      'PUT /v2/tts/tasks/t1/files': { json: file({ id: 'f-up', ready: false }) },
      'POST /v2/tts/tasks/t1/runs': { json: waitingRun() },
    }));

    mount('/tts');
    await until(() => text().includes('＋ 新建项目'));
    await click(button('＋ 新建项目'));
    await click(document.querySelector('[data-goal="cover"]')!);
    await typeInto(document.querySelector('input[placeholder*="某个歌手"]') as HTMLInputElement, '翻唱项目');

    const picker = document.querySelector('input[aria-label="选择素材文件"]') as HTMLInputElement;
    const f = new File([HELLO], 'clip.wav', { type: 'audio/wav' });
    Object.defineProperty(picker, 'files', { value: [f], configurable: true });
    await act(async () => {
      picker.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await until(() => text().includes('等待工作机同步'));
    expect(calls.some((c) => c.path.endsWith('/runs'))).toBe(false);
    ready = true;
    await click(button('刷新'));
    await until(() => text().includes('就绪'));

    await click(button('下一步：设定'));
    await click(button('提交并开始'));
    await until(() => calls.some((c) => c.path === '/v2/tts/tasks/t1/runs'));

    expect(last('POST', '/v2/tts/tasks')!.body).toEqual({ name: '翻唱项目' });
    expect(calls.some((c) => c.method === 'PUT' && c.path === '/v2/tts/tasks/t1/files')).toBe(true);
    expect(last('POST', '/v2/tts/tasks/t1/runs')!.body).toEqual({
      target: 'cover',
      preset: 'standard',
      input_ids: ['f-up'],
      skip_steps: [],
      gate_enabled: true,
      params: {
        separate_vocals: { model: 'sep-1' },
        preview_clip: { start_seconds: 0, duration_seconds: 30 },
      },
    });
    await until(() => visibleTaskNames().includes('翻唱项目'));
  });
});

describe('关卡三分支', () => {
  test('继续 / 跳过 / 调参重试都发 control；试听走鉴权预览流', async () => {
    server(ttsRoutes({
      [STATE]: {
        json: state([task({
          files: [
            file({ id: 'f-in' }),
            file({ id: 'f-voc', name: 'vocals.wav', kind: 'output', job_id: 'j-sep' }),
            file({ id: 'f-prev', name: 'converted.wav', kind: 'output', job_id: 'j-prev' }),
          ],
        })]),
      },
      [PIPE]: { json: pipeline({ runs: [waitingRun()], schema: PREVIEW_SCHEMA }) },
      'GET /v2/tts/jobs/j-sep': { json: job({ id: 'j-sep', log: 'SEP' }) },
      'GET /v2/tts/jobs/j-prev': { json: job({ id: 'j-prev', kind: 'convert', log: 'PREVIEW' }) },
      'POST /v2/tts/runs/run-1/control': { json: waitingRun() },
    }));

    mount('/tts');
    await until(() => text().includes('旁白第一版'));
    await expandVisible();
    await until(() => text().includes('关卡等待确认'));

    const audio = document.querySelector<HTMLAudioElement>('audio[src*="f-prev/preview"]');
    expect(audio).not.toBeNull();
    expect(audio!.getAttribute('src')).toContain('/v2/tts/files/f-prev/preview');

    await click(button('继续转换'));
    await until(() => ctlBody()?.action === 'continue');
    expect(ctlBody()!).toMatchObject({
      action: 'continue', step_id: 's-prev',
    });

    await click(button('跳过试听'));
    await until(() => ctlBody()?.action === 'skip');
    expect(ctlBody()!).toMatchObject({
      action: 'skip', step_id: 's-prev',
    });

    await click(button('调整参数重试'));
    await until(() => text().includes('重新试听'));
    await click(button('重新试听'));
    await until(() => ctlBody()?.action === 'preview');
    expect(ctlBody()!).toMatchObject({
      action: 'preview',
      step_id: 's-prev',
      params: { start_seconds: 0, duration_seconds: 30 },
    });
  });
});

describe('归档与缺失模型', () => {
  test('已归档视图只显示归档项目，取消归档发 archived:false', async () => {
    server(ttsRoutes({
      [STATE]: {
        json: state([
          task({ id: 't1', name: '在办项目', files: [], jobs: [] }),
          task({ id: 't2', name: '归档项目', files: [], jobs: [] }),
        ]),
      },
      [PIPE]: { json: pipeline({ archived: ['t2'] }) },
      'POST /v2/tts/tasks/t2/archive': {},
    }));

    mount('/tts');
    await until(() => visibleTaskNames().length === 1);
    expect(visibleTaskNames()).toEqual(['在办项目']);

    await click(segButton('已归档'));
    await until(() => visibleTaskNames().length === 1 && visibleTaskNames()[0] === '归档项目');
    expect(visibleCards()[0]!.textContent).toContain('已归档');

    await expandVisible();
    await until(() => text().includes('历史作业'));
    await click(button('取消归档'));
    await until(() => calls.some((c) => c.path === '/v2/tts/tasks/t2/archive'));
    expect(last('POST', '/v2/tts/tasks/t2/archive')!.body).toEqual({ archived: false });
  });

  test('没有音色模型时明确提示并禁用提交；训练目标列出预训练底模', async () => {
    const caps: TtsCapabilities = { ...CAPS, voice: [] };
    server(ttsRoutes({ [STATE]: { json: state([], caps) } }));

    mount('/tts');
    await until(() => text().includes('＋ 新建项目'));
    await click(button('＋ 新建项目'));
    await click(document.querySelector('[data-goal="cover"]')!);
    await click(button('下一步：设定'));
    await until(() => text().includes('还没有可用的音色模型'));
    expect(button('提交并开始').disabled).toBe(true);

    await click(button('返回重选'));
    await click(document.querySelector('[data-goal="train"]')!);
    await click(button('下一步：设定'));
    await until(() => text().includes('预训练底模清单'));
    expect(text()).toContain('基础底模');
    expect(text()).toContain('44100 Hz');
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
});

test('上传保留未提交草稿，改选目标不新建项目，也不发运行请求', async () => {
  let staged = false;
  const draft = task({ id: 'new-project', name: '跨目标验收', jobs: [], status: 'draft' });
  server(ttsRoutes({
    [STATE]: () => ({ json: state(staged ? [{ ...draft, files: [file({ ready: false })] }] : []) }),
    [PIPE]: { json: pipeline({ schema: PREVIEW_SCHEMA }) },
    'POST /v2/tts/tasks': { json: { ...draft, files: [] } },
    'PUT /v2/tts/tasks/new-project/files': () => {
      staged = true;
      return { json: file({ ready: false }) };
    },
  }));
  mount('/tts');
  await until(() => text().includes('新建项目'));
  await click(button('＋ 新建项目'));
  await click(document.querySelector('[data-goal="cover"]')!);
  await typeInto(document.querySelector('input[placeholder="例如：某个歌手的三首歌"]')!, '跨目标验收');
  const input = document.querySelector('input[aria-label="选择素材文件"]') as HTMLInputElement;
  const source = new File([HELLO], 'clip.wav', { type: 'audio/wav' });
  await act(async () => {
    Object.defineProperty(input, 'files', { value: [source] });
    input.dispatchEvent(new Event('change', { bubbles: true }));
  });
  await until(() => text().includes('等待工作机同步'));
  expect(calls.filter((item) => item.method === 'POST' && item.path === '/v2/tts/tasks')).toHaveLength(1);
  await click(button('下一步：设定'));
  expect((button('提交并开始') as HTMLButtonElement).disabled).toBe(true);
  await click(button('1 目标'));
  const vocals = [...document.querySelectorAll('[role="radio"]')].find((el) => el.textContent?.includes('只处理人声'));
  await click(vocals!);
  expect(text()).toContain('clip.wav');
  expect(calls.some((item) => item.method === 'POST' && item.path.endsWith('/runs'))).toBe(false);
  await click(button('取消'));
  expect(text()).toContain('跨目标验收');
  expect(text()).not.toContain('新建项目草稿');
});

test('历史产物的下载校验失败时不确认服务器暂存', async () => {
  server(ttsRoutes({
    [STATE]: { json: state([task({ files: [file({ id: 'o1', name: 'out.wav', kind: 'output', size: 8 })] })]) },
    'GET /v2/tts/files/o1/download': { raw: 'tampered' },
    'POST /v2/tts/files/o1/ack': { json: { ok: true } },
  }));
  mount('/tts');
  await until(() => text().includes('旁白第一版'));
  await expandVisible();
  await click(button('下载'));
  await until(() => text().includes('下载大小或 SHA-256 校验失败'));
  expect(text()).not.toContain('已交给浏览器保存');
  expect(calls.some((item) => item.path.endsWith('/ack'))).toBe(false);
});
