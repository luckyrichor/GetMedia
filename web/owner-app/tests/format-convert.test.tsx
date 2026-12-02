/** 格式转换页：懒加载后的能力展示、任务卡与清理提示。 */
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { cleanup, mount, ownerRoutes, server, text, until } from './harness';

const CAPS = {
  inputs: { audio: ['mp3', 'm4a', 'flac'], video: ['mp4', 'mkv'] },
  outputs: { audio: ['m4a', 'mp3', 'flac', 'wav'], video: ['mp4', 'mkv', 'webm', 'm4a', 'mp3', 'flac', 'wav'] },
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
  expires_at: 1_800_086_400,
  acked_at: null,
  created_at: 1_800_000_000,
  started_at: 1_800_000_000,
  finished_at: 1_800_000_000,
};

beforeEach(() => {
  vi.spyOn(window, 'scrollTo').mockImplementation(() => undefined);
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('格式转换页', () => {
  test('懒加载后列出支持的输入/目标，并显示 TTL、真实过期时刻与清理规则', async () => {
    server(ownerRoutes({
      'GET /v2/convert/capabilities': { json: CAPS },
      'GET /v2/convert': { json: { items: [JOB] } },
    }));
    mount('/convert');
    await until(() => text().includes('支持的输入扩展与目标'));

    // 输入按音频/视频分组，服务端给什么就显示什么
    expect(text()).toContain('.flac');
    expect(text()).toContain('.mkv');
    // TTL 由服务端秒数换算，不在前端写死"1 天"
    expect(text()).toContain('1 天');
    expect(text()).toContain('后自动删除，请尽快下载');
    expect(text()).toContain('500 MB');
    expect(document.querySelector<HTMLInputElement>('input[type=file]')?.multiple).toBe(true);
    const buttons = [...document.querySelectorAll<HTMLButtonElement>('.convert-job button')];
    expect(buttons.map((button) => button.textContent?.trim())).toEqual(['下载']);
    buttons[0]!.click();
    await until(() => text().includes('选择要下载的文件'));
    expect(document.querySelectorAll('.convert-choice input')).toHaveLength(3);
    expect(text()).toContain('源文件');
    expect(text()).toContain('删除本任务全部 3 个文件');
    expect(text()).toContain('过期并删除源文件与全部产物');
    // 清理规则必须出现在页面上（第一次成功保存即删全部）
    expect(text()).toContain('首次确认保存成功后');
  });
});
