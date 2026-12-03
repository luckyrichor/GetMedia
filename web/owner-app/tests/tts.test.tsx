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
  choose,
  cleanup,
  click,
  mount,
  ownerRoutes,
  server,
  text,
  until,
  type Reply,
} from './harness';
import { mergeSeparation } from '../src/pages/tts-models';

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

function fileRow(name: string): HTMLElement {
  const row = Array.from(document.querySelectorAll<HTMLElement>('.tts-file-row'))
    .find((el) => el.textContent?.includes(name));
  if (!row) throw new Error(`找不到文件行：${name}`);
  return row;
}

function rowButton(name: string, label: string): HTMLButtonElement {
  const el = Array.from(fileRow(name).querySelectorAll<HTMLButtonElement>('button'))
    .find((b) => b.getAttribute('aria-label') === label || b.textContent?.trim() === label);
  if (!el) throw new Error(`文件行 ${name} 没有按钮：${label}`);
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
  test('细状态栏保留 Worker/GPU/队列/缓存/能力；搜索与序号不因隐藏而改变', async () => {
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
    expect(text()).toContain('运行 0 · 等待确认 0');
    expect(text()).toContain('共 2 个 · 当前显示 2 个');

    await click(button('能力与模型库'));
    await until(() => text().includes('基础底模'));

    const search = document.querySelector('input[aria-label="搜索项目名"]') as HTMLInputElement;
    await typeInto(search, 'episode');
    expect(visibleTaskNames()).toEqual(['Episode Intro']);
    const ids = () => Array.from(document.querySelectorAll('.tts-short-id'))
      .filter((el) => !(el.closest('li.job') as HTMLElement)?.hidden)
      .map((el) => el.textContent?.trim());
    expect(ids()).toEqual(['#t2']);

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
    expect(rowButton('source.wav', '下载')).toBeTruthy();
    expect(rowButton('result.wav', '下载')).toBeTruthy();
    expect(rowButton('old.wav', '重新获取')).toBeTruthy();
    expect(text()).not.toContain(taskId.slice(0, 8));
    expect(text()).not.toContain(jobId.slice(0, 8));
    expect(text()).not.toContain('任务类型');
    expect(text()).not.toContain('加入队列');

    await click(button('日志'));
    await until(() => text().includes('TRAIN-LOG'));
    expect(text()).not.toContain('succeeded');

    await click(rowButton('result.wav', '下载'));
    await until(() => text().includes('已交给浏览器保存：result.wav'));
    expect(calls.some((c) => c.path.endsWith('/ack'))).toBe(false);
    await click(button('确认已保存，清理服务器缓存'));
    await until(() => calls.some((c) => c.path === '/v2/tts/files/f-out/ack'));
    expect(last('POST', '/v2/tts/files/f-out/ack')!.body).toEqual({ size: 5, sha256: HELLO_SHA });

    await click(rowButton('old.wav', '重新获取'));
    await until(() => calls.some((c) => c.path === '/v2/tts/files/f-restore/restore'));
    await until(() => text().includes('已请求取回「old.wav」。'));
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

    expect(button('下一步：流程与参数').disabled).toBe(true);
    expect(text()).toContain('先选择至少一个要上传的素材文件');
    await click(button('上一步'));

    await click(document.querySelector('[data-goal="cover"]')!);
    const nameInput = document.querySelector('input[placeholder*="某个歌手"]') as HTMLInputElement;
    expect(nameInput.value).toBe('草稿项目');

    expect(button('下一步：流程与参数').disabled).toBe(true);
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

    await click(button('下一步：流程与参数'));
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
    expect(text()).toContain('共 2 个 · 当前显示 1 个');

    await click(segButton('已归档'));
    await until(() => visibleTaskNames().length === 1 && visibleTaskNames()[0] === '归档项目');
    expect(visibleCards()[0]!.textContent).toContain('已归档');

    await expandVisible();
    await until(() => text().includes('历史作业'));
    const history = document.querySelector('.tts-history-block') as HTMLDetailsElement;
    await act(async () => { history.open = true; history.dispatchEvent(new Event('toggle')); });
    await click(button('取消归档'));
    await until(() => calls.some((c) => c.path === '/v2/tts/tasks/t2/archive'));
    expect(last('POST', '/v2/tts/tasks/t2/archive')!.body).toEqual({ archived: false });
  });

  test('没有音色模型时明确提示并禁用提交；训练目标列出预训练底模', async () => {
    const caps: TtsCapabilities = { ...CAPS, voice: [] };
    server(ttsRoutes({
      [STATE]: { json: state([task({ files: [file({ id: 'f-in', name: 'clip.wav' })] })], caps) },
      [PIPE]: { json: pipeline({ schema: PREVIEW_SCHEMA }) },
    }));

    mount('/tts');
    await until(() => text().includes('旁白第一版'));
    await expandVisible();
    await click(button('开始新目标'));
    await click(document.querySelector('[data-goal="cover"]')!);
    await choose('输入素材', 'clip.wav');
    await click(button('下一步：流程与参数'));
    await until(() => text().includes('还没有可用的音色模型'));
    expect(button('开始处理').disabled).toBe(true);

    await click(button('返回重选'));
    await click(document.querySelector('[data-goal="train"]')!);
    await click(button('下一步：流程与参数'));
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
  await click(button('下一步：流程与参数'));
  expect((button('提交并开始') as HTMLButtonElement).disabled).toBe(true);
  await click(document.querySelectorAll<HTMLButtonElement>('.tts-stepper-btn')[0]!);
  const vocals = [...document.querySelectorAll('[role="radio"]')].find((el) => el.textContent?.includes('只处理人声'));
  await click(vocals!);
  expect(text()).toContain('clip.wav');
  expect(calls.some((item) => item.method === 'POST' && item.path.endsWith('/runs'))).toBe(false);
  await click(button('取消'));
  expect(text()).toContain('跨目标验收');
  expect(text()).not.toContain('新建项目草稿');
});

test('历史产物的下载校验失败时不确认服务器缓存', async () => {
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

test('ready+staged 的素材与产物都能下载；ready 未缓存取回、未就绪重试；仅元数据不伪造入口', async () => {
  server(ttsRoutes({
    [STATE]: {
      json: state([task({
        files: [
          file({ id: 'in-staged', name: 'source.mp4', kind: 'input', ready: true, staged: true }),
          file({ id: 'in-remote', name: 'source.wav', kind: 'input', ready: true, staged: false }),
          file({ id: 'in-retry', name: 'source.zip', kind: 'input', ready: false, staged: true, transfer_error: 'connection reset' }),
          file({ id: 'out-staged', name: 'mix.wav', kind: 'output', ready: true, staged: true }),
          file({ id: 'out-remote', name: 'old.wav', kind: 'output', ready: true, staged: false }),
          file({ id: 'meta', name: 'big.wav', kind: 'output', ready: true, staged: false, windows_only: true }),
        ],
        jobs: [],
      })]),
    },
    'GET /v2/tts/files/in-staged/download': { raw: HELLO },
    'POST /v2/tts/files/in-staged/ack': { json: { ok: true } },
    'POST /v2/tts/files/in-remote/restore': {},
    'POST /v2/tts/files/in-retry/restore': {},
    'POST /v2/tts/files/out-remote/restore': {},
  }));

  mount('/tts');
  await until(() => text().includes('旁白第一版'));
  await expandVisible();
  await until(() => text().includes('原始素材'));

  expect(rowButton('source.mp4', '下载')).toBeTruthy();
  expect(rowButton('成品', '下载')).toBeTruthy();
  expect(rowButton('source.wav', '重新获取')).toBeTruthy();
  expect(rowButton('old.wav', '重新获取')).toBeTruthy();
  expect(rowButton('source.zip', '重试')).toBeTruthy();

  // 原生 title 有延迟，改用 TTS 自己的纯 CSS 气泡；aria-label 仍在。
  expect(rowButton('source.mp4', '下载').getAttribute('title')).toBeNull();
  expect(rowButton('source.mp4', '下载').parentElement?.querySelector('.tts-tip-bubble')?.textContent)
    .toBe('下载');
  expect(rowButton('source.wav', '试听').getAttribute('title')).toBeNull();
  expect(rowButton('source.wav', '试听').parentElement?.querySelector('.tts-tip-bubble')?.textContent)
    .toBe('试听');

  const meta = fileRow('big.wav');
  expect(meta.textContent).toContain('仅元数据');
  expect(Array.from(meta.querySelectorAll('button'))
    .some((item) => ['下载', '重新获取', '重试'].includes(item.getAttribute('aria-label') ?? '')))
    .toBe(false);

  await click(rowButton('source.mp4', '下载'));
  await until(() => text().includes('已交给浏览器保存：source.mp4'));
  await click(button('确认已保存，清理服务器缓存'));
  await until(() => calls.some((c) => c.path === '/v2/tts/files/in-staged/ack'));
  expect(last('POST', '/v2/tts/files/in-staged/ack')!.body).toEqual({ size: 5, sha256: HELLO_SHA });

  await click(rowButton('source.wav', '重新获取'));
  await until(() => calls.some((c) => c.path === '/v2/tts/files/in-remote/restore'));
  await until(() => text().includes('已请求取回「source.wav」。'));

  await click(rowButton('source.zip', '重试'));
  await until(() => calls.some((c) => c.path === '/v2/tts/files/in-retry/restore'));

  await click(rowButton('old.wav', '重新获取'));
  await until(() => calls.some((c) => c.path === '/v2/tts/files/out-remote/restore'));
});

test('分离目录：已安装优先，按实有文件名 / 标签去重，未下载项不混进 caps', () => {
  const rows = mergeSeparation([
    {
      id: 'm1', label: 'ModelA.onnx', stems: ['vocals'], architecture: 'MDX',
      files: [{ name: 'ModelA.onnx', bytes: 10, role: 'weight' }],
    },
    { id: 'm2', label: 'Friendly Voice', stems: [] },
  ], [
    { file: 'ModelA.onnx', label: '重复的文件名', architecture: 'MDX' },
    { file: 'other.bin', label: 'Friendly Voice', architecture: 'VR' },
    { file: 'new.onnx', label: 'New model', architecture: 'MDX' },
  ]);

  expect(rows.map((row) => `${row.installed}:${row.file}`)).toEqual([
    'true:ModelA.onnx', 'true:Friendly Voice', 'false:new.onnx',
  ]);
  expect(rows.filter((row) => !row.installed).map((row) => row.label)).toEqual(['New model']);
});

test('模型库三组共用分页：默认 10、下一页与每页 5，刷新后页码不乱跳', async () => {
  const separation = Array.from({ length: 12 }, (_, i) => ({
    id: `s${i}`, label: `Sep ${i + 1}`, stems: ['vocals'], architecture: 'VR',
    files: [{ name: `sep-${i}.onnx`, bytes: 1, role: 'weight' }],
  }));
  const voice = Array.from({ length: 12 }, (_, i) => ({ id: `v${i}`, label: `Voice ${i + 1}`, index: true }));
  const pretrained = Array.from({ length: 12 }, (_, i) => ({
    id: `p${i}`, label: `Base ${i + 1}`, sample_rate: 40000, architecture: 'HiFi-GAN',
    g_present: true, d_present: true, compatible: true,
  }));
  server(ttsRoutes({
    [STATE]: { json: state([], { ...CAPS, separation, voice, pretrained }) },
  }));

  mount('/tts');
  await until(() => text().includes('RTX 4090'));
  await click(button('能力与模型库'));
  await until(() => text().includes('Sep 10'));

  const table = document.querySelectorAll('.tts-model-table')[0] as HTMLElement;
  const rows = () => table.querySelectorAll('.tts-model-row:not(.tts-model-head)');
  const firstRow = () => rows()[0]?.textContent ?? '';
  expect(rows()).toHaveLength(10);

  await click(button('下一页'));
  await until(() => firstRow().includes('Sep 11'));
  expect(rows()).toHaveLength(2);

  await click(button('刷新'));
  await until(() => firstRow().includes('Sep 11'));

  await choose('每页显示条数', '5 条');
  await until(() => firstRow().includes('Sep 1') && rows().length === 5);
});

test('三张模型表都有序号，翻页后从页码偏移继续', async () => {
  const separation = Array.from({ length: 12 }, (_, i) => ({
    id: `s${i}`, label: `Sep ${i + 1}`, stems: ['vocals'], architecture: 'VR',
    files: [{ name: `sep-${i}.onnx`, bytes: 1, role: 'weight' }],
  }));
  const voice = Array.from({ length: 12 }, (_, i) => ({ id: `v${i}`, label: `Voice ${i + 1}`, index: true }));
  const pretrained = Array.from({ length: 12 }, (_, i) => ({
    id: `p${i}`, label: `Base ${i + 1}`, sample_rate: 40000, architecture: 'HiFi-GAN',
    g_present: true, d_present: true, compatible: true,
  }));
  server(ttsRoutes({
    [STATE]: { json: state([], { ...CAPS, separation, voice, pretrained }) },
  }));
  mount('/tts');
  await until(() => text().includes('RTX 4090'));
  await click(button('能力与模型库'));
  await until(() => text().includes('Sep 10'));

  const tables = document.querySelectorAll<HTMLElement>('.tts-model-table');
  const serials = (index: number) => Array.from(
    tables[index]?.querySelectorAll('.tts-model-row:not(.tts-model-head)') ?? [],
  ).map((row) => row.querySelector('[data-label="序号"]')?.textContent?.trim() ?? '');

  expect(serials(0)).toEqual(['1', '2', '3', '4', '5', '6', '7', '8', '9', '10']);
  expect(serials(1)[0]).toBe('1');
  expect(serials(2)[0]).toBe('1');

  await click(button('下一页'));
  await until(() => text().includes('Sep 11'));
  expect(serials(0).slice(0, 2)).toEqual(['11', '12']);
  expect(serials(0)).toHaveLength(2);
});

test('模型下载：真实字节与百分比、校验中无假进度、只提交 kind/key', async () => {
  const caps: TtsCapabilities = { ...CAPS, model_downloads: true, separation: [], voice: [], pretrained: [] };
  const key = 'separation:MDX23C-8KFFT-InstVoc_HQ_2.ckpt';
  const pairKey = 'pretrained:Beatz Forge:32000';
  const downloads = {
    supported: true, worker_catalog_version: 3,
    items: [
      {
        id: 'd1', kind: 'separation', catalog_key: 'separation:UVR-DeNoise.pth',
        label: 'UVR DeNoise', status: 'downloading',
        downloaded_bytes: 5 * 1024 ** 2, total_bytes: 20 * 1024 ** 2,
        error: null, attempts: 1, created_at: 1, updated_at: 1, done_at: null,
      },
      {
        id: 'd2', kind: 'pretrained', catalog_key: pairKey, label: 'Beatz Forge',
        status: 'validating', downloaded_bytes: 2 * 1024 ** 2, total_bytes: null,
        error: null, attempts: 1, created_at: 2, updated_at: 2, done_at: null,
      },
    ],
    catalog: [
      { key, kind: 'separation', label: 'MDX23C', supported: true },
      { key: 'separation:UVR-DeNoise.pth', kind: 'separation', label: 'UVR DeNoise', supported: true },
      { key: pairKey, kind: 'pretrained', label: 'Beatz Forge', sample_rate: 32000, supported: true },
    ],
  };
  server(ttsRoutes({
    [STATE]: { json: state([], caps) },
    'GET /v2/tts/downloads': { json: downloads },
    'POST /v2/tts/downloads': () => {
      const body = last('POST', '/v2/tts/downloads')?.body as { kind: string; key: string };
      return {
        json: {
          id: 'd3', kind: body.kind, catalog_key: body.key, label: 'MDX23C',
          status: 'downloading', downloaded_bytes: 1024 ** 2, total_bytes: 4 * 1024 ** 2,
          error: null, attempts: 1, created_at: 3, updated_at: 3, done_at: null,
        },
      };
    },
  }));
  mount('/tts');
  await until(() => text().includes('RTX 4090'));
  await click(button('能力与模型库'));
  await until(() => text().includes('5.0 MB / 20 MB 25%'));

  expect(text()).toContain('校验中…');
  expect(text()).not.toContain('目录版本');
  expect(text()).not.toContain('Demucs v4');
  expect(text()).toContain('未知');
  // 未知总大小用 indeterminate，不把已下载字节伪装成百分比。
  const bars = Array.from(document.querySelectorAll('progress.tts-dl-bar')) as HTMLProgressElement[];
  expect(bars.some((bar) => !bar.hasAttribute('value'))).toBe(true);

  const row = Array.from(document.querySelectorAll('.tts-model-row'))
    .find((item) => item.textContent?.includes('MDX23C-InstVoc HQ 2'));
  const buttonEl = Array.from(row?.querySelectorAll('button') ?? [])
    .find((el) => el.textContent?.trim() === '下载');
  expect(buttonEl).toBeTruthy();
  await click(buttonEl!);
  await until(() => Boolean(last('POST', '/v2/tts/downloads')));
  expect(last('POST', '/v2/tts/downloads')?.body).toEqual({ kind: 'separation', key });
  await until(() => text().includes('下载中 1.0 MB / 4.0 MB 25%'));
});

test('旧工作机不请求下载接口，也不显示下载按钮', async () => {
  server(ttsRoutes({ [STATE]: { json: state([], CAPS) } }));
  mount('/tts');
  await until(() => text().includes('RTX 4090'));
  await click(button('能力与模型库'));
  await until(() => text().includes('分离模型'));

  expect(text()).not.toContain('MDX23C-InstVoc HQ 2');
  expect(document.querySelectorAll('.tts-dl-start')).toHaveLength(0);
  expect(calls.some((call) => call.path === '/v2/tts/downloads')).toBe(false);
});

describe('整体 UI 回归', () => {
  test('状态栏两条真实进度条；能力面板按用途/原始名/速度列模型，不支持底模整行置灰', async () => {
    const caps: TtsCapabilities = {
      separation: [{
        id: 'sep-1', label: 'UVR-MDX-NET-Inst_HQ_3.onnx', purpose: 'separation',
        stems: ['vocals', 'instrumental'], architecture: 'MDX-Net',
        usage_hint: '中等速度，显存视分段而定', size_bytes: 123_456_789,
        files: [{ name: 'UVR-MDX-NET-Inst_HQ_3.onnx', bytes: 123_456_789, role: 'weight' }],
      }],
      voice: [{
        id: 'v1', label: '测试音色', index: true, inference_bytes: 1_000_000,
        training_bytes: 0, total_bytes: 1_000_000,
      }],
      pretrained: [
        {
          id: 'p1', label: 'HiFi-GAN f0 40k', sample_rate: 40000, architecture: 'HiFi-GAN',
          f0: true, g_present: true, d_present: true, compatible: true,
        },
        {
          id: 'p2', label: 'RefineGAN f0 24k', sample_rate: 24000, architecture: 'RefineGAN',
          f0: true, g_present: true, d_present: false, compatible: false,
        },
      ],
      f0_methods: ['rmvpe'],
      formats: ['wav', 'mp3'],
      model_library_bytes: 222_222_222,
      disk_free_bytes: 3_333_333_333,
      min_free_bytes: 1_000,
    };
    server(ttsRoutes({
      [STATE]: {
        json: {
          worker: {
            ...WORKER,
            gpu: { name: 'RTX 4090', memory_used: 6 * 1024 ** 3, memory_total: 24 * 1024 ** 3 },
            capabilities: caps,
          },
          tasks: [],
          staging: { used: 10 * 1024 ** 2, limit: 100 * 1024 ** 2 },
        },
      },
    }));

    mount('/tts');
    await until(() => text().includes('RTX 4090'));
    expect(text()).toContain('6.0 GB / 24 GB');
    expect(document.querySelectorAll('progress[aria-label="GPU 显存占用"]').length).toBe(1);
    expect(document.querySelectorAll('progress[aria-label="缓存占用"]').length).toBe(1);

    await click(button('能力与模型库'));
    await until(() => text().includes('UVR-MDX-NET-Inst_HQ_3.onnx'));
    expect(text()).toContain('输出格式：');
    expect(text()).toContain('提人声');
    expect(text()).toContain('MDX-Net');
    expect(text()).toContain('中等速度');
    expect(text()).toContain('测试音色');
    expect(document.querySelector('.tts-model-mono')?.textContent).toContain('UVR-MDX-NET');
    expect(text()).not.toContain('RefineGAN f0 24k');
  });

  test('折叠态显示短 ID/素材数/最近结果/相对时间；六个筛选互斥且分项合计等于全部', async () => {
    const failedJob = job({ id: 'j-fail', status: 'failed', created_at: 1_800_000_500 });
    const doneJob = job({ id: 'j-done', status: 'succeeded', created_at: 1_800_000_400 });
    server(ttsRoutes({
      [STATE]: {
        json: state([
          task({ id: 't-arch', name: '归档项目', files: [], jobs: [], status: 'draft' }),
          task({ id: 't-act', name: '进行项目', files: [], jobs: [job({ id: 'j-run', status: 'running' })], status: 'running' }),
          task({ id: 't-fail', name: '失败项目', files: [], jobs: [failedJob], status: 'failed' }),
          task({ id: 't-done', name: '完成项目', files: [], jobs: [doneJob], status: 'succeeded' }),
          task({ id: 't-draft', name: '草稿项目', files: [], jobs: [], status: 'draft' }),
        ]),
      },
      [PIPE]: { json: pipeline({ archived: ['t-arch'] }) },
    }));

    mount('/tts');
    await until(() => text().includes('失败项目'));
    expect(text()).toContain('全部5');
    expect(text()).toContain('进行中1');
    expect(text()).toContain('已完成1');
    expect(text()).toContain('失败1');
    expect(text()).toContain('草稿1');
    expect(text()).toContain('已归档1');

    const failCard = visibleCards().find((el) => el.textContent?.includes('失败项目'))!;
    expect(failCard.querySelector('.tts-short-id')?.textContent).toBe('#t-fail');
    expect(failCard.textContent).toContain('最近作业：失败');
    expect(failCard.querySelector('.tts-task-meta span[title]')?.getAttribute('title')).toMatch(/^2027-/);

    const archived = visibleCards().find((el) => el.textContent?.includes('归档项目'));
    expect(archived).toBeUndefined();
    expect(text()).toContain('共 5 个 · 当前显示 4 个');

    await click(segButton('已归档'));
    await until(() => visibleTaskNames().length === 1 && visibleTaskNames()[0] === '归档项目');
    expect(visibleCards()[0]!.textContent).toContain('已归档');
  });

  test('素材/产物分组、人声伴奏相邻；试听行内展开并复用恢复接口；删除收进省略菜单', async () => {
    let staged = false;
    server(ttsRoutes({
      [STATE]: () => ({
        json: state([task({
          files: [
            file({ id: 'fi', name: 'vocals.wav', staged }),
            file({ id: 'f2', name: 'instrumental.wav', staged: false }),
            file({ id: 'fo', name: 'mix.wav', kind: 'output', staged: true }),
          ],
          jobs: [],
        })]),
      }),
      'POST /v2/tts/files/fi/restore': () => {
        staged = true;
        return {};
      },
    }));

    mount('/tts');
    await until(() => text().includes('旁白第一版'));
    await expandVisible();
    await until(() => text().includes('原始素材'));

    const groups = Array.from(document.querySelectorAll('.tts-file-group'));
    expect(groups[0]!.textContent).toContain('原始素材');
    expect(groups[0]!.querySelectorAll('.tts-file-row')[0]!.textContent).toContain('人声');
    expect(groups[0]!.querySelectorAll('.tts-file-row')[1]!.textContent).toContain('伴奏');
    expect(groups[1]!.textContent).toContain('产物');

    const preview = groups[0]!.querySelector('button[aria-label="试听"]') as HTMLButtonElement;
    await click(preview);
    await until(() => calls.some((c) => c.path === '/v2/tts/files/fi/restore'));
    await until(() => Boolean(document.querySelector('audio[aria-label="试听 人声"]')));
    expect(document.querySelector('audio[aria-label="试听 人声"]')?.getAttribute('src'))
      .toContain('/v2/tts/files/fi/preview');

    const menu = document.querySelector('button[aria-label="更多文件操作"]') as HTMLButtonElement;
    await click(menu);
    await until(() => text().includes('删除文件'));
    await click(Array.from(document.querySelectorAll('[role="menuitem"]'))
      .find((el) => el.textContent === '删除文件') as HTMLElement);
    await until(() => text().includes('删除「vocals.wav」？'));
  });

  test('历史作业默认折叠带计数；错误中文映射且原文在详情；缺失接口的重试是禁用占位', async () => {
    server(ttsRoutes({
      [STATE]: {
        json: state([task({
          files: [],
          jobs: [job({ id: 'j-bad', status: 'failed', error: 'worker restarted before the job finished' })],
        })]),
      },
    }));
    mount('/tts');
    await until(() => text().includes('旁白第一版'));
    await expandVisible();
    await until(() => text().includes('历史作业'));

    expect(text()).toContain('历史作业');
    const historyBlock = document.querySelector('.tts-history-block') as HTMLDetailsElement;
    expect(historyBlock.open).toBe(false);
    expect(historyBlock.querySelector('summary')?.textContent).toContain('1 条');
    await act(async () => {
      historyBlock.open = true;
      historyBlock.dispatchEvent(new Event('toggle'));
    });
    await until(() => text().includes('分离音轨'));
    expect(text()).toContain('工作机在任务完成前重启');
    expect(text()).toContain('原始错误');
    expect(text()).toContain('worker restarted before the job finished');
    expect(button('重试').disabled).toBe(true);
    expect(button('重试').getAttribute('title')).toContain('没有重试接口');
  });

  test('进行中的项目禁用删除并说明原因；归档项目取消归档仍可用', async () => {
    server(ttsRoutes({
      [STATE]: {
        json: state([task({ id: 't-run', name: '正在跑', files: [], jobs: [job({ id: 'j-run', status: 'running' })] })]),
      },
    }));
    mount('/tts');
    await until(() => text().includes('正在跑'));
    await expandVisible();
    await until(() => text().includes('开始新目标'));
    expect(button('删除项目').disabled).toBe(true);
    expect(button('删除项目').getAttribute('title')).toContain('完成或取消');
    expect(text()).toContain('项目还在排队或执行中，删除已禁用');
  });

  test('状态栏按分组网格排列，能力按钮独立；草稿步骤条三段且右上角可关闭', async () => {
    server(ttsRoutes({ [STATE]: { json: state([]) } }));
    mount('/tts');
    await until(() => text().includes('新建项目'));

    const grid = document.querySelector('.tts-statusbar-grid') as HTMLElement;
    expect(grid.querySelectorAll('.tts-sb')).toHaveLength(6);
    expect(grid.querySelector('.tts-models-btn')).toBeNull();
    expect(document.querySelector('.tts-statusbar-head .tts-models-btn')).toBeTruthy();

    await click(button('＋ 新建项目'));
    await until(() => text().includes('新建项目草稿'));
    expect(document.querySelectorAll('.tts-stepper-item')).toHaveLength(3);
    expect(document.querySelector('.tts-stepper-btn[aria-current="step"]')?.textContent).toContain('选择目标');

    await click(document.querySelector('button[aria-label="关闭新建项目草稿"]')!);
    expect(text()).not.toContain('新建项目草稿');
  });

  test('目标切换提示独立显示，可关闭，并在约 5 秒后自动消失且重新计时', async () => {
    server(ttsRoutes({
      [STATE]: { json: state([]) },
      [PIPE]: { json: pipeline({ schema: PREVIEW_SCHEMA }) },
    }));
    mount('/tts');
    await until(() => text().includes('新建项目'));
    await click(button('＋ 新建项目'));
    await click(document.querySelector('[data-goal="cover"]')!);

    vi.useFakeTimers();
    try {
      await click(document.querySelectorAll<HTMLButtonElement>('.tts-stepper-btn')[0]!);
      await click(document.querySelector('[data-goal="vocals"]')!);
      expect(text()).toContain('目标已更改');
      const draftBox = document.querySelector('.tts-draft') as HTMLElement;
      const flashBox = draftBox.querySelector('.tts-flash') as HTMLElement;
      const stepper = draftBox.querySelector('.tts-stepper') as HTMLElement;
      expect(flashBox.className).toContain('tts-feedback-notice');
      expect(flashBox.compareDocumentPosition(stepper) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(document.querySelector('button[aria-label="关闭提示"]')).toBeTruthy();

      await click(document.querySelector('button[aria-label="关闭提示"]')!);
      expect(text()).not.toContain('目标已更改');

      await click(document.querySelectorAll<HTMLButtonElement>('.tts-stepper-btn')[0]!);
      await click(document.querySelector('[data-goal="cover"]')!);
      await act(async () => { vi.advanceTimersByTime(3000); });
      expect(text()).toContain('目标已更改');

      await click(document.querySelectorAll<HTMLButtonElement>('.tts-stepper-btn')[0]!);
      await click(document.querySelector('[data-goal="vocals"]')!);
      await act(async () => { vi.advanceTimersByTime(3000); });
      expect(text()).toContain('目标已更改');

      await act(async () => { vi.advanceTimersByTime(2000); });
      expect(text()).not.toContain('目标已更改');
    } finally {
      vi.useRealTimers();
    }
  });

  test('顶栏只在语音合成路由显示页名，其它栏目保持原样', async () => {
    server(ttsRoutes({ [STATE]: { json: state([]) } }));
    mount('/tts');
    await until(() => text().includes('新建项目'));
    expect(document.querySelector('.top-page')?.textContent).toBe('语音合成');
    expect(document.querySelector('.top .tag.owner')).toBeNull();

    cleanup();
    server(ownerRoutes());
    mount('/');
    await until(() => text().includes('概览'));
    expect(document.querySelector('.top-page')).toBeNull();
    expect(document.querySelector('.top .tag.owner')?.textContent).toBe('管理台');
  });
});
