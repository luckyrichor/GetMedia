/** 5d：定时任务。 */
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { act } from 'preact/test-utils';
import {
  button, calls, cleanup, click, choose, mount, ownerRoutes, server, text, until,
} from './harness';

function schedule(over: Record<string, unknown> = {}) {
  return {
    id: 5, name: '每天看一次', platform: 'bilibili', input: '12345', mode: 'latest_n',
    since_ts: null, until_ts: null, limit_n: 20, interval_minutes: 1440, include_pinned: true,
    storage: 'phone', media_type: 'video', enabled: true,
    next_run: 1_800_086_400, last_run: 1_800_000_000, last_status: 'done', last_job_id: 3,
    created_at: 1_799_000_000, updated_at: 1_800_000_000,
    ...over,
  };
}

const LIST = 'GET /v2/schedules';

beforeEach(() => {
  vi.spyOn(window, 'scrollTo').mockImplementation(() => undefined);
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('定时任务', () => {
  test('列表：间隔、下次执行、上次结果都用人话显示', async () => {
    server(ownerRoutes({ [LIST]: { json: { schedules: [schedule()] } } }));
    mount('/schedules');
    await until(() => text().includes('每天看一次'));

    expect(text()).toContain('每 1 天');
    expect(text()).toContain('已启用');
    expect(text()).toContain('上次任务 #3');
    expect(text()).toContain('最近 N 条（20 条）');
  });

  test('停用：PATCH 只发 enabled，并按返回值就地更新', async () => {
    server(ownerRoutes({
      [LIST]: { json: { schedules: [schedule()] } },
      'PATCH /v2/schedules/5': { json: schedule({ enabled: false }) },
    }));
    mount('/schedules');
    await until(() => text().includes('每天看一次'));

    await click(button('停用'));
    await until(() => text().includes('已停用，不会执行'));

    const patch = calls.find((c) => c.method === 'PATCH')!;
    expect(patch.path).toBe('/v2/schedules/5');
    expect(patch.body).toEqual({ enabled: false });
    expect(text()).toContain('已停用');
  });

  test('立刻跑一次：发请求并刷新列表', async () => {
    let round = 0;
    server(ownerRoutes({
      [LIST]: () => (round++ === 0
        ? { json: { schedules: [schedule({ last_status: null, last_job_id: null })] } }
        : { json: { schedules: [schedule({ last_job_id: 4 })] } }),
      'POST /v2/schedules/5/run-once': { json: { scheduled: true, schedule_id: 5 } },
    }));
    mount('/schedules');
    await until(() => text().includes('每天看一次'));
    await click(button('立刻跑一次'));
    await until(() => text().includes('上次任务 #4'));
    expect(calls.some((c) => c.path === '/v2/schedules/5/run-once')).toBe(true);
  });

  test('新建：表单校验与提交体', async () => {
    server(ownerRoutes({
      [LIST]: { json: { schedules: [] } },
      'POST /v2/schedules': { json: schedule({ id: 6, name: '新任务' }) },
    }));
    mount('/schedules');
    await until(() => text().includes('还没有定时任务'));

    await click(button('新建定时任务'));
    await until(() => text().includes('名字和博主要都填'));
    expect(calls.some((c) => c.method === 'POST')).toBe(false);

    const name = document.querySelectorAll('input[type="text"]')[0] as HTMLInputElement;
    const who = document.querySelectorAll('input[type="text"]')[1] as HTMLInputElement;
    await act(async () => {
      name.value = '新任务';
      name.dispatchEvent(new Event('input', { bubbles: true }));
      who.value = '12345';
      who.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await click(button('新建定时任务'));
    await until(() => calls.some((c) => c.method === 'POST'));

    const body = calls.find((c) => c.method === 'POST')!.body as Record<string, unknown>;
    expect(body).toMatchObject({ name: '新任务', platform: 'bilibili', input: '12345', mode: 'latest_n', interval_minutes: 1440 });
  });

  test('输出格式：切到音频后候选跟着换，多选结果一起提交', async () => {
    server(ownerRoutes({
      [LIST]: { json: { schedules: [] } },
      'POST /v2/schedules': { json: schedule({ id: 7, name: '音频任务', media_type: 'audio', formats: ['m4a', 'mp3'] }) },
    }));
    mount('/schedules');
    await until(() => text().includes('还没有定时任务'));

    // 视频默认「原始格式」
    expect(document.querySelector('button[aria-label="输出格式"]')!.textContent).toContain('原始格式');

    await choose('格式', '音频');
    await until(() => document.querySelector('button[aria-label="输出格式"]')!.textContent!.includes('.m4a'));

    // 多选：.m4a 已选，再勾 .mp3
    await click(document.querySelector('button[aria-label="输出格式"]')!);
    const opts = Array.from(document.querySelectorAll('[role="option"]'));
    expect(opts.map((o) => o.textContent)).toEqual(['.m4a', '.mp3', '.flac', '.wav']);
    await click(opts[1]!);
    expect(document.querySelector('button[aria-label="输出格式"]')!.textContent).toContain('.m4a、.mp3');

    const name = document.querySelectorAll('input[type="text"]')[0] as HTMLInputElement;
    const who = document.querySelectorAll('input[type="text"]')[1] as HTMLInputElement;
    await act(async () => {
      name.value = '音频任务';
      name.dispatchEvent(new Event('input', { bubbles: true }));
      who.value = '12345';
      who.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await click(button('新建定时任务'));
    await until(() => calls.some((c) => c.method === 'POST'));

    const body = calls.find((c) => c.method === 'POST')!.body as Record<string, unknown>;
    expect(body.media_type).toBe('audio');
    expect(body.formats).toEqual(['m4a', 'mp3']);
  });

  test('指定起点：起点序号与方向一起提交', async () => {
    server(ownerRoutes({
      [LIST]: { json: { schedules: [] } },
      'POST /v2/schedules': {
        json: schedule({ id: 8, name: '起点任务', mode: 'from_start', n: null, start_n: 5, direction: 'newer' }),
      },
    }));
    mount('/schedules');
    await until(() => text().includes('还没有定时任务'));

    await choose('选取方式', '指定起点');
    const start = document.querySelector('input[aria-label="起点序号"]') as HTMLInputElement;
    expect(start).toBeTruthy();
    await act(async () => {
      start.value = '5';
      start.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await choose('提取方向', '往最新');

    const name = document.querySelectorAll('input[type="text"]')[0] as HTMLInputElement;
    const who = document.querySelectorAll('input[type="text"]')[1] as HTMLInputElement;
    await act(async () => {
      name.value = '起点任务';
      name.dispatchEvent(new Event('input', { bubbles: true }));
      who.value = '12345';
      who.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await click(button('新建定时任务'));
    await until(() => calls.some((c) => c.method === 'POST'));

    const body = calls.find((c) => c.method === 'POST')!.body as Record<string, unknown>;
    expect(body.mode).toBe('from_start');
    expect(body.start_n).toBe(5);
    expect(body.direction).toBe('newer');
    expect(body.n).toBeNull();
  });

  test('条数只收正整数：小数被拦住，一个请求都不发', async () => {
    server(ownerRoutes({
      [LIST]: { json: { schedules: [] } },
      'POST /v2/schedules': { json: schedule({ name: '小数任务', limit_n: 3 }) },
    }));
    mount('/schedules');
    await until(() => text().includes('还没有定时任务'));

    const name = document.querySelectorAll('input[type="text"]')[0] as HTMLInputElement;
    const who = document.querySelectorAll('input[type="text"]')[1] as HTMLInputElement;
    await act(async () => {
      name.value = '小数任务';
      name.dispatchEvent(new Event('input', { bubbles: true }));
      who.value = '12345';
      who.dispatchEvent(new Event('input', { bubbles: true }));
    });

    // 2.5 以前能过校验（`Number('2.5') > 0` 成立），发出去服务端按 int 解析直接 422
    const n = document.querySelector('input[type="number"]') as HTMLInputElement;
    await act(async () => {
      n.value = '2.5';
      n.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await click(button('新建定时任务'));
    await until(() => text().includes('之间的整数'));
    expect(calls.some((c) => c.method === 'POST')).toBe(false);

    // 负数、0、字母同理；换成 3 就放行
    for (const bad of ['-3', '0', '']) {
      await act(async () => {
        n.value = bad;
        n.dispatchEvent(new Event('input', { bubbles: true }));
      });
      await click(button('新建定时任务'));
      await until(() => text().includes('之间的整数'));
      expect(calls.some((c) => c.method === 'POST')).toBe(false);
    }
    await act(async () => {
      n.value = '3';
      n.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await click(button('新建定时任务'));
    await until(() => calls.some((c) => c.method === 'POST'));
  });

  test('删除要二次确认；取消就什么都不发', async () => {
    server(ownerRoutes({
      [LIST]: { json: { schedules: [schedule()] } },
      'DELETE /v2/schedules/5': {},
    }));
    mount('/schedules');
    await until(() => text().includes('每天看一次'));

    vi.stubGlobal('confirm', () => false);
    await click(button('删除'));
    expect(calls.some((c) => c.method === 'DELETE')).toBe(false);

    vi.stubGlobal('confirm', () => true);
    await click(button('删除'));
    await until(() => text().includes('还没有定时任务'));
    expect(calls.some((c) => c.method === 'DELETE')).toBe(true);
  });

  test('执行历史：展开才请求，空历史说清楚', async () => {
    server(ownerRoutes({
      [LIST]: { json: { schedules: [schedule()] } },
      'GET /v2/schedules/5/runs': { json: { runs: [] } },
    }));
    mount('/schedules');
    await until(() => text().includes('每天看一次'));
    expect(calls.some((c) => c.path === '/v2/schedules/5/runs')).toBe(false);
    await click(button('执行历史'));
    await until(() => text().includes('还没有执行记录'));
  });
});
