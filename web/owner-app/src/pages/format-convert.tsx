/** 格式转换（5i）：上传一个音视频，挑多个目标格式，逐个或整包下载。
 *
 * 页面只负责"选文件、勾格式、看进度、保存"；真正的白名单、真实媒体类型、体积与
 * 超时限制都在服务端。这里不维护另一份扩展名清单——`capabilities` 给什么就显示什么，
 * 免得服务端加了格式而页面没跟上。
 *
 * 清理规则必须在界面上说清楚：**任何一个输出（或 ZIP）第一次确认保存成功**，服务器
 * 就会删掉这个任务的源文件和全部产物，其它下载链接立刻失效；没有确认则按服务器给的
 * `ttl_seconds` 到期（每个任务显示实际过期时刻）。
 */
import { useEffect, useRef, useState } from 'preact/hooks';
import { messageFor } from '@shared/errors';
import {
  ownerApi,
  type ConvertCapabilities,
  type ConvertJob,
  type ConvertOutput,
} from '../api';
import {
  Empty, ErrorBox, fmtBytes, fmtDateTime, fmtDuration, Loading, PageHead,
} from '../ui';

const STATUS_LABEL: Record<string, string> = {
  queued: '排队中',
  running: '转换中',
  done: '已完成',
  failed: '失败',
  cancelled: '已取消',
  expired: '已过期',
};

const STATUS_TONE: Record<string, string> = {
  queued: 'st-new', running: 'st-new', done: 'st-handled',
  failed: 'st-bad', cancelled: 'st-ignored', expired: 'st-ignored',
};

interface SavePending {
  job: ConvertJob;
  kind: 'output' | 'bundle';
  outputId?: number;
  name: string;
  size: number;
  sha256: string;
  url?: string;
}

interface WritableFile {
  write(data: Uint8Array): Promise<void>;
  close(): Promise<void>;
  abort(): Promise<void>;
}
interface FileHandleLike {
  createWritable(): Promise<WritableFile>;
}
type WindowWithPicker = Window & {
  showSaveFilePicker?: (opts: { suggestedName: string }) => Promise<FileHandleLike>;
};

/** 浏览器端 SHA-256，只用于核对服务器给的大小与摘要。 */
async function sha256Hex(bytes: ArrayBuffer): Promise<string> {
  const subtle = globalThis.crypto?.subtle;
  if (!subtle) throw new Error('当前浏览器不支持 SHA-256 校验，已停止保存与确认。');
  const digest = await subtle.digest('SHA-256', bytes);
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('');
}

function ttlText(seconds: number): string {
  if (seconds <= 0) return '—';
  if (seconds % 86400 === 0) return `${seconds / 86400} 天`;
  if (seconds % 3600 === 0) return `${seconds / 3600} 小时`;
  if (seconds % 60 === 0) return `${seconds / 60} 分钟`;
  return `${seconds} 秒`;
}

function guessMediaType(caps: ConvertCapabilities | null, name: string): 'audio' | 'video' | null {
  if (!caps || !name.includes('.')) return null;
  const ext = name.split('.').pop()!.toLowerCase();
  if (caps.inputs.audio.includes(ext)) return 'audio';
  if (caps.inputs.video.includes(ext)) return 'video';
  return null;
}

