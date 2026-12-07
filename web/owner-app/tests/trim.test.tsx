/** 剪辑弹窗：媒体库、单个提取、批量提取三处共用同一套交互。
 *
 *  jsdom 没有布局，也没有指针捕获，所以画布用例里手动给一个 800×96 的盒子
 *  （`getBoundingClientRect`），并把 `setPointerCapture` 打成空函数——
 *  这两处是测试环境的缺口，不是被测代码在将就。
 */
import { act } from 'preact/test-utils';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, test, vi } from 'vitest';
import { button, calls, cleanup, click, mount, ownerRoutes, server, text, until } from './harness';
import { prefetchTrim } from '../src/trim-host';

function track(id: number, over: Record<string, unknown> = {}) {
  return {
    id,
    media_type: 'audio' as const,
    platform: 'bilibili',
    video_id: `BV000${id}`,
    page: 1,
    title: `曲目 ${id}`,
    uploader: '某个 UP 主',
    duration_sec: 204,
    cover_url: null,
    source_url: 'https://example.invalid/v',
    storage: 'archive' as const,
    bytes: 1024 * 1024,
    pinned: false,
    deleted: false,
    updated_seq: id,
    created_at: 1_800_000_000 + id,
    updated_at: 1_800_000_000 + id,
    cache_expires_at: null,
    has_file: true,
    ...over,
  };
}

function job(over: Record<string, unknown> = {}) {
  return {
    id: 7,
    status: 'queued',
    stage: '',
    mode: 'copy',
    media_type: 'audio',
    title: '曲目 1（剪辑）',
    bytes: 0,
    duration_sec: null,
    result_track_id: null,
    error_code: null,
    error_detail: null,
    created_at: 1_800_000_000,
    started_at: null,
    finished_at: null,
    ...over,
  };
}

const LIST = 'GET /v2/tracks?since_seq=0&limit=500';

const dialog = () => document.querySelector('.modal');
const dialogText = () => dialog()?.textContent ?? '';

function dialogButton(label: string): HTMLButtonElement {
  const b = Array.from(document.querySelectorAll('.modal button'))
    .find((x) => (x.textContent || '').trim() === label);
  if (!b) {
    throw new Error(`弹窗上没有「${label}」（有：${
      Array.from(document.querySelectorAll('.modal button')).map((x) => x.textContent).join('|')}）`);
  }
  return b as HTMLButtonElement;
}

/** 某一行的行内按钮（行内还有「播放」「下载」「删除」，不能只按文字找）。
 *  媒体库的行是 `div.track-row`，两个提取页是表格行，两种都认。 */
async function rowAction(title: string, label: string) {
  const row = Array.from(document.querySelectorAll('tr, .track-row'))
    .find((r) => (r.textContent || '').includes(title));
  if (!row) throw new Error(`找不到行：${title}`);
  const b = Array.from(row.querySelectorAll('button'))
    .find((x) => (x.textContent || '').trim() === label);
  if (!b) throw new Error(`行「${title}」上没有「${label}」`);
  await click(b);
}

const batchButton = (label: string) => {
  const b = Array.from(document.querySelectorAll('.selectbar button'))
    .find((x) => (x.textContent || '').trim() === label);
  if (!b) throw new Error(`批量条上没有「${label}」`);
  return b as HTMLButtonElement;
};

/** 单选/勾选框按标签文字找（`.trim-radio` 里那三个）。 */
async function toggle(label: string, on = true) {
  const wrap = Array.from(document.querySelectorAll('.trim-radio'))
    .find((l) => (l.textContent || '').includes(label));
  if (!wrap) throw new Error(`找不到「${label}」`);
  const input = wrap.querySelector('input') as HTMLInputElement;
  await act(async () => {
    input.checked = on;
    input.dispatchEvent(new Event('change', { bubbles: true }));
  });
}

async function typeInto(el: Element, value: string) {
  await act(async () => {
    (el as HTMLInputElement).value = value;
    el.dispatchEvent(new Event('input', { bubbles: true }));
  });
}

async function blur(el: Element) {
  await act(async () => {
    el.dispatchEvent(new Event('blur', { bubbles: false }));
  });
}

const timeInput = (label: string) => document.querySelector(`input[aria-label="${label}"]`) as HTMLInputElement;

const posted = () => calls.filter((c) => c.method === 'POST' && c.path === '/v2/trim').map((c) => c.body as any);

/** 画布：800 宽的盒子 + 空实现的指针捕获。 */
function stubCanvas() {
  const rect = {
    left: 0, top: 0, right: 800, bottom: 96, width: 800, height: 96, x: 0, y: 0,
    toJSON: () => ({}),
  };
  HTMLCanvasElement.prototype.getBoundingClientRect = () => rect as DOMRect;
  if (!Element.prototype.setPointerCapture) {
    Element.prototype.setPointerCapture = () => undefined;
  }
}

async function pointer(type: 'pointerdown' | 'pointerup', x: number) {
  const cv = document.querySelector('.trim-canvas') as HTMLCanvasElement;
  await act(async () => {
    cv.dispatchEvent(new MouseEvent(type, { clientX: x, bubbles: true }));
  });
}

