/** 格式转换页：批次上传、任务卡与保存确认。 */
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { button, calls, cleanup, click, mount, ownerRoutes, server, text, until } from './harness';

const CAPS = {
  inputs: { audio: ['mp3', 'm4a', 'flac'], video: ['mp4', 'mkv'] },
  outputs: { audio: ['m4a', 'mp3', 'flac', 'wav', 'ogg'], video: ['mp4', 'mkv', 'webm', 'm4a', 'mp3', 'flac', 'wav'] },
  limits: {
    max_input_bytes: 500_000_000,
    max_sources: 1000,
    max_output_bytes: 2 * 1024 ** 3,
    max_total_output_bytes: 3 * 1024 ** 3,
    max_duration_seconds: 10800,
    max_formats: 6,
    max_active_jobs: 3,
    concurrency: 1,
    timeout_seconds: 1800,
  },
  ttl_seconds: 86400,
};

const NOW = Math.floor(Date.now() / 1000);
const JOB = {
  id: 7,
  source_name: '示例歌曲.mp3',
  input_ext: 'mp3',
  media_type: 'audio',
  bytes: 2048,
  duration_sec: 3,
  status: 'done',
  stage: '',
  formats: ['mp3', 'flac'],
  sources: [{ id: 1, name: "示例歌曲.mp3", media_type: "audio", bytes: 2048 }],
  outputs: [
    { id: 1, source_id: 1, format: 'mp3', media_type: 'audio', name: '示例歌曲（mp3）.mp3', bytes: 1024, sha256: 'a'.repeat(64) },
    { id: 2, source_id: 1, format: 'flac', media_type: 'audio', name: '示例歌曲（flac）.flac', bytes: 2048, sha256: 'b'.repeat(64) },
  ],
  done_count: 2,
  total_count: 2,
  error_code: null,
  error_detail: null,
  ttl_seconds: 86400,
  expires_at: NOW + 86_400,
  acked_at: null,
  created_at: NOW,
  started_at: NOW,
  finished_at: NOW,
};

