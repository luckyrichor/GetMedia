import { useEffect, useRef, useState } from 'preact/hooks';
import { messageFor } from '@shared/errors';
import {
  ownerApi,
  type ConvertCapabilities,
  type ConvertJob,
} from '../api';
import { MultiSelect } from '../select';
import {
  ErrorBox, fmtBytes, fmtDateTime, fmtDuration, fmtTime, Loading, PageHead,
} from '../ui';

const STATUS_LABEL: Record<string, string> = {
  queued: '排队中',
  running: '转换中',
  done: '已完成',
  failed: '失败',
  cancelled: '已取消',
};

const STATUS_TONE: Record<string, string> = {
  queued: 'st-new', running: 'st-new', done: 'st-handled',
  failed: 'st-bad', cancelled: 'st-bad',
};

interface SavePending {
  job: ConvertJob;
  receipt: string;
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
  return {
    sources: job.sources.map((item) => ({ ...item, key: `s:${item.id}`, format: extension(item.name) })),
    outputs: job.outputs.map((item) => ({ ...item, key: `o:${item.id}` })),
  };
}

function extension(name: string) {
  return name.includes('.') ? name.split('.').pop()!.toLowerCase() : '';
}

function guessMediaType(caps: ConvertCapabilities | null, name: string): 'audio' | 'video' | null {
  if (!caps) return null;
  const ext = extension(name);
  if (caps.inputs.audio.includes(ext)) return 'audio';
  if (caps.inputs.video.includes(ext)) return 'video';
  return null;
}

function batchTargets(caps: ConvertCapabilities | null, files: File[]) {
  const types = new Set(files.map((file) => guessMediaType(caps, file.name)));
  const hasAudio = types.has('audio');
  const mixed = hasAudio && types.has('video');
  const targets = !caps || !files.length || types.has(null) ? []
    : mixed ? caps.outputs.audio.filter((format) => caps.outputs.video.includes(format))
      : caps.outputs[hasAudio ? 'audio' : 'video'];
  return { targets, mixed, hasAudio };
}

function uploadSize(bytes: number) {
  if (bytes > 0 && bytes < 10_000) return '< 0.01 MB';
  return `${Number((bytes / 1_000_000).toFixed(2))} MB`;
}

function jobTime(unix: number, now: number) {
  const date = new Date(unix * 1000);
  const today = new Date(now);
  const yesterday = new Date(now);
  yesterday.setDate(yesterday.getDate() - 1);
  const day = date.toDateString();
  const label = day === today.toDateString() ? '今天' : day === yesterday.toDateString() ? '昨天'
    : `${date.getMonth() + 1}月${date.getDate()}日`;
  return `${label} ${fmtTime(unix).slice(-5)}`;
}

function Expiry({ expires, now }: { expires: number; now: number }) {
  const remaining = Math.max(0, expires - now / 1000);
  const urgent = remaining < 8 * 3600;
  const duration = remaining < 3600 ? `${Math.ceil(remaining / 60)} 分钟` : `${Math.ceil(remaining / 3600)} 小时`;
  return <span class={`small ${urgent ? 'convert-urgent' : 'muted'}`} title={fmtDateTime(expires)}>
    约 {duration}后删除{urgent ? '，请尽快下载' : ''}
  </span>;
}

function ConvertIcon({ kind }: { kind: 'clock' | 'upload' }) {
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"
         stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      {kind === 'clock'
        ? <><circle cx="12" cy="12" r="9" /><path d="M12 7v5l3 2" /></>
        : <path d="M12 16V4m-5 5 5-5 5 5M4 16v4h16v-4" />}
    </svg>
  );
}

function MediaTile({ video, text }: { video: boolean; text?: string }) {
  return <span class={`convert-tile ${video ? 'video' : 'audio'}`} aria-hidden="true">{text ?? (video ? '视' : '音')}</span>;
}

