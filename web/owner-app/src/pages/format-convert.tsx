import { PagedTableBody } from '@shared/table-pagination';
import { useEffect, useRef, useState } from 'preact/hooks';
import { messageFor } from '@shared/errors';
import {
  ownerApi,
  type ConvertCapabilities,
  type ConvertJob,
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
  receipt: string;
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

function ttlText(seconds: number): string {
  if (seconds <= 0) return '—';
  if (seconds % 86400 === 0) return `${seconds / 86400} 天`;
  if (seconds % 3600 === 0) return `${seconds / 3600} 小时`;
  if (seconds % 60 === 0) return `${seconds / 60} 分钟`;
  return `${seconds} 秒`;
}

function jobFiles(job: ConvertJob) {
  return [
    ...job.sources.map((item) => ({ ...item, key: `s:${item.id}`, sourceId: item.id, label: '源文件' })),
    ...job.outputs.map((item) => ({ ...item, key: `o:${item.id}`, sourceId: item.source_id, label: '转换结果' })),
  ];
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
  const [files, setFiles] = useState<File[]>([]);
  const [selection, setSelection] = useState<{ id: number; files: string[] } | null>(null);
  const [formats, setFormats] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [downloading, setDownloading] = useState('');
  const [pending, setPending] = useState<SavePending | null>(null);
  const fileInput = useRef<HTMLInputElement | null>(null);

  const fileTypes = files.map((file) => guessMediaType(caps, file.name));
  const validTypes = fileTypes.length > 0 && fileTypes.every(Boolean);
  const mixed = fileTypes.includes('audio') && fileTypes.includes('video');
  const targets = caps && validTypes ? caps.outputs[fileTypes.includes('audio') ? 'audio' : 'video'] : [];
  const totalBytes = files.reduce((total, file) => total + file.size, 0);
  const uploadLimit = caps ? `${caps.limits.max_input_bytes / 1_000_000} MB` : '—';
  const canSubmit = !!caps && validTypes && files.length <= caps.limits.max_sources
    && totalBytes <= caps.limits.max_input_bytes && formats.length > 0 && !busy;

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

  function pickFiles(next: File[]) {
    setErr('');
    setNote('');
    setFiles(next);
    const types = next.map((file) => guessMediaType(caps, file.name));
    if (caps && next.reduce((total, file) => total + file.size, 0) > caps.limits.max_input_bytes) {
      setErr(`单次上传的文件总大小超过 ${uploadLimit}。`);
    } else if (caps && next.length > caps.limits.max_sources) {
      setErr(`单次最多选择 ${caps.limits.max_sources} 个源文件。`);
    } else if (types.includes(null)) {
      setErr('所选文件中有不支持的扩展名，请查看支持列表。');
    }
    setFormats(!types.length || types.includes(null) ? [] : [types.includes('audio') ? 'mp3' : 'mp4']);
  }

  function toggleFormat(fmt: string) {
    setFormats((current) => current.includes(fmt)
      ? current.filter((f) => f !== fmt)
      : current.length >= (caps?.limits.max_formats ?? 6) ? current : [...current, fmt]);
  }

  async function submit() {
    if (!canSubmit) return;
    setBusy(true);
    setErr('');
    setNote('');
    try {
      await ownerApi.convertCreate(files, formats);
      setNote(`已上传 ${files.length} 个文件，正在按同一组目标格式转换。`);
      setFiles([]);
      setFormats([]);
      if (fileInput.current) fileInput.current.value = '';
      await load();
    } catch (e) {
      setErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  async function saveArtifact(job: ConvertJob, keys: string[]) {
    if (!keys.length || downloading || pending) return;
    setDownloading(String(job.id));
    setErr('');
    setNote('');
    let writable: WritableFile | undefined;
    try {
      const picker = (window as WindowWithPicker).showSaveFilePicker;
      const suggested = keys.length === 1
        ? jobFiles(job).find((file) => file.key === keys[0])!.name.replace(/[\\/:*?"<>|]/g, '_')
        : `转换任务-${job.id}.zip`;
      const handle = typeof picker === 'function' ? await picker.call(window, { suggestedName: suggested }) : null;
      const res = await ownerApi.convertDownload(job.id, keys);
      const expected = res.headers.get('X-GetMedia-SHA256') ?? '';
      const receipt = res.headers.get('X-GetMedia-Download-Receipt') ?? '';
      const expectedSize = Number(res.headers.get('Content-Length'));
      if (!Number.isSafeInteger(expectedSize) || expectedSize <= 0
          || !/^[0-9a-f]{64}$/.test(expected) || !/^[0-9a-f]{64}$/.test(receipt)) {
        throw new Error('服务器未返回完整的文件信息，请重新下载。');
      }
      const saved = { job, receipt, name: suggested, size: expectedSize, sha256: expected };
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
          receipt, size: expectedSize, sha256: expected,
        });
        setPending(null);
        setSelection(null);
        setNote('已保存，服务器已删除这个任务的源文件与全部产物。');
        await load();
      } else {
        const blob = await res.blob();
        if (blob.size !== expectedSize) {
          throw new Error('下载大小与服务器不一致，服务器文件已保留，请重新下载。');
        }
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = suggested;
        a.rel = 'noopener';
        a.hidden = true;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setPending({ ...saved, url });
        setNote('文件已交给浏览器保存。保存成功后请点「确认已保存」，确认会删除本任务全部文件。');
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
        receipt: pending.receipt,
        size: pending.size,
        sha256: pending.sha256,
      });
      if (pending.url) URL.revokeObjectURL(pending.url);
      setPending(null);
      setSelection(null);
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
        sub="批量上传音视频，统一转换成所选格式。下载时可同时选取源文件和转换结果。"
      />

      <div class="alert warn">
        文件将在转换完成 <strong>{caps ? ttlText(caps.ttl_seconds) : '—'}</strong>后自动删除，请尽快下载。
        首次确认保存成功后，服务器会立即删除该任务的所有源文件和转换结果。请在下载前一次选齐。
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
          <button type="button" class="btn btn-ghost" disabled={busy} onClick={() => {
            if (pending.url) URL.revokeObjectURL(pending.url);
            setPending(null);
            setNote('');
          }}>暂不确认</button>
        </div>
      ) : null}

      <section class="convert-upload">
        <h2>上传与目标格式</h2>
        <div class="convert-file">
          <input
            ref={fileInput}
            type="file"
            multiple
            aria-label="选择要转换的音视频文件"
            accept={caps ? [...caps.inputs.audio, ...caps.inputs.video].map((e) => `.${e}`).join(',') : undefined}
            onChange={(e) => pickFiles(Array.from(e.currentTarget.files ?? []))}
          />
          <span class="small muted">
            {files.length ? `已选 ${files.length} 个文件 · ${fmtBytes(totalBytes)}` : '还没有选择文件'}
          </span>
        </div>
        {files.length > 0 && <ul class="convert-selected small">{files.map((file, index) =>
          <li key={index}>{file.name}</li>)}</ul>}

        {validTypes ? (
          <div class="convert-targets">
            <div class="small muted">
              {mixed ? '这批文件同时包含音频和视频，统一转为音频格式。' : '所有源文件共用以下目标格式。'}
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
          <button type="button" class="btn" disabled={!canSubmit}
                  onClick={() => void submit()}>
            {busy ? '正在上传…' : '开始转换'}
          </button>
          <span class="small muted">
            单次上传合计 ≤ {uploadLimit}，最多 {caps?.limits.max_sources ?? '—'} 个文件。
            单个文件时长 ≤ {caps ? fmtDuration(caps.limits.max_duration_seconds) : '—'}；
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
          <PagedTableBody columns={3} label="支持格式分页">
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
          </PagedTableBody>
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
          const choices = selection?.id === job.id ? selection.files : null;
          const available = choices ? jobFiles(job) : [];
          const canDownload = job.status === 'done' && !cleaned && job.outputs.length > 0;
          const pct = job.total_count > 0 ? Math.round(job.done_count / job.total_count * 100) : 0;
          return (
            <article key={job.id} class={`convert-job${cleaned ? ' cleaned' : ''}`}>
              <div class="convert-job-head">
                <div class="convert-job-title">
                  <strong>{job.source_name}{job.sources.length > 1 ? ` 等 ${job.sources.length} 个文件` : ''}</strong>
                  <span class={`tag ${STATUS_TONE[job.status] ?? 'st-new'}`}>{STATUS_LABEL[job.status] ?? job.status}</span>
                  <span class="small muted">
                    {job.media_type === 'mixed' ? '音视频混合' : job.media_type === 'audio' ? '音频' : '视频'} · {fmtBytes(job.bytes)}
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

              {canDownload && (
                <div class="convert-download">
                  <button type="button" class="btn small" aria-expanded={choices !== null}
                          aria-controls={`convert-download-${job.id}`}
                          disabled={!!downloading || !!pending}
                          onClick={() => setSelection(choices ? null : { id: job.id, files: [] })}>
                    下载
                  </button>
                  {choices !== null && (
                    <fieldset id={`convert-download-${job.id}`} class="convert-picker">
                      <legend>选择要下载的文件</legend>
                      <p class="small">
                        保存成功后立即删除本任务全部 {available.length} 个文件，包括未选的文件。
                        选一个直接保存，选多个将打包为 ZIP。
                      </p>
                      <div class="convert-actions">
                        <button type="button" class="btn small btn-ghost" disabled={!!downloading || !!pending}
                                onClick={() => setSelection({ id: job.id, files: available.map((item) => item.key) })}>全选</button>
                        <button type="button" class="btn small btn-ghost" disabled={!!downloading || !!pending}
                                onClick={() => setSelection({ id: job.id, files: [] })}>清空</button>
                      </div>
                      <div class="convert-choices">
                        {available.map((item) => (
                          <label class="convert-choice" key={item.key}>
                            <input type="checkbox" checked={choices.includes(item.key)} disabled={!!downloading || !!pending}
                              onChange={() => setSelection({ id: job.id, files: choices.includes(item.key)
                                ? choices.filter((key) => key !== item.key) : [...choices, item.key] })} />
                            <span>{item.name}</span>
                            <span class="small muted">{item.label}{job.sources.length > 1 ? ` #${item.sourceId}` : ''} · {fmtBytes(item.bytes)}</span>
                          </label>
                        ))}
                      </div>
                      <button type="button" class="btn small" disabled={!choices.length || !!downloading || !!pending}
                              onClick={() => void saveArtifact(job, choices)}>
                        {downloading ? '正在下载…' : `保存所选文件（${choices.length}）`}
                      </button>
                    </fieldset>
                  )}
                </div>
              )}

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