beforeEach(() => {
  vi.spyOn(window, 'scrollTo').mockImplementation(() => undefined);
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const input = () => document.querySelector<HTMLInputElement>('input[type=file]')!;
const target = () => document.querySelector<HTMLButtonElement>('button[aria-label="输出格式"]')!;
const options = () => Array.from(document.querySelectorAll('[role=option]'));
const cards = () => Array.from(document.querySelectorAll<HTMLElement>('.convert-job'));
const expand = (card: HTMLElement) => card.querySelector<HTMLButtonElement>('.convert-expand')!;

async function openPage(items: object[] = [], extra: Parameters<typeof ownerRoutes>[0] = {}, caps = CAPS) {
  server(ownerRoutes({
    'GET /v2/convert/capabilities': { json: caps },
    'GET /v2/convert': { json: { items } },
    ...extra,
  }));
  mount('/convert');
  await until(() => !!target());
}

async function chooseFiles(...files: File[]) {
  Object.defineProperty(input(), 'files', { configurable: true, value: files });
  input().dispatchEvent(new Event('change', { bubbles: true }));
  await until(() => true);
}

const file = (name: string) => new File(['data'], name);

describe('格式转换页', () => {
  test('空状态禁用目标和开始按钮，能力约束及清理规则来自服务端', async () => {
    await openPage([], {}, { ...CAPS, ttl_seconds: 7200 });
    expect(target().disabled).toBe(true);
    expect(text()).toContain('输出格式：');
    expect(target().textContent).toContain('先选择文件');
    expect(button('开始转换 · 0 个文件').disabled).toBe(true);
    expect(input().multiple).toBe(true);
    expect(input().hidden).toBe(true);
    expect(input().accept).toBe('.mp3,.m4a,.flac,.mp4,.mkv');
    expect(text()).toContain('2 小时');
    expect(text()).toContain('单次合计 ≤ 500 MB · 最多 1000 个文件 · 单个时长 ≤ 3:00:00');
    expect(text()).toContain('首次确认保存成功后');
    expect(text()).not.toContain('支持的输入扩展与目标');
    expect(document.querySelector('.convert-jobs')).toBeNull();
  });

  test.each([
    ['纯音频', ['a.mp3'], CAPS.outputs.audio],
    ['纯视频', ['b.mkv'], CAPS.outputs.video],
    ['混合', ['a.mp3', 'b.mkv'], ['m4a', 'mp3', 'flac', 'wav']],
  ])('%s批次列出对应目标', async (kind, names, outputs) => {
    await openPage();
    await chooseFiles(...names.map(file));
    await click(target());
    expect(options().map((option) => option.textContent)).toEqual(outputs.map((format) => `.${format}`));
    expect(options().filter((option) => option.getAttribute('aria-selected') === 'true')).toHaveLength(1);
    expect(text().includes('只列出共同支持的音频格式')).toBe(kind === '混合');
    expect(button(`开始转换 · ${names.length} 个文件`).disabled).toBe(false);
  });

  test('输出格式菜单在页面滚动时保留，最后一项仍可选中', async () => {
    await openPage();
    await chooseFiles(file('a.mp4'));
    await click(target());
    window.dispatchEvent(new Event('scroll'));
    await until(() => true);
    expect(target().getAttribute('aria-expanded')).toBe('true');
    await click(options().at(-1)!);
    expect(target().textContent).toContain('.wav');
  });

  test('继续追加文件，拒绝不支持的文件，并只剔除已经不适用的目标', async () => {
    await openPage([], {}, { ...CAPS, limits: { ...CAPS.limits, max_formats: 2 } });
    await chooseFiles(file('b.mkv'));
    await click(target());
    await click(options().find((option) => option.textContent === '.flac')!);
    expect(target().textContent).toContain('.mp4 · .flac');
    const unavailable = options().find((option) => option.textContent === '.wav')!;
    expect(unavailable.getAttribute('aria-disabled')).toBe('true');
    await click(unavailable);
    await chooseFiles(file('a.mp3'), file('bad.txt'));
    expect(text()).toContain('已选 2 个文件');
    expect(text()).toContain('bad.txt 不支持');
    expect(target().textContent).toContain('.flac');
    expect(target().textContent).not.toContain('.mp4');
    await click(document.querySelector('button[aria-label="移除 b.mkv"]')!);
    expect(text()).toContain('已选 1 个文件');
    expect(target().textContent).toContain('.flac');
  });

  test('大于 500 MB 时显示红色额度，并禁用提交', async () => {
    await openPage();
    const large = file('large.mp3');
    Object.defineProperty(large, 'size', { value: 500_000_001 });
    await chooseFiles(large);
    expect(text()).toContain('单次上传的文件总大小超过 500 MB');
    expect(document.querySelector('.convert-quota.over')).not.toBeNull();
    expect(button('开始转换 · 1 个文件').disabled).toBe(true);
  });

  test('大于 1000 个文件时显示提示，并禁用提交', async () => {
    await openPage();
    await chooseFiles(...Array.from({ length: 1001 }, (_, index) => file(`source-${index}.wav.mp3`)));
    expect(text()).toContain('单次最多选择 1000 个源文件');
    expect(button('开始转换 · 1001 个文件').disabled).toBe(true);
  });

  test('过期、确认保存及已到期的任务都不显示，任务区随之隐藏', async () => {
    await openPage([
      { ...JOB, status: 'expired' },
      { ...JOB, id: 8, acked_at: NOW },
      { ...JOB, id: 9, expires_at: NOW - 1 },
    ]);
    expect(document.querySelector('.convert-jobs')).toBeNull();
  });

  test('按创建时间倒序，每张任务卡可独立展开与收起', async () => {
    await openPage([JOB, { ...JOB, id: 9, created_at: NOW + 1 }]);
    const [newer, older] = cards();
    expect(expand(newer!).getAttribute('aria-controls')).toBe('convert-task-9');
    expect(expand(older!).textContent).toContain('展开');
    await click(expand(newer!));
    await click(expand(older!));
    expect(expand(newer!).getAttribute('aria-expanded')).toBe('true');
    expect(expand(older!).textContent).toContain('收起');
    await click(expand(newer!));
    expect(expand(newer!).textContent).toContain('展开');
    expect(expand(older!).getAttribute('aria-expanded')).toBe('true');
  });

  test('单任务默认展开，默认只勾结果，组状态与保存按钮随勾选变化', async () => {
    await openPage([{ ...JOB, expires_at: NOW + 1800 }]);
    expect(cards()).toHaveLength(1);
    expect(expand(cards()[0]!).getAttribute('aria-expanded')).toBe('true');
    expect(text()).toContain('约 30 分钟后删除，请尽快下载');
    const source = document.querySelector<HTMLInputElement>('input[aria-label="示例歌曲.mp3"]')!;
    const group = document.querySelector<HTMLInputElement>('input[aria-label="全选转换结果"]')!;
    const first = document.querySelector<HTMLInputElement>('input[aria-label="示例歌曲（mp3）.mp3"]')!;
    expect(source.checked).toBe(false);
    expect(group.checked).toBe(true);
    expect(button('打包保存 2 个文件').disabled).toBe(false);
    await click(first);
    expect(group.indeterminate).toBe(true);
    expect(button('保存').disabled).toBe(false);
    await click(document.querySelector('input[aria-label="示例歌曲（flac）.flac"]')!);
    expect(button('保存').disabled).toBe(true);
    await click(group);
    expect(group.checked).toBe(true);
    expect(button('打包保存 2 个文件').disabled).toBe(false);
  });

  test('失败任务仍展示失败原因并可重试', async () => {
    await openPage([{ ...JOB, status: 'failed', error_detail: '示例转换失败', expires_at: null }], {
      'POST /v2/convert/7/retry': { json: JOB },
    });
    expect(text()).toContain('示例转换失败');
    await click(button('重试'));
    expect(calls.some((call) => call.method === 'POST' && call.path === '/v2/convert/7/retry')).toBe(true);
  });
});