// 剪辑弹窗现在是按需 chunk：先把模块预热进缓存。否则第一条用例的 2s 超时会耗在
// Vite 现场编译这 19 KB 上——那是测试环境的一次性成本，不是被测行为。
beforeAll(async () => { await prefetchTrim(); });

beforeEach(() => {
  vi.spyOn(window, 'scrollTo').mockImplementation(() => undefined);
  stubCanvas();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('剪辑弹窗', () => {
  test('默认整段保留：提交另存为新条目，跑完提示并刷新列表', async () => {
    server(ownerRoutes({
      [LIST]: { json: { items: [track(1)], count: 1 } },
      'GET /v2/trim/waveform': { json: { available: true, buckets: [10, 800, 400], duration_sec: 204, cached: false, format: 'm4a' } },
      'POST /v2/trim': { json: job() },
      'GET /v2/trim/7': { json: job({ status: 'done', duration_sec: 204, bytes: 900, result_track_id: 9 }) },
    }));
    mount('/library');
    await until(() => text().includes('曲目 1'));

    await rowAction('曲目 1', '剪辑');
    await until(() => dialog() !== null);
    expect(dialogText()).toContain('剪辑音频');
    expect(dialogText()).toContain('曲目 1');
    // 单个文件没有「逐个改名」那套序号与总数
    expect(document.querySelector('.trim-title-no')).toBeNull();

    // 拿到时长后默认「整段保留」，两个时间框就是全长
    await until(() => dialogText().includes('片段 1'));
    expect(timeInput('第几段起点').value).toBe('00:00.000');
    expect(timeInput('第几段终点').value).toBe('03:24.000');
    expect(dialogText()).toContain('剪掉 00:00.000');

    await click(dialogButton('开始剪辑'));
    await until(() => (document.querySelector('.trim-progress-row')?.textContent || '').includes('完成'), 5000);

    expect(posted()).toEqual([{
      source: { kind: 'track', track_id: 1 },
      segments: [[0, 204_000]],
      precise: false,
      mode: 'copy',
      title: '曲目 1（剪辑）',
      // 默认只勾源文件那个容器
      formats: ['m4a'],
    }]);

    const before = calls.filter((c) => c.method === 'GET' && c.path === '/v2/tracks').length;
    await click(dialogButton('完成'));
    await until(() => dialog() === null);
    expect(text()).toContain('已剪辑 1 个文件');
    // 另存会产生新条目，关窗后要重新拉一次列表才看得到
    expect(calls.filter((c) => c.method === 'GET' && c.path === '/v2/tracks').length).toBeGreaterThan(before);
  });

  test('视频：可以选精确重编码与覆盖源文件', async () => {
    server(ownerRoutes({
      [LIST]: {
        json: { items: [track(2, { media_type: 'video', duration_sec: 60 })], count: 1 },
      },
      'GET /v2/trim/waveform': { json: { available: true, buckets: [], duration_sec: 60, cached: false, format: 'mp4' } },
      'POST /v2/trim': { json: job({ id: 8, media_type: 'video', mode: 'overwrite' }) },
      'GET /v2/trim/8': { json: job({ id: 8, status: 'done', media_type: 'video', mode: 'overwrite' }) },
    }));
    mount('/library');
    await until(() => text().includes('视频1'));
    // 媒体库默认停在「音频」页签，视频条目要点过去才看得见
    await click(button('视频1'));
    await until(() => text().includes('曲目 2'));

    await rowAction('曲目 2', '剪辑');
    await until(() => dialogText().includes('片段 1'));

    // 视频才有「精确到帧」；音频没有这一项
    await toggle('精确到帧');
    await toggle('覆盖原文件');
    await click(dialogButton('开始剪辑'));
    await until(() => (document.querySelector('.trim-progress-row')?.textContent || '').includes('完成'), 5000);

    expect(posted()[0]).toMatchObject({
      source: { kind: 'track', track_id: 2 },
      precise: true,
      mode: 'overwrite',
      segments: [[0, 60_000]],
    });
  });

  test('剪辑保存阶段版本过期：明确显示失败，并且不会自动另存', async () => {
    server(ownerRoutes({
      [LIST]: { json: { items: [track(1)], count: 1 } },
      'GET /v2/trim/waveform': { json: { available: true, buckets: [], duration_sec: 60, cached: false, format: 'm4a' } },
      'POST /v2/trim': { json: job({ id: 23, mode: 'overwrite' }) },
      'GET /v2/trim/23': { json: job({
        id: 23, mode: 'overwrite', status: 'failed', result_track_id: null,
        error_code: 'track_version_conflict', error_detail: '云端条目已变化，请重新打开',
      }) },
    }));
    mount('/library');
    await until(() => text().includes('曲目 1'));
    await rowAction('曲目 1', '剪辑');
    await until(() => dialogText().includes('片段 1'));
    await toggle('覆盖原文件');
    await click(dialogButton('开始剪辑'));

    await until(() => dialogText().includes('完成 0 个，失败 1 个'), 5000);
    expect(dialogText()).toContain('云端条目已变化，请重新打开');
    expect(posted()).toHaveLength(1);
    expect(posted()[0]).toMatchObject({ mode: 'overwrite', expected_seq: 1 });
  });

  test('仅元数据（服务器没文件）：只能另存，覆盖那一项是灰的', async () => {
    server(ownerRoutes({
      [LIST]: {
        json: {
          items: [track(3, { has_file: false, storage: 'metadata', bytes: 0 })],
          count: 1,
        },
      },
      'GET /v2/trim/waveform': { json: { available: false, buckets: [], duration_sec: null, cached: false, format: null } },
    }));
    mount('/library');
    await until(() => text().includes('曲目 3'));

    await rowAction('曲目 3', '剪辑');
    await until(() => dialog() !== null);

    const wrap = Array.from(document.querySelectorAll('.trim-radio'))
      .find((l) => (l.textContent || '').includes('覆盖原文件'))!;
    expect(wrap.className).toContain('off');
    expect((wrap.querySelector('input') as HTMLInputElement).disabled).toBe(true);
    // 时长还是从条目元数据里拿的（204 秒），时间轴照样能用
    await until(() => dialogText().includes('片段 1'));
    expect(timeInput('第几段终点').value).toBe('03:24.000');
  });

  test('音频没有「精确到帧」这一项', async () => {
    server(ownerRoutes({
      [LIST]: { json: { items: [track(1)], count: 1 } },
      'GET /v2/trim/waveform': { json: { available: true, buckets: [], duration_sec: 204, cached: false, format: 'm4a' } },
    }));
    mount('/library');
    await until(() => text().includes('曲目 1'));
    await rowAction('曲目 1', '剪辑');
    await until(() => dialogText().includes('片段 1'));
    expect(dialogText()).not.toContain('精确到帧');
  });

  test('改终点就只留前半段；时长按输入框重新算', async () => {
    server(ownerRoutes({
      [LIST]: { json: { items: [track(1)], count: 1 } },
      'GET /v2/trim/waveform': { json: { available: true, buckets: [], duration_sec: 204, cached: false, format: 'm4a' } },
      'POST /v2/trim': { json: job() },
      'GET /v2/trim/7': { json: job({ status: 'done' }) },
    }));
    mount('/library');
    await until(() => text().includes('曲目 1'));
    await rowAction('曲目 1', '剪辑');
    await until(() => dialogText().includes('片段 1'));

    await typeInto(timeInput('第几段终点'), '00:30.000');
    await blur(timeInput('第几段终点'));
    await until(() => dialogText().includes('剪掉 02:54.000'));

    await click(dialogButton('开始剪辑'));
    await until(() => posted().length === 1);
    expect(posted()[0].segments).toEqual([[0, 30_000]]);
  });

  test('时间轴上点一下再「添加一段」：从播放头断开成两段', async () => {
    server(ownerRoutes({
      [LIST]: { json: { items: [track(1)], count: 1 } },
      'GET /v2/trim/waveform': { json: { available: true, buckets: [], duration_sec: 204, cached: false, format: 'm4a' } },
      'POST /v2/trim': { json: job() },
      'GET /v2/trim/7': { json: job({ status: 'done' }) },
    }));
    mount('/library');
    await until(() => text().includes('曲目 1'));
    await rowAction('曲目 1', '剪辑');
    await until(() => dialogText().includes('片段 1'));

    // 800px 宽对应 204 秒：正中间是 102 秒
    await pointer('pointerdown', 400);
    await pointer('pointerup', 400);
    await click(dialogButton('添加一段'));

    await until(() => document.querySelectorAll('.trim-seg').length === 2);
    expect(dialogText()).toContain('片段 2');
    // 中间那一下只是断开，总保留时长不变（两段首尾相接）
    expect(dialogText()).toContain('剪掉 00:00.000');

    await click(dialogButton('开始剪辑'));
    await until(() => posted().length === 1);
    expect(posted()[0].segments).toEqual([[0, 102_000], [102_000, 204_000]]);
  });

  test('批量：同一套段应用到每个文件，名字逐个改', async () => {
    let nextId = 20;
    server(ownerRoutes({
      [LIST]: { json: { items: [track(1), track(2)], count: 2 } },
      'GET /v2/trim/waveform': { json: { available: true, buckets: [], duration_sec: 204, cached: false, format: 'm4a' } },
      'POST /v2/trim': () => ({ json: job({ id: nextId++ }) }),
      'GET /v2/trim/20': { json: job({ id: 20, status: 'done' }) },
      'GET /v2/trim/21': { json: job({ id: 21, status: 'done' }) },
    }));
    mount('/library');
    await until(() => text().includes('曲目 1'));

    await act(async () => {
      const all = document.querySelector('input[aria-label="全选当前列表"]') as HTMLInputElement;
      all.checked = true;
      all.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await until(() => text().includes('已选 2 项'));
    await click(batchButton('剪辑 2 个音频'));
    await until(() => dialogText().includes('批量剪辑'));
    expect(dialogText()).toContain('2 个文件');

    await typeInto(timeInput('第几段终点'), '00:40.000');
    await blur(timeInput('第几段终点'));
    await typeInto(timeInput('曲目 2 的名称'), '第二条');
    await until(() => (timeInput('曲目 2 的名称') as HTMLInputElement).value === '第二条');

    await click(dialogButton('开始剪辑（2 个）'));
    await until(() => posted().length === 2, 5000);
    // 列表是「时间最新在前」，所以曲目 2 排在前、也先提交
    expect(posted().map((b) => b.title)).toEqual(['第二条', '曲目 1（剪辑）']);
    expect(posted().map((b) => b.source.track_id)).toEqual([2, 1]);
    expect(posted().every((b) => JSON.stringify(b.segments) === JSON.stringify([[0, 40_000]]))).toBe(true);
  });

  test('逐个改名：标序号，置顶不占号，表头写总文件数', async () => {
    server(ownerRoutes({
      [LIST]: { json: { items: [track(1), track(2, { pinned: true }), track(3)], count: 3 } },
      'GET /v2/trim/waveform': { json: { available: true, buckets: [], duration_sec: 204, cached: false, format: 'm4a' } },
    }));
    mount('/library');
    await until(() => text().includes('曲目 1'));

    await act(async () => {
      const all = document.querySelector('input[aria-label="全选当前列表"]') as HTMLInputElement;
      all.checked = true;
      all.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await until(() => text().includes('已选 3 项'));
    await click(batchButton('剪辑 3 个音频'));
    await until(() => dialogText().includes('批量剪辑'));

    // 表头右边写着总数（列表本身有滚动条，不写的话翻到底才知道有几个）
    expect(dialogText()).toContain('共 3 个文件');

    // 列表是「时间最新在前」：曲目 3、曲目 2（置顶）、曲目 1。
    // 置顶那行占着序号位但**不占号**，所以后面是 2 而不是 3——跟创作者页的 seq 一个口径。
    const nos = Array.from(document.querySelectorAll('.trim-title-no'));
    expect(nos.map((e) => (e.textContent || '').trim())).toEqual(['1', '置顶', '2']);
    expect((nos[1] as HTMLElement).className).toContain('pin');
    expect((nos[0] as HTMLElement).className).not.toContain('pin');
  });

  test('覆盖时才有「原文件名覆盖」：点完再切回另存，名字补回「（剪辑）」', async () => {
    let nextId = 20;
    server(ownerRoutes({
      [LIST]: { json: { items: [track(1), track(2)], count: 2 } },
      'GET /v2/trim/waveform': { json: { available: true, buckets: [], duration_sec: 204, cached: false, format: 'm4a' } },
      'POST /v2/trim': () => ({ json: job({ id: nextId++ }) }),
      'GET /v2/trim/20': { json: job({ id: 20, status: 'done' }) },
      'GET /v2/trim/21': { json: job({ id: 21, status: 'done' }) },
    }));
    mount('/library');
    await until(() => text().includes('曲目 1'));
    await act(async () => {
      const all = document.querySelector('input[aria-label="全选当前列表"]') as HTMLInputElement;
      all.checked = true;
      all.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await until(() => text().includes('已选 2 项'));
    await click(batchButton('剪辑 2 个音频'));
    await until(() => dialogText().includes('批量剪辑'));

    // 默认是「原名（剪辑）」，另存模式下没有这个按钮
    expect(timeInput('曲目 1 的名称').value).toBe('曲目 1（剪辑）');
    expect(document.querySelector('.trim-orig-name')).toBeNull();

    // 选了覆盖才出现，名字先不动（要用户自己点）
    await toggle('覆盖原文件');
    await until(() => document.querySelector('.trim-orig-name') !== null);
    expect(timeInput('曲目 1 的名称').value).toBe('曲目 1（剪辑）');

    // 点按钮 → 原名
    await click(document.querySelector('.trim-orig-name') as Element);
    await until(() => timeInput('曲目 1 的名称').value === '曲目 1');
    expect(timeInput('曲目 2 的名称').value).toBe('曲目 2');

    // 再切回另存 → 名称补回「（剪辑）」，否则另存出来的条目和原条目同名
    await toggle('另存为新文件');
    await until(() => timeInput('曲目 1 的名称').value === '曲目 1（剪辑）');
    expect(timeInput('曲目 2 的名称').value).toBe('曲目 2（剪辑）');

    // 再切回覆盖 → 依然是「（剪辑）」：不管怎么切，默认永远带后缀，
    // 只有点「原文件名覆盖」才会变原名
    await toggle('覆盖原文件');
    expect(timeInput('曲目 1 的名称').value).toBe('曲目 1（剪辑）');
    expect(timeInput('曲目 2 的名称').value).toBe('曲目 2（剪辑）');

    // 手改过名字之后再切模式，改过的不动
    await typeInto(timeInput('曲目 2 的名称'), '我自己起的名字');
    await until(() => timeInput('曲目 2 的名称').value === '我自己起的名字');
    await toggle('覆盖原文件');
    expect(timeInput('曲目 1 的名称').value).toBe('曲目 1（剪辑）');
    expect(timeInput('曲目 2 的名称').value).toBe('我自己起的名字');

    // 再点一次按钮 → 全部回原名，提交的就是原名
    await click(document.querySelector('.trim-orig-name') as Element);
    await until(() => timeInput('曲目 1 的名称').value === '曲目 1');
    await click(dialogButton('开始剪辑（2 个）'));
    await until(() => posted().length === 2, 5000);
    // 列表是「时间最新在前」，曲目 2 先提交
    expect(posted().map((b) => b.title)).toEqual(['曲目 2', '曲目 1']);
    expect(posted().every((b) => b.mode === 'overwrite')).toBe(true);
  });

  test('快捷剪辑：负号敲不进去，小数（含 .5 这种写法）照常能用', async () => {
    server(ownerRoutes({
      [LIST]: { json: { items: [track(1)], count: 1 } },
      'GET /v2/trim/waveform': { json: { available: true, buckets: [], duration_sec: 204, cached: false, format: 'm4a' } },
    }));
    mount('/library');
    await until(() => text().includes('曲目 1'));
    await rowAction('曲目 1', '剪辑');
    await until(() => dialogText().includes('片段 1'));

    const head = document.querySelector('input[aria-label="裁剪开头秒数"]') as HTMLInputElement;
    // 这两个框必须还是 number：上下箭头按 0.5 秒微调靠它，改成文本框就没箭头了
    expect(head.type).toBe('number');
    expect(head.getAttribute('step')).toBe('0.5');
    expect(head.getAttribute('min')).toBe('0');

    // 负号 / 指数写法在按键阶段就被吃掉（min="0" 只在表单校验时生效，拦不住打字）
    for (const key of ['-', '+', 'e', 'E']) {
      const ev = new KeyboardEvent('keydown', { key, cancelable: true, bubbles: true });
      head.dispatchEvent(ev);
      expect(ev.defaultPrevented).toBe(true);
    }
    // 普通数字键不受影响
    const ok = new KeyboardEvent('keydown', { key: '3', cancelable: true, bubbles: true });
    head.dispatchEvent(ok);
    expect(ok.defaultPrevented).toBe(false);

    // 小数照常：0.5 和 .5 都是 0.5 秒（.5 先敲小数点，不能把点吃掉变成 5 秒）
    await typeInto(head, '0.5');
    await until(() => timeInput('第几段起点').value === '00:00.500');
    await typeInto(head, '.5');
    expect(timeInput('第几段起点').value).toBe('00:00.500');

    // 粘贴进来的负数：夹到 0，不把脏值留在框里
    await typeInto(head, '-3');
    expect(head.value).toBe('0');
    expect(timeInput('第几段起点').value).toBe('00:00.000');

    // 结尾同理
    const tail = document.querySelector('input[aria-label="裁剪结尾秒数"]') as HTMLInputElement;
    await typeInto(tail, '1.5');
    await until(() => timeInput('第几段终点').value === '03:22.500');
    await typeInto(tail, '-1');
    expect(tail.value).toBe('0');
    expect(timeInput('第几段终点').value).toBe('03:24.000');

    // 清空是允许的（正在删），失焦后回填成实际值
    await typeInto(tail, '');
    expect(tail.value).toBe('');
    await blur(tail);
    await until(() => tail.value === '0');
  });

  test('起点/终点填错：边框标红，失焦退回原值', async () => {
    server(ownerRoutes({
      [LIST]: { json: { items: [track(1)], count: 1 } },
      'GET /v2/trim/waveform': { json: { available: true, buckets: [], duration_sec: 204, cached: false, format: 'm4a' } },
    }));
    mount('/library');
    await until(() => text().includes('曲目 1'));
    await rowAction('曲目 1', '剪辑');
    await until(() => dialogText().includes('片段 1'));

    const start = timeInput('第几段起点');
    const field = () => start.closest('.field') as HTMLElement;
    expect(field().className).not.toContain('is-bad');

    // `-1:00` / `1:99` 都解析不出来：边框标红，告诉人这格不对
    await typeInto(start, '-1:00');
    expect(field().className).toContain('is-bad');
    expect(start.getAttribute('aria-invalid')).toBe('true');

    await blur(start);
    await until(() => start.value === '00:00.000');
    expect(field().className).not.toContain('is-bad');
    expect(start.getAttribute('aria-invalid')).toBeNull();
  });

  test('名称为空就不让开始', async () => {
    server(ownerRoutes({
      [LIST]: { json: { items: [track(1)], count: 1 } },
      'GET /v2/trim/waveform': { json: { available: true, buckets: [], duration_sec: 204, cached: false, format: 'm4a' } },
    }));
    mount('/library');
    await until(() => text().includes('曲目 1'));
    await rowAction('曲目 1', '剪辑');
    await until(() => dialogText().includes('片段 1'));

    await typeInto(document.querySelector('.trim-titles input') as Element, '   ');
    await click(dialogButton('开始剪辑'));
    await until(() => dialogText().includes('名称不能为空'));
    expect(posted()).toHaveLength(0);
  });

  test('点遮罩不关，只有右上角的叉能关', async () => {
    server(ownerRoutes({
      [LIST]: { json: { items: [track(1)], count: 1 } },
      'GET /v2/trim/waveform': { json: { available: true, buckets: [], duration_sec: 204, cached: false, format: 'm4a' } },
    }));
    mount('/library');
    await until(() => text().includes('曲目 1'));
    await rowAction('曲目 1', '剪辑');
    await until(() => dialogText().includes('片段 1'));

    // 遮罩：剪到一半手一滑就点到这里，不能把选好的段全丢掉
    await click(document.querySelector('.modal-mask') as HTMLElement);
    expect(dialog()).not.toBeNull();
    expect(dialogText()).toContain('片段 1');

    const x = document.querySelector('.modal-x') as HTMLButtonElement | null;
    expect(x?.getAttribute('aria-label')).toBe('关闭');
    await click(x as HTMLElement);
    await until(() => dialog() === null);
  });

  test('点时间轴：画面跟着跳到那一帧（不是只挪红线）', async () => {
    server(ownerRoutes({
      [LIST]: {
        json: { items: [track(4, { media_type: 'video', duration_sec: 204 })], count: 1 },
      },
      'GET /v2/trim/waveform': { json: { available: true, buckets: [], duration_sec: 204, cached: false, format: 'm4a' } },
    }));
    mount('/library');
    await until(() => text().includes('视频1'));
    await click(button('视频1'));
    await until(() => text().includes('曲目 4'));
    await rowAction('曲目 4', '剪辑');
    await until(() => dialogText().includes('片段 1'));

    const video = document.querySelector('.trim-video') as HTMLVideoElement;
    expect(video).not.toBeNull();

    // 800px 对应 204 秒：点 1/4 处 = 51 秒
    await pointer('pointerdown', 200);
    await pointer('pointerup', 200);
    expect(video.currentTime).toBeCloseTo(51, 1);
    expect(dialogText()).toContain('00:51.000');
  });

  test('快捷剪辑：填两个数就改两端的段，不用点按钮', async () => {
    server(ownerRoutes({
      [LIST]: { json: { items: [track(1)], count: 1 } },
      'GET /v2/trim/waveform': { json: { available: true, buckets: [], duration_sec: 204, cached: false, format: 'm4a' } },
      'POST /v2/trim': { json: job() },
      'GET /v2/trim/7': { json: job({ status: 'done' }) },
    }));
    mount('/library');
    await until(() => text().includes('曲目 1'));
    await rowAction('曲目 1', '剪辑');
    await until(() => dialogText().includes('片段 1'));

    const head = document.querySelector('input[aria-label="裁剪开头秒数"]') as HTMLInputElement;
    const tail = document.querySelector('input[aria-label="裁剪结尾秒数"]') as HTMLInputElement;
    expect(head.value).toBe('0');
    expect(tail.value).toBe('0');

    // 片头 2 秒、片尾 3 秒：填完立刻生效，两个数互不影响
    await typeInto(head, '2');
    await until(() => (timeInput('第几段起点') as HTMLInputElement).value === '00:02.000');
    expect(timeInput('第几段终点').value).toBe('03:24.000');
    await typeInto(tail, '3');
    await until(() => (timeInput('第几段终点') as HTMLInputElement).value === '03:21.000');
    expect(timeInput('第几段起点').value).toBe('00:02.000');

    await click(dialogButton('开始剪辑'));
    await until(() => posted().length === 1);
    expect(posted()[0].segments).toEqual([[2_000, 201_000]]);
  });

  test('快捷剪辑：0 和小数都行', async () => {
    server(ownerRoutes({
      [LIST]: { json: { items: [track(1)], count: 1 } },
      'GET /v2/trim/waveform': { json: { available: true, buckets: [], duration_sec: 204, cached: false, format: 'm4a' } },
      'POST /v2/trim': { json: job() },
      'GET /v2/trim/7': { json: job({ status: 'done' }) },
    }));
    mount('/library');
    await until(() => text().includes('曲目 1'));
    await rowAction('曲目 1', '剪辑');
    await until(() => dialogText().includes('片段 1'));

    await typeInto(document.querySelector('input[aria-label="裁剪开头秒数"]') as Element, '0.5');
    await until(() => (timeInput('第几段起点') as HTMLInputElement).value === '00:00.500');
    // 结尾写 0：终点回到全长
    await typeInto(document.querySelector('input[aria-label="裁剪结尾秒数"]') as Element, '0');
    await until(() => (timeInput('第几段终点') as HTMLInputElement).value === '03:24.000');

    await click(dialogButton('开始剪辑'));
    await until(() => posted().length === 1);
    expect(posted()[0].segments).toEqual([[500, 204_000]]);
  });

  test('快捷剪辑：填超了就夹到还剩 0.2 秒，失焦后回填真实值', async () => {
    server(ownerRoutes({
      [LIST]: { json: { items: [track(1)], count: 1 } },
      'GET /v2/trim/waveform': { json: { available: true, buckets: [], duration_sec: 204, cached: false, format: 'm4a' } },
    }));
    mount('/library');
    await until(() => text().includes('曲目 1'));
    await rowAction('曲目 1', '剪辑');
    await until(() => dialogText().includes('片段 1'));

    const head = document.querySelector('input[aria-label="裁剪开头秒数"]') as HTMLInputElement;
    await typeInto(head, '999');
    await until(() => (timeInput('第几段起点') as HTMLInputElement).value === '03:23.800');
    await blur(head);
    await until(() => head.value === '203.8');
    // 段没被剪穿
    expect(timeInput('第几段终点').value).toBe('03:24.000');
  });

  test('输出格式：默认跟源文件一样，视频可以再勾一个 mp3', async () => {
    server(ownerRoutes({
      [LIST]: { json: { items: [track(2, { media_type: 'video', duration_sec: 60 })], count: 1 } },
      'GET /v2/trim/waveform': { json: { available: true, buckets: [], duration_sec: 60, cached: false, format: 'mp4' } },
      'POST /v2/trim': { json: job({ id: 8, media_type: 'video' }) },
      'GET /v2/trim/8': { json: job({ id: 8, status: 'done', media_type: 'video' }) },
    }));
    mount('/library');
    await until(() => text().includes('视频1'));
    await click(button('视频1'));
    await until(() => text().includes('曲目 2'));
    await rowAction('曲目 2', '剪辑');
    await until(() => dialogText().includes('片段 1'));

    // 默认勾的就是源容器
    await until(() => (document.querySelector('button[aria-label="输出格式 mp4"]') as HTMLElement)
      .getAttribute('aria-pressed') === 'true');
    expect((document.querySelector('button[aria-label="输出格式 mp3"]') as HTMLElement)
      .getAttribute('aria-pressed')).toBe('false');
    // 胶囊上是扩展名的写法（小写 + 点），不是大写字母
    expect((document.querySelector('button[aria-label="输出格式 mp4"]') as HTMLElement).textContent)
      .toBe('.mp4');
    expect((document.querySelector('button[aria-label="输出格式 mp3"]') as HTMLElement).textContent)
      .toBe('.mp3');

    await click(document.querySelector('button[aria-label="输出格式 mp3"]') as HTMLElement);
    await click(dialogButton('开始剪辑'));
    await until(() => posted().length === 1);
    expect(posted()[0].formats).toEqual(['mp4', 'mp3']);
  });

  test('音频剪辑不出现视频格式', async () => {
    server(ownerRoutes({
      [LIST]: { json: { items: [track(1)], count: 1 } },
      'GET /v2/trim/waveform': { json: { available: true, buckets: [], duration_sec: 204, cached: false, format: 'm4a' } },
    }));
    mount('/library');
    await until(() => text().includes('曲目 1'));
    await rowAction('曲目 1', '剪辑');
    await until(() => dialogText().includes('片段 1'));
    expect(document.querySelector('button[aria-label="输出格式 mp4"]')).toBeNull();
    expect(document.querySelector('button[aria-label="输出格式 m4a"]')).not.toBeNull();
  });

  test('只勾了浏览器播不了的容器时，胶囊上有悬停提示；勾了能播的就没有', async () => {
    server(ownerRoutes({
      [LIST]: { json: { items: [track(2, { media_type: 'video', duration_sec: 60 })], count: 1 } },
      'GET /v2/trim/waveform': { json: { available: true, buckets: [], duration_sec: 60, cached: false, format: 'mp4' } },
    }));
    mount('/library');
    await until(() => text().includes('视频1'));
    await click(button('视频1'));
    await until(() => text().includes('曲目 2'));
    await rowAction('曲目 2', '剪辑');
    await until(() => dialogText().includes('片段 1'));

    const chip = (fmt: string) =>
      document.querySelector(`button[aria-label="输出格式 ${fmt}"]`) as HTMLElement;
    // 默认勾着 mp4（能播）→ mkv 上不挂提示
    await until(() => chip('mp4').getAttribute('aria-pressed') === 'true');
    expect(chip('mkv').getAttribute('data-tip')).toBeNull();

    // mp4 + mkv 都勾着 → 还是能播，不提示
    await click(chip('mkv'));
    expect(chip('mkv').getAttribute('data-tip')).toBeNull();

    // 取消 mp4，只剩 mkv → 挂上提示（悬停显示，不是弹窗）
    await click(chip('mp4'));
    const tip = chip('mkv').getAttribute('data-tip') ?? '';
    expect(tip).toContain('浏览器不支持播放 .mkv');
    expect(tip).toContain('.mp4');
    // 提示只挂在播不了的那个上
    expect(chip('webm').getAttribute('data-tip')).toBeNull();

    // 再勾一个能播的（webm）→ 提示消失（不是"必须选 mp4"，任意能播的就行）
    await click(chip('webm'));
    expect(chip('mkv').getAttribute('data-tip')).toBeNull();
  });

  test('覆盖时只勾音频格式：拦住并说明原因', async () => {
    server(ownerRoutes({
      [LIST]: { json: { items: [track(2, { media_type: 'video', duration_sec: 60 })], count: 1 } },
      'GET /v2/trim/waveform': { json: { available: true, buckets: [], duration_sec: 60, cached: false, format: 'mp4' } },
    }));
    mount('/library');
    await until(() => text().includes('视频1'));
    await click(button('视频1'));
    await until(() => text().includes('曲目 2'));
    await rowAction('曲目 2', '剪辑');
    await until(() => dialogText().includes('片段 1'));

    await toggle('覆盖原文件');
    // 先勾上 mp3（此时 mp4 + mp3 都在），再把 mp4 取消 → 只剩音频
    await click(document.querySelector('button[aria-label="输出格式 mp3"]') as HTMLElement);
    await click(document.querySelector('button[aria-label="输出格式 mp4"]') as HTMLElement);
    expect((document.querySelector('.trim-submit') as HTMLButtonElement).disabled).toBe(true);
    expect(dialogText()).toContain('覆盖只替换同类型的文件');
  });
});

describe('剪辑入口：另外两个页面', () => {
  test('单个提取：已入库的任务可以直接剪，来源是那条曲目', async () => {
    server(ownerRoutes({
      'GET /v2/extraction-jobs?limit=50': {
        json: {
          jobs: [{
            id: 7, status: 'done', media_type: 'video', storage: 'archive',
            input: 'https://www.bilibili.com/video/BV1xx411c7mD', platform: 'bilibili',
            video_id: 'BV1xx411c7mD', track_id: 12, error_code: null, error_detail: null,
            title: '一个测试视频', uploader: 'UP 主', bytes: 1024, formats: ['source'],
            created_at: 1_800_000_000, started_at: 1_800_000_001, finished_at: 1_800_000_009,
          }],
        },
      },
      'GET /v2/tracks/12': { json: track(12, { updated_seq: 42, media_type: 'video', title: '云端新标题', duration_sec: 30 }) },
      'GET /v2/trim/waveform': { json: { available: true, buckets: [], duration_sec: 30, cached: false, format: 'mp4' } },
      'POST /v2/trim': { json: job({ id: 30, media_type: 'video' }) },
      'GET /v2/trim/30': { json: job({ id: 30, status: 'done', media_type: 'video' }) },
    }));
    mount('/extract');
    await until(() => text().includes('一个测试视频'));

    await rowAction('一个测试视频', '剪辑');
    await until(() => dialogText().includes('剪辑视频'));
    expect(dialogText()).toContain('云端新标题');
    await until(() => dialogText().includes('片段 1'));
    await toggle('覆盖原文件');
    await click(dialogButton('开始剪辑'));
    await until(() => posted().length === 1);
    expect(posted()[0]).toMatchObject({ mode: 'overwrite', expected_seq: 42 });
    expect(posted()[0].source).toEqual({ kind: 'track', track_id: 12 });
  });

  test('批量提取：条目按任务类型剪，来源是任务里的这一条作品', async () => {
    server(ownerRoutes({
      'GET /v2/creators/jobs?limit=50': {
        json: {
          jobs: [{
            id: 3, platform: 'bilibili', creator_id: '12345', creator_name: '某个 UP 主',
            source_url: 'https://space.bilibili.com/12345', mode: 'latest_n',
            since_ts: null, until_ts: null, limit_n: 20, include_pinned: true,
            storage: 'archive', media_type: 'video', status: 'done', pause_reason: null,
            total: 1, done: 1, failed: 0, estimated_bytes: 1024,
            created_at: 1_700_000_000, updated_at: 1_700_000_100,
            started_at: 1_700_000_001, finished_at: 1_700_000_200,
          }],
        },
      },
      'GET /v2/creators/jobs/3/items?limit=5&offset=0&grouped=true': {
        json: {
          items: [{
            id: 1, video_id: 'BV1', platform: 'bilibili', page: 1, title: '第一条作品',
            duration_sec: 204, published_at: null, is_pinned: false, seq: 1, cover_url: null,
            source_url: 'x', download_state: 'done', track_id: 9, error: null,
            stored: true, bytes: 1024, store_error: null, files: { mp4: { path: 'a.mp4', bytes: 1024 } },
          }],
          total: 1, limit: 100, offset: 0,
        },
      },
      'GET /v2/creators/jobs/3': {
        json: {
          id: 3, platform: 'bilibili', creator_id: '12345', creator_name: '某个 UP 主',
          source_url: 'https://space.bilibili.com/12345', mode: 'latest_n',
          since_ts: null, until_ts: null, limit_n: 20, include_pinned: true,
          storage: 'archive', media_type: 'video', status: 'done', pause_reason: null,
          total: 1, done: 1, failed: 0, estimated_bytes: 1024,
          created_at: 1_700_000_000, updated_at: 1_700_000_100,
          started_at: 1_700_000_001, finished_at: 1_700_000_200,
        },
      },
      'GET /v2/trim/waveform': { json: { available: true, buckets: [], duration_sec: 204, cached: false, format: 'm4a' } },
      'POST /v2/trim': { json: job({ id: 31, media_type: 'video' }) },
      'GET /v2/trim/31': { json: job({ id: 31, status: 'done', media_type: 'video' }) },
    }));
    mount('/creators');
    await until(() => text().includes('显示条目'));
    await click(button('显示条目'));
    await until(() => text().includes('第一条作品'));

    await rowAction('第一条作品', '剪辑');
    await until(() => dialogText().includes('剪辑视频'), 3000);
    expect(dialogText()).toContain('第一条作品');
    await click(dialogButton('开始剪辑'));
    await until(() => posted().length === 1, 5000);
    // 批量条目按「任务 + video_id + 格式」定位，服务端据此找到那一份文件
    expect(posted()[0].source).toEqual({
      kind: 'creator', job_id: 3, video_id: 'BV1', format: 'mp4',
    });
  });
});