function DownloadGroup({ title, label, items, selected, disabled, onChange }: {
  title: string;
  label: '结果' | '源文件';
  items: ReturnType<typeof jobFiles>['sources'];
  selected: Set<string>;
  disabled: boolean;
  onChange: (keys: string[], checked: boolean) => void;
}) {
  const count = items.filter((item) => selected.has(item.key)).length;
  const partial = count > 0 && count < items.length;
  return (
    <div class="convert-group" role="group" aria-label={title}>
      <label class="convert-group-title">
        <input type="checkbox" checked={items.length > 0 && count === items.length}
               disabled={disabled || !items.length} aria-label={`全选${title}`}
               ref={(node) => { if (node) node.indeterminate = partial; }}
               onChange={(event) => onChange(items.map((item) => item.key), event.currentTarget.checked)} />
        <strong>{title} · {items.length} 个</strong>
      </label>
      <ul class="convert-files">
        {items.map((item) => (
          <li key={item.key}>
            <label class="convert-file-row download">
              <input type="checkbox" aria-label={item.name} checked={selected.has(item.key)} disabled={disabled}
                     onChange={(event) => onChange([item.key], event.currentTarget.checked)} />
              <MediaTile video={item.media_type === 'video'} text={item.format.toUpperCase() || '—'} />
              <span class="convert-download-name">{item.name}</span>
              <span class={`tag convert-file-label${label === '结果' ? ' is-output' : ''}`}>{label}</span>
              <span class="small muted convert-file-size">{fmtBytes(item.bytes)}</span>
            </label>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function FormatConvertPage() {
  const [caps, setCaps] = useState<ConvertCapabilities | null>(null);
  const [jobs, setJobs] = useState<ConvertJob[]>([]);
  const [phase, setPhase] = useState<'loading' | 'ok' | 'error'>('loading');
  const [err, setErr] = useState('');
  const [note, setNote] = useState<{ message: string; saved?: true } | null>(null);
  const [files, setFiles] = useState<File[]>([]);
  const [expanded, setExpanded] = useState<Set<number> | null>(null);
  const [choicesByJob, setChoicesByJob] = useState<Record<number, string[]>>({});
  const [rejected, setRejected] = useState<string[]>([]);
  const [dragging, setDragging] = useState(false);
  const dragDepth = useRef(0);
  const [now, setNow] = useState(() => Date.now());
  const [formats, setFormats] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [downloading, setDownloading] = useState('');
  const [pendingByJob, setPendingByJob] = useState<Record<number, SavePending>>({});
  const [confirming, setConfirming] = useState<number | null>(null);
  const fileInput = useRef<HTMLInputElement | null>(null);
  const loadId = useRef(0);

  useEffect(() => {
    if (!note?.saved) return;
    const timer = window.setTimeout(() => {
      setNote((current) => current === note ? null : current);
    }, 5000);
    return () => window.clearTimeout(timer);
  }, [note]);

  const { targets, mixed } = batchTargets(caps, files);
  const totalBytes = files.reduce((total, file) => total + file.size, 0);
  const uploadLimit = caps ? uploadSize(caps.limits.max_input_bytes) : '—';
  const overBytes = !!caps && totalBytes > caps.limits.max_input_bytes;
  const overCount = !!caps && files.length > caps.limits.max_sources;
  const canSubmit = !!caps && files.length > 0 && !overBytes && !overCount
    && formats.length > 0 && formats.every((format) => targets.includes(format)) && !busy;
  const visibleJobs = jobs.filter((job) => job.status !== 'expired' && job.acked_at == null
    && (job.expires_at == null || job.expires_at * 1000 > now))
    .sort((a, b) => b.created_at - a.created_at || b.id - a.id);

  useEffect(() => {
    if (!jobs.length) return;
    const timer = window.setInterval(() => setNow(Date.now()), 15_000);
    return () => window.clearInterval(timer);
  }, [jobs.length]);

  useEffect(() => {
    Object.values(pendingByJob).forEach((pending) => {
      const job = jobs.find((item) => item.id === pending.job.id) ?? pending.job;
      if (job.status === 'expired' || job.acked_at != null || (job.expires_at && job.expires_at * 1000 <= now)) {
        clearPending(pending);
      }
    });
  }, [jobs, now, pendingByJob]);

  async function load(showSpinner = false) {
    const requestId = ++loadId.current;
    if (showSpinner) setPhase('loading');
    try {
      const [c, list] = await Promise.all([ownerApi.convertCapabilities(), ownerApi.convertList(20)]);
      if (requestId !== loadId.current) return;
      setCaps(c);
      setJobs(list.items);
      setNow(Date.now());
      setPhase('ok');
    } catch (e) {
      if (requestId !== loadId.current) return;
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

  function updateFiles(next: File[]) {
    setErr('');
    setNote(null);
    setFiles(next);
    const { targets: available, hasAudio } = batchTargets(caps, next);
    setFormats((current) => {
      const kept = current.filter((format) => available.includes(format));
      if (kept.length || !available.length) return kept;
      const preferred = hasAudio ? 'mp3' : 'mp4';
      return [available.includes(preferred) ? preferred : available[0]!];
    });
  }

  function appendFiles(incoming: File[]) {
    const accepted = incoming.filter((file) => guessMediaType(caps, file.name));
    setRejected(incoming.filter((file) => !guessMediaType(caps, file.name)).map((file) => file.name));
    updateFiles([...files, ...accepted]);
  }

  function setChoices(id: number, choices: string[]) {
    setChoicesByJob((current) => ({ ...current, [id]: choices }));
  }

  async function submit() {
    if (!canSubmit) return;
    setBusy(true);
    setErr('');
    setNote(null);
    try {
      await ownerApi.convertCreate(files, formats);
      setNote({ message: `已上传 ${files.length} 个文件，正在按同一组目标格式转换。` });
      setFiles([]);
      setFormats([]);
      setRejected([]);
      if (fileInput.current) fileInput.current.value = '';
      await load();
    } catch (e) {
      setErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  function rememberPending(pending: SavePending) {
    setPendingByJob((current) => ({ ...current, [pending.job.id]: pending }));
  }

  function clearPending(pending: SavePending) {
    if (pending.url) URL.revokeObjectURL(pending.url);
    setPendingByJob((current) => {
      const next = { ...current };
      delete next[pending.job.id];
      return next;
    });
  }

  async function saveArtifact(job: ConvertJob, keys: string[]) {
    if (!keys.length || downloading || pendingByJob[job.id]) return;
    setDownloading(String(job.id));
    setErr('');
    setNote(null);
    let writable: WritableFile | undefined;
    try {
      const picker = (window as WindowWithPicker).showSaveFilePicker;
      const { sources, outputs } = jobFiles(job);
      const suggested = keys.length === 1
        ? [...sources, ...outputs].find((file) => file.key === keys[0])!.name.replace(/[\\/:*?"<>|]/g, '_')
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
      const saved = { job, receipt, size: expectedSize, sha256: expected };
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
        rememberPending(saved);
        await ownerApi.convertAck(job.id, {
          receipt, size: expectedSize, sha256: expected,
        });
        clearPending(saved);
        setJobs((current) => current.filter((item) => item.id !== job.id));
        setNote({ message: '已保存，服务器已删除这个任务的源文件与全部产物。', saved: true });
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
        rememberPending({ ...saved, url });
      }
    } catch (e) {
      await writable?.abort().catch(() => undefined);
      if (!(e instanceof DOMException && e.name === 'AbortError')) setErr(messageFor(e));
    } finally {
      setDownloading('');
    }
  }

  async function confirmSaved(pending: SavePending) {
    if (confirming != null) return;
    setConfirming(pending.job.id);
    setErr('');
    try {
      await ownerApi.convertAck(pending.job.id, {
        receipt: pending.receipt,
        size: pending.size,
        sha256: pending.sha256,
      });
      clearPending(pending);
      setJobs((current) => current.filter((item) => item.id !== pending.job.id));
      setNote({ message: '已确认保存，服务器已删除这个任务的源文件与全部产物。', saved: true });
      await load();
    } catch (e) {
      setErr(`文件已保存，但通知服务器失败：${messageFor(e)}`);
    } finally {
      setConfirming(null);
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
  if (phase === 'error' || !caps) return <ErrorBox message={err} retry={() => void load(true)} />;

  const chooseFiles = (
    <button type="button" class="btn btn-ghost" disabled={busy}
            onClick={() => fileInput.current?.click()}>选择文件</button>
  );

  return (
    <>
      <PageHead title="格式转换" />

      <div class="alert warn convert-retention">
        <ConvertIcon kind="clock" />
        <span>
          文件将在转换完成 <strong>{ttlText(caps.ttl_seconds)}</strong> 后自动删除，请尽快下载。
          首次确认保存成功后，服务器会立即删除该任务的所有源文件和转换结果，请在下载前一次选齐。
        </span>
      </div>

      {err && <div class="alert warn convert-message" role="alert">{err}</div>}
      {note && (
        <div class={`alert info convert-message${note.saved ? ' convert-saved-note' : ''}`}>
          <span role="status">{note.message}</span>
          {note.saved && <button type="button" class="btn btn-ghost small"
                                 aria-label="关闭保存提示" onClick={() => setNote(null)}>×</button>}
        </div>
      )}

      <section class="convert-upload" aria-label="上传音视频文件">
        <input ref={fileInput} type="file" hidden multiple disabled={busy}
               aria-label="选择要转换的音视频文件"
               accept={[...caps.inputs.audio, ...caps.inputs.video].map((ext) => `.${ext}`).join(',')}
               onChange={(event) => {
                 appendFiles(Array.from(event.currentTarget.files ?? []));
                 event.currentTarget.value = '';
               }} />
        <div class={`convert-drop${files.length ? ' compact' : ''}${dragging ? ' dragging' : ''}`}
             onDragEnter={(event) => {
               if (!event.dataTransfer?.types.includes('Files')) return;
               event.preventDefault();
               if (!busy && ++dragDepth.current === 1) setDragging(true);
             }}
             onDragOver={(event) => {
               event.preventDefault();
               if (event.dataTransfer) event.dataTransfer.dropEffect = busy ? 'none' : 'copy';
             }}
             onDragLeave={() => {
               dragDepth.current = Math.max(0, dragDepth.current - 1);
               if (dragDepth.current === 0) setDragging(false);
             }}
             onDrop={(event) => {
               event.preventDefault();
               dragDepth.current = 0;
               setDragging(false);
               if (!busy && event.dataTransfer?.files.length) appendFiles(Array.from(event.dataTransfer.files));
             }}>
          <span class="convert-upload-icon"><ConvertIcon kind="upload" /></span>
          <strong>{files.length ? '继续拖入文件，追加到本次任务' : '把音视频文件拖到这里'}</strong>
          {chooseFiles}
          {!files.length && <span class="small muted">
            单次合计 ≤ {uploadLimit} · 最多 {caps.limits.max_sources} 个文件 · 单个时长 ≤ {fmtDuration(caps.limits.max_duration_seconds)}
          </span>}
        </div>

        {!!rejected.length && <ul class="convert-rejected small" role="status">
          {rejected.map((name, index) => <li key={index}>{name} 不支持</li>)}
        </ul>}

        {files.length > 0 && (
          <div class="convert-selection">
            <div class="convert-row">
              <strong>已选 {files.length} 个文件</strong>
              <button type="button" class="btn small btn-ghost" disabled={busy}
                      onClick={() => { setRejected([]); updateFiles([]); }}>清空</button>
            </div>
            <div class={`convert-quota small${overBytes || overCount ? ' over' : ''}`}>
              <progress aria-label="批次上传额度" value={Math.min(totalBytes, caps.limits.max_input_bytes)}
                        max={caps.limits.max_input_bytes} />
              <span>合计 {uploadSize(totalBytes)} / {uploadLimit}</span>
            </div>
            {(overBytes || overCount) && <div class="convert-over small" role="alert">
              {overBytes && <div>单次上传的文件总大小超过 {uploadLimit}。</div>}
              {overCount && <div>单次最多选择 {caps.limits.max_sources} 个源文件。</div>}
            </div>}
            <ul class="convert-files">
              {files.map((file, index) => (
                <li key={index} class="convert-file-row upload">
                  <MediaTile video={guessMediaType(caps, file.name) === 'video'} />
                  <span class="convert-upload-name" title={file.name}>{file.name}</span>
                  <span class="small muted convert-file-size">{fmtBytes(file.size)}</span>
                  <button type="button" class="btn small btn-ghost convert-remove" aria-label={`移除 ${file.name}`}
                          disabled={busy} onClick={() => updateFiles(files.filter((_, i) => i !== index))}>×</button>
                </li>
              ))}
            </ul>
          </div>
        )}

        <div class="convert-submit">
          <div class="convert-targets">
            <div class="convert-target-control">
              <strong>输出格式：</strong>
              <MultiSelect values={formats} options={targets.map((value) => ({ value, label: `.${value}` }))}
                           onChange={setFormats} maxSelections={caps.limits.max_formats}
                           delimiter=" · " ariaLabel="输出格式" fitViewport disabled={!files.length || !targets.length || busy}
                           placeholder={files.length ? '没有共同支持的格式' : '先选择文件'} />
            </div>
            {mixed && <span class="small muted">批次里同时有音频和视频，所以只列出共同支持的音频格式，视频会抽出音轨。</span>}
          </div>
          <button type="button" class="btn" disabled={!canSubmit} onClick={() => void submit()}>
            {busy ? '正在上传…' : `开始转换 · ${files.length} 个文件`}
          </button>
        </div>
      </section>

      {visibleJobs.length > 0 && (
        <section class="convert-jobs" aria-labelledby="convert-jobs-title">
          <div class="convert-row">
            <h2 id="convert-jobs-title">未过期的任务 · {visibleJobs.length}</h2>
            <span class="small muted">每个任务单独下载，互不影响</span>
          </div>
          {visibleJobs.map((job) => {
            const open = expanded?.has(job.id) ?? visibleJobs.length === 1;
            const { sources, outputs } = jobFiles(job);
            const available = [...outputs, ...sources];
            const choices = choicesByJob[job.id]?.filter((key) => available.some((item) => item.key === key))
              ?? outputs.map((item) => item.key);
            const selectedKeys = new Set(choices);
            const selectedBytes = available.reduce((sum, item) => sum + (selectedKeys.has(item.key) ? item.bytes : 0), 0);
            const inProgress = job.status === 'queued' || job.status === 'running';
            const jobPending = pendingByJob[job.id];
            const saving = downloading === String(job.id);
            const downloadLocked = !!downloading || !!jobPending;
            const contentId = `convert-task-${job.id}`;
            function updateChoices(keys: string[], checked: boolean) {
              const group = new Set(keys);
              setChoices(job.id, checked ? [...new Set([...choices, ...keys])] : choices.filter((key) => !group.has(key)));
            }
            return (
              <article key={job.id} class={`convert-job${open ? ' expanded' : ''}`}>
                <div class="convert-job-head">
                  <div class="convert-job-title">
                    <h3>{jobTime(job.created_at, now)} · {sources.length} 个文件{job.formats.length > 0
                      && ` → ${job.formats.map((format) => `.${format}`).join(' ')}`}</h3>
                    {job.status === 'done' && job.expires_at && <Expiry expires={job.expires_at} now={now} />}
                    {inProgress && <span class="small muted">合计 {fmtBytes(job.bytes)}</span>}
                  </div>
                  <span class={`tag ${STATUS_TONE[job.status] ?? 'st-new'}`}>{STATUS_LABEL[job.status]}
                    {job.status === 'running' && ` ${job.done_count}/${job.total_count}`}</span>
                  <button type="button" class="btn small btn-ghost convert-expand" aria-expanded={open}
                          aria-controls={contentId} onClick={() => setExpanded((current) => {
                            const next = new Set(current ?? (visibleJobs.length === 1 ? [job.id] : []));
                            if (next.has(job.id)) next.delete(job.id);
                            else next.add(job.id);
                            return next;
                          })}>
                    {open ? '收起' : '展开'} <span aria-hidden="true">{open ? '↑' : '↓'}</span>
                  </button>
                </div>

                <div id={contentId} hidden={!open}>
                  {open && <div class="convert-job-body">
                    {job.error_detail && <div class="alert warn small convert-message">{job.error_detail}</div>}
                    {job.status === 'done' && outputs.length > 0 && <>
                      <div class="alert warn small convert-message">
                        请一次选齐再保存。确认保存成功后，只会立即删除本任务的全部文件（含未勾选的），其他任务不受影响。
                      </div>
                      <DownloadGroup title="转换结果" label="结果" items={outputs} selected={selectedKeys}
                                     disabled={downloadLocked} onChange={updateChoices} />
                      <DownloadGroup title="源文件" label="源文件" items={sources} selected={selectedKeys}
                                     disabled={downloadLocked} onChange={updateChoices} />
                      <div class="convert-save convert-row">
                        <div>
                          <strong>已选 {choices.length} 项 · {fmtBytes(selectedBytes)}</strong>
                          <div class="small muted">选多个会打包成 ZIP，选 1 个则直接保存</div>
                        </div>
                        <button type="button" class="btn" disabled={!choices.length || downloadLocked}
                                onClick={() => void saveArtifact(job, choices)}>
                          {saving ? '正在下载…' : choices.length > 1 ? `打包保存 ${choices.length} 个文件` : '保存'}
                        </button>
                      </div>
                      {jobPending && (
                        <div class={`convert-row${jobPending.url ? ' convert-pending' : ''}`}>
                          {jobPending.url && <span class="small">
                            文件保存成功后，请点「确认已保存」。取消、传输失败或校验失败时，文件会保留到期。
                          </span>}
                          <div class="convert-actions">
                            <button type="button" class="btn small" disabled={confirming != null || saving}
                                    onClick={() => void confirmSaved(jobPending)}>
                              {jobPending.url ? '确认已保存' : '重试通知服务器'}
                            </button>
                            <button type="button" class="btn small btn-ghost" disabled={confirming === job.id || saving}
                                    onClick={() => clearPending(jobPending)}>暂不确认</button>
                          </div>
                        </div>
                      )}
                    </>}
                    {inProgress && <>
                      <div class="convert-row">
                        <strong>源文件 · {sources.length} 个</strong>
                        <button type="button" class="btn small btn-ghost" onClick={() => void cancel(job)}>取消</button>
                      </div>
                      <div class="convert-quota small muted">
                        <progress aria-label="转换进度" value={job.done_count} max={Math.max(1, job.total_count)} />
                        <span>{job.done_count}/{job.total_count}</span>
                      </div>
                      <ul class="convert-files">
                        {sources.map((item) => (
                          <li key={item.key} class="convert-file-row source">
                            <MediaTile video={item.media_type === 'video'} />
                            <span>{item.name}</span>
                            <span class="small muted convert-file-size">{fmtBytes(item.bytes)}</span>
                          </li>
                        ))}
                      </ul>
                    </>}
                    {(job.status === 'failed' || job.status === 'cancelled') && (
                      <div>
                        <button type="button" class="btn small btn-ghost" onClick={() => void retry(job)}>重试</button>
                      </div>
                    )}
                  </div>}
                </div>
              </article>
            );
          })}
        </section>
      )}
    </>
  );
}