export function FormatConvertPage() {
  const [caps, setCaps] = useState<ConvertCapabilities | null>(null);
  const [jobs, setJobs] = useState<ConvertJob[]>([]);
  const [phase, setPhase] = useState<'loading' | 'ok' | 'error'>('loading');
  const [err, setErr] = useState('');
  const [note, setNote] = useState('');
  const [file, setFile] = useState<File | null>(null);
  const [formats, setFormats] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [downloading, setDownloading] = useState('');
  const [pending, setPending] = useState<SavePending | null>(null);
  const fileInput = useRef<HTMLInputElement | null>(null);

  const mediaType = guessMediaType(caps, file?.name ?? '');
  const targets = caps && mediaType ? caps.outputs[mediaType] : [];

  async function load(showSpinner = false) {
    if (showSpinner) setPhase('loading');
    try {
      const [c, list] = await Promise.all([ownerApi.convertCapabilities(), ownerApi.convertList(20)]);
      setCaps(c);
      setJobs(list.items);
      setPhase('ok');
    } catch (e) {
      setErr(messageFor(e));
      setPhase('error');
    }
  }

  useEffect(() => {
    void load(true);
  }, []);

  // 有排队/执行中的任务才轮询；页面关掉就停，不在服务端挂常驻计时器。
  const active = jobs.some((j) => j.status === 'queued' || j.status === 'running');
  useEffect(() => {
    if (!active) return;
    const id = window.setInterval(() => { void load(); }, 1500);
    return () => window.clearInterval(id);
  }, [active]);

  function pickFile(next: File | null) {
    setErr('');
    setNote('');
    setFile(next);
    if (!next) {
      setFormats([]);
      return;
    }
    const kind = guessMediaType(caps, next.name);
    setFormats(kind === 'video' ? ['mp4'] : kind === 'audio' ? ['mp3'] : []);
  }

  function toggleFormat(fmt: string) {
    setFormats((current) => current.includes(fmt)
      ? current.filter((f) => f !== fmt)
      : current.length >= (caps?.limits.max_formats ?? 6) ? current : [...current, fmt]);
  }

  async function submit() {
    if (!file || !caps) return;
    if (!mediaType) {
      setErr('这个扩展名不在支持列表里，请先看页面上的输入扩展。');
      return;
    }
    if (!formats.length) {
      setErr('至少要选一个目标格式。');
      return;
    }
    if (file.size > caps.limits.max_input_bytes) {
      setErr(`文件超过 ${fmtBytes(caps.limits.max_input_bytes)} 的上限。`);
      return;
    }
    setBusy(true);
    setErr('');
    setNote('');
    try {
      await ownerApi.convertCreate(file, formats);
      setNote(`已上传「${file.name}」，正在按所选格式转换。`);
      setFile(null);
      setFormats([]);
      if (fileInput.current) fileInput.current.value = '';
      await load();
    } catch (e) {
      setErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  async function saveArtifact(job: ConvertJob, kind: 'output' | 'bundle', output?: ConvertOutput) {
    const key = `${job.id}:${kind}:${output?.id ?? 0}`;
    if (downloading) return;
    setDownloading(key);
    setErr('');
    setNote('');
    setPending(null);
    let writable: WritableFile | undefined;
    try {
      const picker = (window as WindowWithPicker).showSaveFilePicker;
      const suggested = output?.name ?? `${job.source_name.replace(/\.[^.]+$/, '')}-转换结果.zip`;
      const handle = typeof picker === 'function' ? await picker.call(window, { suggestedName: suggested }) : null;
      const res = kind === 'output'
        ? await ownerApi.convertDownload(job.id, output!.id)
        : await ownerApi.convertBundle(job.id);
      const expected = (output?.sha256 ?? res.headers.get('X-GetMedia-SHA256') ?? '').toLowerCase();
      const expectedSize = output?.bytes ?? Number(res.headers.get('Content-Length'));
      if (!Number.isSafeInteger(expectedSize) || expectedSize <= 0 || !/^[0-9a-f]{64}$/.test(expected)) {
        throw new Error('服务器未返回完整的文件信息，请重新下载。');
      }
      const saved = {
        job, kind, outputId: output?.id, name: suggested, size: expectedSize, sha256: expected,
      };
      if (handle) {
        writable = await handle.createWritable();
        if (!res.body) throw new Error('无法读取下载内容，请重新下载。');
        const reader = res.body.getReader();
        let received = 0;
        try {
          for (;;) {
            const { done, value } = await reader.read();
            if (done) break;
            received += value.byteLength;
            if (received > expectedSize) break;
            await writable.write(value);
          }
        } finally {
          await reader.cancel().catch(() => undefined);
          reader.releaseLock();
        }
        if (received !== expectedSize) throw new Error('下载大小与服务器不一致，请重新下载。');
        await writable.close();
        writable = undefined;
        setPending(saved);
        await ownerApi.convertAck(job.id, {
          kind, output_id: output?.id, size: expectedSize, sha256: expected,
        });
        setPending(null);
        setNote('已保存，服务器已删除这个任务的源文件与全部产物。');
        await load();
      } else {
        const bytes = await res.arrayBuffer();
        if (bytes.byteLength !== expectedSize || await sha256Hex(bytes) !== expected) {
          throw new Error('下载内容校验失败，服务器文件已保留，请重新下载。');
        }
        const url = URL.createObjectURL(new Blob([bytes], { type: 'application/octet-stream' }));
        const a = document.createElement('a');
        a.href = url;
        a.download = suggested;
        a.rel = 'noopener';
        a.hidden = true;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setPending({ ...saved, url });
        setNote('下载内容已校验。浏览器保存成功后请点「确认已保存」，确认会删除本任务全部文件。');
      }
    } catch (e) {
      await writable?.abort().catch(() => undefined);
      if (!(e instanceof DOMException && e.name === 'AbortError')) setErr(messageFor(e));
    } finally {
      setDownloading('');
    }
  }

  async function confirmSaved() {
    if (!pending) return;
    setBusy(true);
    setErr('');
    try {
      await ownerApi.convertAck(pending.job.id, {
        kind: pending.kind,
        output_id: pending.outputId,
        size: pending.size,
        sha256: pending.sha256,
      });
      if (pending.url) URL.revokeObjectURL(pending.url);
      setPending(null);
      setNote('已确认保存，服务器已删除这个任务的源文件与全部产物。');
      await load();
    } catch (e) {
      setErr(`文件已保存，但通知服务器失败：${messageFor(e)}`);
    } finally {
      setBusy(false);
    }
  }

  async function retry(job: ConvertJob) {
    setErr('');
    try {
      await ownerApi.retryConvert(job.id);
      await load();
    } catch (e) {
      setErr(messageFor(e));
    }
  }

  async function cancel(job: ConvertJob) {
    setErr('');
    try {
      await ownerApi.cancelConvert(job.id);
      await load();
    } catch (e) {
      setErr(messageFor(e));
    }
  }

  if (phase === 'loading') return <Loading what="格式转换" />;
  if (phase === 'error') return <ErrorBox message={err} retry={() => void load(true)} />;

  return (
    <>
      <PageHead
        title="格式转换"
        sub="上传一个音视频，按真实媒体类型挑多个目标格式；结果可逐个下载或打包。"
      />

      <div class="alert warn">
        文件将在转换完成 <strong>{caps ? ttlText(caps.ttl_seconds) : '—'}</strong>后自动删除，请尽快下载。
        首次确认保存成功后，服务器会立即删除源文件和全部转换结果。需要多个结果时，请选择「下载全部」。
      </div>

      {err ? <div class="alert warn">{err}</div> : null}
      {note ? <div class="alert info">{note}</div> : null}

      {pending ? (
        <div class="alert warn convert-pending">
          <div>
            已下载「{pending.name}」。浏览器保存成功后，点右侧按钮确认清理服务器文件；
            <strong>确认后这个任务的其它输出也会失效</strong>。
          </div>
          <button type="button" class="btn" disabled={busy} onClick={() => void confirmSaved()}>
            确认已保存
          </button>
        </div>
      ) : null}

      <section class="convert-upload">
        <h2>上传与目标格式</h2>
        <div class="convert-file">
          <input
            ref={fileInput}
            type="file"
            aria-label="选择要转换的音视频文件"
            accept={caps ? [...caps.inputs.audio, ...caps.inputs.video].map((e) => `.${e}`).join(',') : undefined}
            onChange={(e) => pickFile((e.currentTarget as HTMLInputElement).files?.[0] ?? null)}
          />
          {file ? (
            <span class="small muted">
              {file.name} · {fmtBytes(file.size)} · 服务器会按实际音视频流判断类型
            </span>
          ) : <span class="small muted">还没有选择文件</span>}
        </div>

        {file && mediaType ? (
          <div class="convert-targets">
            <div class="small muted">
              识别为{mediaType === 'audio' ? '音频' : '视频'}；可选目标（最多 {caps?.limits.max_formats} 个）：
            </div>
            <div class="convert-chips">
              {targets.map((fmt) => (
                <label class={`convert-chip${formats.includes(fmt) ? ' on' : ''}`}>
                  <input
                    type="checkbox"
                    checked={formats.includes(fmt)}
                    disabled={!formats.includes(fmt) && formats.length >= (caps?.limits.max_formats ?? 6)}
                    onChange={() => toggleFormat(fmt)}
                  />
                  <span>.{fmt}</span>
                </label>
              ))}
            </div>
          </div>
        ) : null}

        <div class="convert-submit">
          <button type="button" class="btn" disabled={!file || busy || !mediaType || !formats.length}
                  onClick={() => void submit()}>
            {busy ? '正在上传…' : '开始转换'}
          </button>
          <span class="small muted">
            单个文件 ≤ {caps ? fmtBytes(caps.limits.max_input_bytes) : '—'}，
            时长 ≤ {caps ? fmtDuration(caps.limits.max_duration_seconds) : '—'}；
            服务器一次只跑一个转换，其余排队。
          </span>
        </div>
      </section>

      <section class="convert-support">
        <h2>支持的输入扩展与目标</h2>
        <table class="tbl">
          <thead>
            <tr><th>源类型</th><th>可上传的扩展名</th><th>可选目标</th></tr>
          </thead>
          <tbody>
            <tr>
              <td>音频</td>
              <td class="convert-exts">{caps?.inputs.audio.map((e) => <code>.{e}</code>)}</td>
              <td class="convert-exts">{caps?.outputs.audio.map((e) => <code>.{e}</code>)}</td>
            </tr>
            <tr>
              <td>视频</td>
              <td class="convert-exts">{caps?.inputs.video.map((e) => <code>.{e}</code>)}</td>
              <td class="convert-exts">
                {caps?.outputs.video.map((e) => <code>.{e}</code>)}
                <span class="small muted">（后四个会抽出音轨）</span>
              </td>
            </tr>
          </tbody>
        </table>
        <p class="small muted">
          服务器用 ffprobe 判断真实音视频，不看扩展名；播放列表、引用其他文件的容器与加密/DRM 文件会被拒绝。
          输出编码固定（音频 AAC/MP3/FLAC/PCM，视频 H.264/VP9），不能自定码率。
        </p>
      </section>

      <section class="convert-jobs">
        <h2>转换任务</h2>
        {jobs.length === 0 ? <Empty>还没有转换任务。</Empty> : jobs.map((job) => {
          const cleaned = job.acked_at != null;
          const canDownload = job.status === 'done' && !cleaned && job.outputs.length > 0;
          const pct = job.total_count > 0 ? Math.round(job.done_count / job.total_count * 100) : 0;
          return (
            <article class={`convert-job${cleaned ? ' cleaned' : ''}`}>
              <div class="convert-job-head">
                <div class="convert-job-title">
                  <strong>{job.source_name}</strong>
                  <span class={`tag ${STATUS_TONE[job.status] ?? 'st-new'}`}>{STATUS_LABEL[job.status] ?? job.status}</span>
                  <span class="small muted">
                    {job.media_type === 'audio' ? '音频' : '视频'} · {fmtBytes(job.bytes)}
                    {job.duration_sec ? ` · ${fmtDuration(job.duration_sec)}` : ''}
                  </span>
                </div>
                <span class="small muted">创建于 {fmtDateTime(job.created_at)}</span>
              </div>

              {job.status === 'running' || job.status === 'queued' ? (
                <div class="convert-progress">
                  <div class="bar"><i style={`width: ${pct}%`} /></div>
                  <div class="small muted">
                    {job.stage && job.stage.startsWith('convert')
                      ? `正在转换 ${job.done_count}/${job.total_count}（${job.stage}）`
                      : job.status === 'queued' ? '排队中' : '正在准备…'}
                  </div>
                </div>
              ) : null}

              {job.error_detail ? (
                <div class="alert warn small">{job.error_detail}</div>
              ) : null}

              {job.formats.length ? (
                <div class="small muted convert-formats">目标：{job.formats.map((f) => `.${f}`).join(' ')}</div>
              ) : null}

              {canDownload ? (
                <div class="convert-outputs">
                  {job.outputs.map((out) => (
                    <div class="convert-output">
                      <span>{out.name}</span>
                      <span class="small muted">{fmtBytes(out.bytes)}</span>
                      <button type="button" class="btn small btn-ghost"
                              disabled={downloading !== ''}
                              onClick={() => void saveArtifact(job, 'output', out)}>
                        下载 .{out.format}
                      </button>
                    </div>
                  ))}
                  <div class="convert-output convert-output-all">
                    <span>全部打包（ZIP）</span>
                    <span class="small muted">{job.outputs.length} 个文件</span>
                    <button type="button" class="btn small"
                            disabled={downloading !== ''}
                            onClick={() => void saveArtifact(job, 'bundle')}>
                      下载全部
                    </button>
                  </div>
                </div>
              ) : null}

              <div class="convert-job-foot">
                <span class="small muted">
                  {cleaned
                    ? '已确认保存，源文件与全部产物已删除。'
                    : job.status === 'expired'
                      ? '已到期，源文件与产物已删除。'
                      : job.expires_at
                        ? `将在 ${fmtDateTime(job.expires_at)} 过期并删除源文件与全部产物。`
                        : `未确认保存的任务按 ${ttlText(job.ttl_seconds)} 保留（完成后开始计时）。`}
                </span>
                <span class="convert-actions">
                  {job.status === 'failed' || job.status === 'cancelled' ? (
                    <button type="button" class="btn small btn-ghost" onClick={() => void retry(job)}>重试</button>
                  ) : null}
                  {job.status === 'queued' || job.status === 'running' ? (
                    <button type="button" class="btn small btn-ghost" onClick={() => void cancel(job)}>取消</button>
                  ) : null}
                </span>
              </div>
            </article>
          );
        })}
      </section>
    </>
  );
}
