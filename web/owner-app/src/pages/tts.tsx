/** 5h：语音合成（Windows TTS worker）。
 *
 * 这一栏只对 admin 且 login_name=luckyrichor 开放（导航、概览卡、直接访问三处都拦）。
 * 页面本身不接触 Windows 路径：服务端给的 `path` 是内部相对路径，原样当作不透明值。
 *
 * 下载是唯一需要小心的流程：
 * 1. 浏览器自己算 sha256，与服务器记录比对；对不上就中止保存、不 ack；
 * 2. 支持 File System Access 的浏览器可以核对文件后直接写盘；
 * 3. 不支持时退回 blob 下载，但必须由用户明确确认「已保存成功」才 ack——
 *    ack 会让服务器删除暂存，抢在用户真正落盘前删掉是不可逆的。
 *
 * 轮询 `/state` 只刷新任务与 worker 状态；已经取到的 job 日志留在内存里，
 * 不因为刷新而清空（state 本身不含日志正文）。
 */
import { useEffect, useRef, useState } from 'preact/hooks';
import { isApiError, messageFor } from '@shared/errors';
import { taskNameProblem } from '@shared/validate';
import {
  ownerApi,
  type TtsCapabilities,
  type TtsFile,
  type TtsJob,
  type TtsJobBody,
  type TtsJobKind,
  type TtsState,
  type TtsTask,
} from '../api';
import { MultiSelect, Select } from '../select';
import {
  ConfirmDialog,
  ErrorBox,
  fmtBytes,
  fmtTime,
  Loading,
  Modal,
  PageHead,
} from '../ui';

const JOB_LABEL: Record<TtsJobKind, string> = {
  separate: '分离音轨',
  convert: '转换音色',
  train: '训练模型',
};

const JOB_STATE: Record<string, string> = {
  queued: '排队中',
  preparing: '准备中',
  running: '运行中',
  uploading_result: '回传产物',
  succeeded: '已完成',
  failed: '失败',
  cancelled: '已取消',
  interrupted: '已中断',
};

const TASK_STATE: Record<string, string> = {
  // 服务端 _task_status 实际只会返回下面这些值；保留旧键只为兼容历史响应。
  draft: '草稿',
  ready: '就绪',
  queued: '排队中',
  running: '进行中',
  done: '已完成',
  failed: '失败',
  cancelled: '已取消',
  created: '已创建',
  preparing: '准备中',
  succeeded: '已完成',
  interrupted: '已中断',
};

const PAGE_POLL_MS = 3000;

function showErr(e: unknown): string {
  if (e instanceof Error && e.name === 'Error' && e.message) return e.message;
  return messageFor(e);
}

/** 阶段与状态是同一件事时不重复显示；worker 传来的英文状态先翻成中文。 */
function phaseText(job: TtsJob): string {
  const raw = (job.phase ?? '').trim();
  if (!raw) return '';
  const label = JOB_STATE[raw] ?? raw;
  const status = JOB_STATE[job.status] ?? job.status;
  return label === status ? '' : label;
}

/** 浏览器端 SHA-256。只用 WebCrypto，不引第三方实现。 */
async function sha256Hex(bytes: ArrayBuffer | Uint8Array): Promise<string> {
  const data = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  const subtle = globalThis.crypto?.subtle;
  if (!subtle) throw new Error('当前浏览器不支持 SHA-256 校验，已停止保存与 ack。');
  const digest = await subtle.digest('SHA-256', data as BufferSource);
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('');
}

interface WritableLike {
  write(data: BufferSource): Promise<void>;
  close(): Promise<void>;
  abort(): Promise<void>;
}
interface FileHandleLike { createWritable(): Promise<WritableLike> }
type SavePicker = (opts?: { suggestedName?: string }) => Promise<FileHandleLike>;
type WindowWithPicker = Window & { showSaveFilePicker?: SavePicker };

function gpuText(gpu: Record<string, unknown> | null): string {
  if (!gpu) return '未上报';
  const name = typeof gpu.name === 'string'
    ? gpu.name
    : typeof gpu.device === 'string' ? gpu.device : null;
  const used = typeof gpu.memory_used === 'number' ? `${fmtBytes(gpu.memory_used)} / ` : '';
  const mem = typeof gpu.memory_total === 'number' ? ` · ${used}${fmtBytes(gpu.memory_total)}` : '';
  if (name) return `${name}${mem}`;
  const raw = JSON.stringify(gpu);
  return raw.length > 140 ? `${raw.slice(0, 137)}…` : raw;
}

function isNum(v: string, min: number, max: number): boolean {
  const n = Number(v);
  return Number.isFinite(n) && n >= min && n <= max;
}
function isInt(v: string, min: number, max: number): boolean {
  const n = Number(v);
  return Number.isInteger(n) && n >= min && n <= max;
}

interface JobDraft {
  kind: TtsJobKind;
  inputIds: string[];
  model: string;
  stem: string;
  format: string;
  voice: string;
  pitch: string;
  indexRate: string;
  f0: string;
  protect: string;
  trainName: string;
  sampleRate: string;
  epochs: string;
  batchSize: string;
  saveEvery: string;
  pretrained: string;
}

/** 文档里的默认值优先；能力清单没有该值时退回第一项（离线时为空）。 */
function pickDefault(values: string[] | undefined, preferred: string): string {
  const list = values ?? [];
  return list.includes(preferred) ? preferred : list[0] ?? '';
}

function draftFor(caps: TtsCapabilities): JobDraft {
  const sep = caps.separation[0];
  const voice = caps.voice[0];
  return {
    kind: 'separate',
    inputIds: [],
    model: sep?.id ?? '',
    stem: 'all',
    // docs/tts-worker.md：分离默认 WAV。
    format: pickDefault(caps.formats, 'wav'),
    voice: voice?.id ?? '',
    pitch: '0',
    // ConvertParams 默认 index_rate=0.75；页面以前是 0.5，会偏离文档默认值。
    indexRate: '0.75',
    // ConvertParams 默认 f0_method=rmvpe。
    f0: pickDefault(caps.f0_methods, 'rmvpe'),
    protect: '0.5',
    trainName: '',
    // TrainParams 默认 40000；44100 不在 32000/40000/48000 里，会直接挡住提交。
    sampleRate: '40000',
    epochs: '20',
    batchSize: '2',
    saveEvery: '5',
    pretrained: 'default',
  };
}

export function TtsPage() {
  const [phase, setPhase] = useState<'loading' | 'ok' | 'off' | 'error'>('loading');
  const [state, setState] = useState<TtsState | null>(null);
  const [err, setErr] = useState('');
  const [note, setNote] = useState('');
  const [name, setName] = useState('');
  const [nameErr, setNameErr] = useState('');
  const [busy, setBusy] = useState(false);
  const [openIds, setOpenIds] = useState<Set<string>>(new Set());
  const [query, setQuery] = useState('');
  const [refreshing, setRefreshing] = useState(false);
  const alive = useRef(true);
  const newTask = useRef<string | null>(null);
  const timer = useRef<number | null>(null);
  /** 手动刷新期间跳过后台轮询；序号让晚到的旧响应不能覆盖新响应。 */
  const manual = useRef(false);
  const seq = useRef(0);

  async function load(initial = false, manualLoad = false): Promise<boolean> {
    const mine = ++seq.current;
    try {
      const next = await ownerApi.ttsState();
      if (!alive.current || mine !== seq.current) return false;
      setState(next);
      setPhase('ok');
      if (initial) setErr('');
      return true;
    } catch (e) {
      if (!alive.current || mine !== seq.current) return false;
      const message = messageFor(e);
      if (isApiError(e) && e.status === 503) {
        setPhase('off');
        setErr(message);
      } else if (manualLoad) {
        // 手动刷新失败给出明确反馈，但已显示的页面不被换成整页错误。
        setErr(`刷新失败：${message}`);
      } else if (initial) {
        setPhase('error');
        setErr(message);
      }
      // 轮询偶发失败不把已显示的页面换成错误页；下一次轮询会自己恢复。
      return false;
    }
  }

  useEffect(() => {
    alive.current = true;
    void load(true);
    timer.current = window.setInterval(() => {
      if (!manual.current) void load(false);
    }, PAGE_POLL_MS);
    return () => {
      alive.current = false;
      if (timer.current !== null) window.clearInterval(timer.current);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!newTask.current || !state?.tasks.some((task) => task.id === newTask.current)) return;
    const title = document.getElementById(`tts-title-${newTask.current}`);
    if (!title) return;
    newTask.current = null;
    title.focus();
  }, [state]);

  async function refreshNow() {
    if (manual.current) return;
    manual.current = true;
    setRefreshing(true);
    setErr('');
    try {
      await load(false, true);
    } finally {
      manual.current = false;
      setRefreshing(false);
    }
  }

  async function createTask() {
    const bad = taskNameProblem(name);
    setNameErr(bad ?? '');
    if (bad) return;
    setBusy(true);
    setErr('');
    setNote('');
    try {
      const t = await ownerApi.ttsCreateTask(name);
      newTask.current = t.id;
      setName('');
      setNameErr('');
      // 搜索框里可能还留着旧关键字；清掉才能看到刚建好的任务并保持展开。
      setQuery('');
      // 只追加新任务，不收起用户已经展开的其他任务。
      setOpenIds((prev) => {
        const next = new Set(prev);
        next.add(t.id);
        return next;
      });
      setNote(`已新建任务「${t.name}」。下一步上传素材，或直接用已有文件建任务。`);
      await load();
    } catch (e) {
      setErr(showErr(e));
    } finally {
      setBusy(false);
    }
  }

  function toggleTask(id: string) {
    setOpenIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  if (phase === 'loading') return <Loading what="语音合成" />;
  if (phase === 'error') return <ErrorBox message={err} retry={() => void load(true)} />;

  if (phase === 'off') {
    return (
      <>
        <PageHead title="语音合成" />
        <div class="alert warn">
          <strong>语音合成当前不可用。</strong> {err || '服务端还没有配置 TTS。'}
          <p class="small muted" style="margin:6px 0 0">
            未配置时 `/v2/tts/state` 统一返回 503；这不是页面故障，也不会影响其他栏目。
          </p>
        </div>
        <p>
          <button type="button" class="btn btn-ghost" onClick={() => void load(true)}>重试</button>
        </p>
      </>
    );
  }

  const worker = state?.worker;
  const tasks = state?.tasks ?? [];
  const caps = worker?.capabilities ?? {
    separation: [], voice: [], pretrained: [], f0_methods: [], formats: [],
  };
  const used = state?.staging.used ?? 0;
  const limit = state?.staging.limit ?? 0;
  const pct = limit > 0 ? Math.min(100, Math.round((used / limit) * 100)) : 0;
  const needle = query.trim().toLocaleLowerCase();
  const matches = (t: TtsTask) => !needle || t.name.toLocaleLowerCase().includes(needle);
  const shown = tasks.filter(matches);
  // 系统状态按全部任务的作业统计，不受上面的任务名搜索影响。
  const allJobs = tasks.flatMap((t) => t.jobs);
  const activeJob = worker?.active_job ? allJobs.find((j) => j.id === worker.active_job) : undefined;
  const queuedJobs = allJobs.filter((j) => j.status === 'queued').length;
  const runningJobs = allJobs.filter(
    (j) => j.status === 'preparing' || j.status === 'running' || j.status === 'uploading_result',
  ).length;

  return (
    <div class="tts-page">
      <PageHead
        title="语音合成"
        actions={
          <button type="button" class="btn tts-secondary tts-refresh" disabled={refreshing}
                  aria-busy={refreshing} onClick={() => void refreshNow()}>
            <span class="tts-refresh-icon" aria-hidden="true" />
            {refreshing ? '刷新中…' : '刷新'}
          </button>
        }
      />

      {note && <div class="tts-feedback tts-feedback-ok" role="status">{note}</div>}
      {err && <div class="tts-feedback tts-feedback-bad" role="alert">{err}</div>}

      <section class="tts-overview" aria-label="系统概览">
        <div class="tts-metric">
          <span class="tts-metric-label">Worker</span>
          <div class="tts-metric-value"><Status tone={worker?.online ? 'good' : 'danger'}>{worker?.online ? '在线' : '离线'}</Status></div>
          <div class="tts-metric-detail">{gpuText(worker?.gpu ?? null)}</div>
        </div>
        <div class="tts-metric">
          <span class="tts-metric-label">当前执行</span>
          <div class="tts-metric-value">
            <Status tone={worker?.active_job ? 'active' : 'neutral'}>
              {worker?.active_job ? (activeJob ? JOB_LABEL[activeJob.kind] : '执行中') : '空闲'}
            </Status>
          </div>
          <div class="tts-metric-detail">排队作业 {queuedJobs} 个 · 执行中 {runningJobs} 个</div>
        </div>
        <div class="tts-metric">
          <span class="tts-metric-label">服务器暂存</span>
          <div class="tts-metric-value">
            {fmtBytes(used)} <span class="tts-metric-detail">/ {limit > 0 ? fmtBytes(limit) : '未限制'}</span>
          </div>
          {limit > 0 && <progress class="tts-meter" aria-label="暂存占用" value={pct} max={100} />}
          <div class="tts-metric-detail">
            {limit > 0 ? `${pct}% 已用 · 剩余 ${fmtBytes(Math.max(0, limit - used))}` : '未上报上限'}
          </div>
        </div>
        <div class="tts-metric">
          <span class="tts-metric-label">能力</span>
          <div class="tts-metric-value">{caps.separation.length + caps.voice.length} 个模型</div>
          <div class="tts-metric-detail">
            分离 {caps.separation.length} · 音色 {caps.voice.length} · 预训练 {caps.pretrained.length} · 格式 {caps.formats.length}
          </div>
        </div>
      </section>

      {!worker?.online && (
        <div class="alert warn small">
          worker 没有心跳；能力列表可能停留在最后一次上报。任务仍可创建与上传，但会停在队列里，等 worker 上线后再执行。
        </div>
      )}

      <section class="tts-workspace" aria-labelledby="tts-tasks-heading">
        <div class="tts-section-head">
          <h2 id="tts-tasks-heading">任务</h2>
          <span class="tts-count">共 {tasks.length} 个任务</span>
        </div>
        <form class="tts-create-row" onSubmit={(e) => {
          e.preventDefault();
          if (!busy && name) void createTask();
        }}>
          <div class="field tts-create-field">
            <label for="tts-task-name">任务名</label>
            <input
              id="tts-task-name"
              type="text"
              aria-invalid={Boolean(nameErr)}
              aria-describedby={nameErr ? 'tts-task-name-error' : undefined}
              value={name}
              onInput={(e) => {
                setName((e.target as HTMLInputElement).value);
                if (nameErr) setNameErr('');
              }}
              onKeyDown={(e) => {
                if (e.key !== 'Enter') return;
                e.preventDefault();
                if (!e.isComposing && !busy && name) void createTask();
              }}
            />
          </div>
          <button type="submit" class="btn tts-primary tts-create-btn" disabled={busy || !name} aria-busy={busy}>
            {busy ? '新建中…' : '新建任务'}
          </button>
          {nameErr && <p id="tts-task-name-error" class="field-err" role="alert">{nameErr}</p>}
        </form>
        {tasks.length === 0 ? (
          <div class="tts-empty">
            <strong>还没有语音任务</strong>
            <span>填写任务名，新建后就可以上传素材。</span>
          </div>
        ) : (
          <>
            <div class="tts-tools">
              <div class="tts-search">
                <input
                  class="tts-search-input"
                  type="search"
                  placeholder="输入任务名"
                  aria-label="搜索任务名"
                  value={query}
                  onInput={(e) => setQuery((e.target as HTMLInputElement).value)}
                />
                {needle && (
                  <span class="small muted nowrap">匹配 {shown.length} / {tasks.length} 个任务</span>
                )}
                {query && (
                  <button type="button" class="text-btn" onClick={() => setQuery('')}>清空搜索</button>
                )}
              </div>
              {tasks.length > 1 && (
                <button type="button" class="btn tts-secondary" disabled={!tasks.some((task) => openIds.has(task.id))}
                        onClick={() => setOpenIds(new Set())}>全部收起</button>
              )}
            </div>
            <ul class="tts-tasks">
              {tasks.map((t, index) => (
                <TaskCard
                  key={t.id}
                  index={index}
                  task={t}
                  caps={caps}
                  online={worker?.online ?? false}
                  open={openIds.has(t.id)}
                  hidden={!matches(t)}
                  onToggle={() => toggleTask(t.id)}
                  onChanged={() => load()}
                />
              ))}
            </ul>
            {shown.length === 0 && (
              <div class="tts-empty">
                <strong>没有匹配的任务</strong>
                <span>试试其他任务名，或清空搜索。</span>
              </div>
            )}
          </>
        )}
      </section>
    </div>
  );
}

type Tone = 'good' | 'active' | 'waiting' | 'danger' | 'neutral';

function stateTone(status: string): Tone {
  switch (status) {
    case 'ready': case 'done': case 'succeeded': return 'good';
    case 'preparing': case 'running': case 'uploading_result': return 'active';
    case 'queued': return 'waiting';
    case 'failed': case 'interrupted': return 'danger';
    default: return 'neutral';
  }
}

function Status({ tone, children }: { tone: Tone; children: string }) {
  return <span class={`tts-status tts-status-${tone}`}>{children}</span>;
}

function FileName({ name }: { name: string }) {
  const characters = Array.from(name);
  const tailLength = characters.length > 20 ? 12 : 0;
  const head = tailLength ? characters.slice(0, -tailLength).join('') : name;
  const tail = tailLength ? characters.slice(-tailLength).join('') : '';
  return <span class="tts-file-name" title={name}><span>{head}</span>{tail && <span>{tail}</span>}</span>;
}

function TaskCard({ index, task, caps, online, open, hidden, onToggle, onChanged }: {
  index: number;
  task: TtsTask;
  caps: TtsCapabilities;
  online: boolean;
  open: boolean;
  /** 搜索时只隐藏，不卸载：展开状态、未提交的表单和已取到的日志都留在原处。 */
  hidden: boolean;
  onToggle: () => void;
  onChanged: () => Promise<unknown>;
}) {
  const [busy, setBusy] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [err, setErr] = useState('');
  const [note, setNote] = useState('');
  const [job, setJob] = useState<JobDraft>(() => draftFor(caps));
  const [jobErr, setJobErr] = useState('');
  const [logId, setLogId] = useState<string | null>(null);
  const [logs, setLogs] = useState<Record<string, string>>({});
  const [registerFor, setRegisterFor] = useState<TtsJob | null>(null);
  const [registerName, setRegisterName] = useState('');
  const [confirmFile, setConfirmFile] = useState<TtsFile | null>(null);
  const [confirmTask, setConfirmTask] = useState(false);
  const [downloading, setDownloading] = useState<string | null>(null);
  const [pending, setPending] = useState<{ file: TtsFile; size: number; sha256: string; url: string } | null>(null);
  const fileRef = useRef<HTMLInputElement | null>(null);

  // 能力可能晚于页面到达：只填空值，不覆盖用户已经选好的项。
  useEffect(() => {
    setJob((d) => ({
      ...d,
      model: d.model || caps.separation[0]?.id || '',
      format: d.format || pickDefault(caps.formats, 'wav'),
      voice: d.voice || caps.voice[0]?.id || '',
      f0: d.f0 || pickDefault(caps.f0_methods, 'rmvpe'),
    }));
  }, [caps.separation[0]?.id, caps.formats[0], caps.voice[0]?.id, caps.f0_methods[0]]);

  const readyFiles = task.files.filter((f) => f.kind === 'input' && f.ready);
  const inputs = readyFiles.filter((f) =>
    /\.(wav|flac|mp3|m4a|ogg|aac|opus|aiff|wma)$/i.test(f.name)
    || (job.kind === 'train' ? /\.zip$/i : /\.mp4$/i).test(f.name)
  );
  const inputHint = job.kind === 'train' ? '请上传音频或 ZIP 数据集。' : '请上传音频或带音轨的 MP4。';
  const logView = useRef<HTMLPreElement | null>(null);
  const openJob = logId ? task.jobs.find((j) => j.id === logId) ?? null : null;
  const openSig = openJob
    ? `${openJob.id}:${openJob.status}:${openJob.progress ?? ''}:${openJob.ended_at ?? ''}`
    : '';

  // 日志正文只在单个 job 接口里；轮询 state 不会冲掉已经取到的日志。
  useEffect(() => {
    if (!logId) return;
    let alive = true;
    let busy = false;
    const readLog = async () => {
      if (busy) return;
      busy = true;
      try {
        const result = await ownerApi.ttsJob(logId);
        if (alive) setLogs((prev) => ({ ...prev, [logId]: result.log ?? prev[logId] ?? '' }));
      } catch {
        // 下一次轮询再试
      } finally {
        busy = false;
      }
    };
    void readLog();
    const timer = window.setInterval(() => void readLog(), 2500);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [logId, openSig]);
  useEffect(() => {
    if (logView.current) logView.current.scrollTop = logView.current.scrollHeight;
  }, [logId, logId ? logs[logId] : '']);

  useEffect(() => () => {
    if (pending?.url) URL.revokeObjectURL(pending.url);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pending?.url]);

  async function upload(files: FileList | null) {
    if (!files || files.length === 0) return;
    setUploading(true);
    setErr('');
    setNote('');
    try {
      for (const f of Array.from(files)) {
        const local = await sha256Hex(await f.arrayBuffer());
        const out = await ownerApi.ttsUploadFile(task.id, f);
        if (out.sha256 && out.sha256.toLowerCase() !== local.toLowerCase()) {
          throw new Error(
            `「${f.name}」上传后 sha256 不一致（本地 ${local.slice(0, 12)}… / 服务器 ${out.sha256.slice(0, 12)}…），请重新上传。`,
          );
        }
        setNote(`已上传「${f.name}」（${fmtBytes(out.size ?? f.size)}，sha256 已核对）。等 worker 处理完即可用于任务。`);
      }
      await onChanged();
    } catch (e) {
      setErr(showErr(e));
    } finally {
      setUploading(false);
      if (fileRef.current) fileRef.current.value = '';
    }
  }

  function validate(): string {
    if (job.inputIds.length === 0) return '先选择至少一个已就绪的素材文件。';
    if (job.inputIds.some((id) => !inputs.some((file) => file.id === id))) return '请重新选择可用的输入文件。';
    if (job.kind !== 'train' && job.inputIds.length !== 1) return '请只选择一个音频文件。';
    if (job.kind === 'separate') {
      if (!job.model) return '选择分离模型。';
      if (!job.format) return '选择输出格式。';
    }
    if (job.kind === 'convert') {
      if (!job.voice) return '选择音色模型。';
      if (!isInt(job.pitch, -24, 24)) return '音高要在 -24 到 24 之间。';
      if (!isNum(job.indexRate, 0, 1)) return 'index_rate 要在 0 到 1 之间。';
      if (!isNum(job.protect, 0, 0.5)) return '保护系数要在 0 到 0.5 之间。';
      if (!job.f0) return '选择 f0 提取方法。';
      if (!job.format) return '选择输出格式。';
    }
    if (job.kind === 'train') {
      if (!job.trainName.trim()) return '给要训练的模型起个名字。';
      if (!['32000', '40000', '48000'].includes(job.sampleRate)) return '请选择有效采样率。';
      if (!isInt(job.epochs, 1, 2000)) return '轮数要在 1–2000 之间。';
      if (!isInt(job.batchSize, 1, 16)) return '批大小要在 1–16 之间。';
      if (!isInt(job.saveEvery, 1, 100)) return '保存间隔要在 1–100 之间。';
      if (!job.pretrained) return '选择预训练模型。';
    }
    return '';
  }

  function paramsFor(): Record<string, unknown> {
    if (job.kind === 'separate') {
      return { model: job.model, stem: job.stem, format: job.format };
    }
    if (job.kind === 'convert') {
      return {
        model: job.voice,
        pitch: Number(job.pitch),
        index_rate: Number(job.indexRate),
        f0_method: job.f0,
        protect: Number(job.protect),
        format: job.format,
      };
    }
    return {
      name: job.trainName.trim(),
      sample_rate: Number(job.sampleRate),
      epochs: Number(job.epochs),
      batch_size: Number(job.batchSize),
      save_every: Number(job.saveEvery),
      pretrained: job.pretrained,
    };
  }

  async function submitJob() {
    const bad = validate();
    setJobErr(bad);
    if (bad) return;
    setSubmitting(true);
    setBusy(true);
    setErr('');
    setNote('');
    try {
      const body: TtsJobBody = { kind: job.kind, input_ids: job.inputIds, params: paramsFor() };
      await ownerApi.ttsCreateJob(task.id, body);
      setNote(`已把「${JOB_LABEL[job.kind]}」加入队列。`);
      setJob((d) => ({ ...d, inputIds: [] }));
      await onChanged();
    } catch (e) {
      setErr(showErr(e));
    } finally {
      setBusy(false);
      setSubmitting(false);
    }
  }

  async function cancelJob(j: TtsJob) {
    setBusy(true);
    setErr('');
    try {
      await ownerApi.ttsCancelJob(j.id);
      setNote('已请求取消；worker 会在安全点停下。');
      await onChanged();
    } catch (e) {
      setErr(showErr(e));
    } finally {
      setBusy(false);
    }
  }

  async function restore(f: TtsFile) {
    setBusy(true);
    setErr('');
    try {
      await ownerApi.ttsRestore(f.id);
      setNote(f.ready ? `已请求从 Windows 取回「${f.name}」。` : `已重新排队传输「${f.name}」。`);
      await onChanged();
    } catch (e) {
      setErr(showErr(e));
    } finally {
      setBusy(false);
    }
  }

  async function ack(f: TtsFile, size: number, sha256: string) {
    await ownerApi.ttsAck(f.id, size, sha256);
    await onChanged();
  }

  async function download(f: TtsFile) {
    if (downloading) return;
    setDownloading(f.id);
    setErr('');
    setNote('');
    let writable: WritableLike | undefined;
    try {
      const picker = (window as WindowWithPicker).showSaveFilePicker;
      const handle = typeof picker === 'function' ? await picker.call(window, { suggestedName: f.name }) : null;
      const response = await ownerApi.ttsDownload(f.id);
      const bytes = await response.arrayBuffer();
      const digest = await sha256Hex(bytes);
      if (bytes.byteLength !== f.size || digest.toLowerCase() !== f.sha256.toLowerCase()) {
        throw new Error('下载大小或 SHA-256 校验失败，服务器暂存已保留。');
      }
      if (handle) {
        writable = await handle.createWritable();
        await writable.write(bytes);
        await writable.close();
        writable = undefined;
        try {
          await ack(f, bytes.byteLength, digest);
          setNote(`已保存「${f.name}」并清理服务器暂存。`);
        } catch (e) {
          setErr(`文件已保存，清理服务器暂存失败：${showErr(e)}`);
        }
      } else {
        const url = URL.createObjectURL(new Blob([bytes], { type: 'application/octet-stream' }));
        const a = document.createElement('a');
        a.href = url;
        a.download = f.name;
        a.rel = 'noopener';
        a.hidden = true;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setPending({ file: f, size: bytes.byteLength, sha256: digest, url });
        setNote('下载内容已校验。浏览器保存成功后，可确认清理服务器暂存。');
      }
    } catch (e) {
      await writable?.abort().catch(() => undefined);
      if (!(e instanceof DOMException && e.name === 'AbortError')) setErr(showErr(e));
    } finally {
      setDownloading(null);
    }
  }

  async function confirmSaved() {
    if (!pending) return;
    setBusy(true);
    setErr('');
    try {
      await ack(pending.file, pending.size, pending.sha256);
      URL.revokeObjectURL(pending.url);
      setPending(null);
      setNote('已确认保存，服务器暂存已清理。');
    } catch (e) {
      setErr(`文件已保存，但通知服务器失败：${showErr(e)}`);
    } finally {
      setBusy(false);
    }
  }

  function dismissPending() {
    if (!pending) return;
    URL.revokeObjectURL(pending.url);
    setPending(null);
    setNote('未确认保存：服务器暂存保留，可以稍后重新下载。');
  }

  async function register() {
    if (!registerFor) return;
    const n = registerName.trim();
    if (!n) {
      setErr('注册模型需要一个名字。');
      return;
    }
    setBusy(true);
    setErr('');
    try {
      await ownerApi.ttsRegister(registerFor.id, n);
      setRegisterFor(null);
      setRegisterName('');
      setNote(`已排队注册模型「${n}」；元数据由 worker 补齐。`);
      await onChanged();
    } catch (e) {
      setErr(showErr(e));
    } finally {
      setBusy(false);
    }
  }

  async function deleteFile() {
    if (!confirmFile) return;
    setBusy(true);
    setErr('');
    try {
      await ownerApi.ttsDeleteFile(confirmFile.id);
      setNote(`已排队删除「${confirmFile.name}」；真正删除由 worker 执行。`);
      setConfirmFile(null);
      await onChanged();
    } catch (e) {
      setErr(showErr(e));
    } finally {
      setBusy(false);
    }
  }

  async function deleteTask() {
    setBusy(true);
    setErr('');
    try {
      await ownerApi.ttsDeleteTask(task.id);
      setConfirmTask(false);
      await onChanged();
    } catch (e) {
      setErr(showErr(e));
      setConfirmTask(false);
    } finally {
      setBusy(false);
    }
  }

  const sep = caps.separation.find((s) => s.id === job.model);
  const stemOptions = [
    { value: 'all', label: '全部分轨' },
    ...(sep?.stems ?? []).map((s) => ({ value: s, label: s })),
  ];
  const formatOptions = caps.formats.map((f) => ({ value: f, label: f }));
  const inputOptions = inputs.map((f) => ({ value: f.id, label: f.name, hint: fmtBytes(f.size) }));

  return (
    <li class={open ? 'job tts-task on' : 'job tts-task'} hidden={hidden}>
      <header class="tts-task-head">
        <span class="tts-task-no" aria-label={`第 ${index + 1} 个任务`}>{index + 1}</span>
        <div class="tts-task-title">
          <h3 id={`tts-title-${task.id}`} tabIndex={-1} title={task.name}>{task.name}</h3>
          <div class="tts-task-meta">
            {task.files.length} 个文件 · {task.jobs.length} 个作业
            {' · '}建于 {fmtTime(task.created_at)}
          </div>
        </div>
        <Status tone={stateTone(task.status)}>{TASK_STATE[task.status] ?? task.status}</Status>
        <button type="button" class={`btn tts-toggle ${open ? 'tts-toggle-open' : 'tts-secondary'}`}
                aria-expanded={open} aria-controls={open ? `tts-task-${task.id}` : undefined} onClick={onToggle}>
          {open ? '收起' : '展开'}<span class="tts-chevron" aria-hidden="true" />
        </button>
      </header>

      {open && (
        <div class="tts-task-body" id={`tts-task-${task.id}`}>
          {note && <div class="tts-feedback tts-feedback-ok" role="status">{note}</div>}
          {err && <div class="tts-feedback tts-feedback-bad" role="alert">{err}</div>}
          {pending && (
            <div class="alert info">
              <strong>已交给浏览器保存：{pending.file.name}（{fmtBytes(pending.size)}）</strong>
              <p class="small" style="margin:6px 0 0">
                sha256 已核对。请确认浏览器已经把文件保存到本机；只有你点「确认已保存」后，
                服务器才会删除这份暂存。确认前关闭页面不会丢文件。
              </p>
              <div class="row-actions">
                <button type="button" class="btn small" disabled={busy} onClick={() => void confirmSaved()}>
                  确认已保存，清理服务器暂存
                </button>
                <button type="button" class="btn btn-ghost small" disabled={busy} onClick={dismissPending}>
                  还没保存，先别删
                </button>
              </div>
            </div>
          )}

          <section class="tts-step">
            <div class="tts-step-head">
              <div><h4>素材与产物</h4><span>上传音频、MP4 或训练数据，处理完成后在这里取回产物。</span></div>
              <label class={`tts-upload btn tts-secondary tts-upload-accent${uploading || busy ? ' tts-upload-disabled' : ''}`}>
                <input ref={fileRef} type="file" multiple disabled={uploading || busy}
                       aria-label="上传素材" onChange={(e) => void upload((e.target as HTMLInputElement).files)} />
                <span aria-hidden="true">{uploading ? '上传并校验中…' : '＋ 上传素材'}</span>
              </label>
            </div>
            {uploading && <span class="tts-muted" role="status">正在上传并校验…</span>}
            {task.files.length === 0 ? (
              <button type="button" class="tts-empty tts-empty-upload" disabled={uploading || busy}
                      onClick={() => fileRef.current?.click()}>
                <strong>暂无文件</strong>
                <span>点击此处选择要上传的文件</span>
              </button>
            ) : (
              <ul class="tts-file-list">
                {task.files.map((f) => (
                  <li class="tts-file-row" key={f.id}>
                    <span class={`tts-file-kind tts-file-${f.kind}`}>{f.kind === 'output' ? '产物' : '素材'}</span>
                    <div class="tts-file-main">
                      <FileName name={f.name} />
                      <div class="tts-file-meta">
                        <span>{fmtBytes(f.size)}</span>
                        <Status tone={f.ready ? 'good' : 'waiting'}>{f.ready ? '就绪' : '处理中'}</Status>
                        {f.staged && <span>已暂存</span>}
                      </div>
                      {f.transfer_error && <p class="tts-feedback tts-feedback-bad tts-file-error">{f.transfer_error}</p>}
                    </div>
                    <div class="tts-file-actions">
                      {f.kind === 'output' && f.ready && f.staged && (
                        <button
                          type="button"
                          class="btn btn-ghost small"
                          disabled={busy || downloading !== null}
                          onClick={() => void download(f)}
                        >
                          {downloading === f.id ? '下载中…' : '下载'}
                        </button>
                      )}
                      {((f.kind === 'output' && f.ready && !f.staged)
                        || (f.kind === 'input' && !f.ready && f.staged && f.transfer_error)) && (
                        <button type="button" class="btn btn-ghost small" disabled={busy || !online}
                                onClick={() => void restore(f)}>
                          {f.ready ? '重新获取' : '重试'}
                        </button>
                      )}
                      <button type="button" class="btn tts-danger tts-file-delete" disabled={busy}
                              onClick={() => setConfirmFile(f)}>
                        删除
                      </button>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section class="tts-step">
            <div class="tts-step-head"><h4>新建处理任务</h4></div>
            <div class="tts-job-form">
              <div class="tts-fields tts-fields-main">
                <div class="field">
                  <span>类型</span>
                  <Select
                    ariaLabel="任务类型"
                    value={job.kind}
                    options={[
                      { value: 'separate', label: '分离音轨' },
                      { value: 'convert', label: '转换音色' },
                      { value: 'train', label: '训练模型' },
                    ]}
                    onChange={(v) => {
                      setJob((d) => ({ ...d, kind: v as TtsJobKind, inputIds: [] }));
                      setJobErr('');
                    }}
                  />
                </div>
                <div class="field">
                  <span>输入素材</span>
                  <MultiSelect
                    ariaLabel="输入素材"
                    values={job.inputIds}
                    options={inputOptions}
                    placeholder={inputs.length === 0
                        ? (readyFiles.length ? '没有适用于此类型的素材' : '还没有就绪的素材')
                        : (job.kind === 'train' ? '选择一个或多个' : '选择一个素材')}
                    disabled={inputs.length === 0}
                    onChange={(v) => setJob((d) => ({ ...d, inputIds: d.kind === 'train' ? v : v.slice(-1) }))}
                  />
                </div>
              </div>

              <div class="tts-parameters" key={job.kind}>
                {job.kind === 'separate' && (
                  <div class="tts-fields">
                    <div class="field">
                      <span>分离模型</span>
                      <Select
                        ariaLabel="分离模型"
                        value={job.model}
                        options={caps.separation.map((s) => ({ value: s.id, label: s.label }))}
                        placeholder="没有可用模型"
                        onChange={(v) => setJob((d) => ({ ...d, model: v, stem: 'all' }))}
                      />
                    </div>
                    <div class="field">
                      <span>分轨</span>
                      <Select
                        ariaLabel="分轨"
                        value={job.stem}
                        options={stemOptions}
                        onChange={(v) => setJob((d) => ({ ...d, stem: v }))}
                      />
                    </div>
                    <div class="field">
                      <span>输出格式</span>
                      <Select
                        ariaLabel="输出格式"
                        value={job.format}
                        options={formatOptions}
                        placeholder="没有可用格式"
                        onChange={(v) => setJob((d) => ({ ...d, format: v }))}
                      />
                    </div>
                  </div>
                )}

                {job.kind === 'convert' && (
                  <>
                    <div class="tts-fields">
                      <div class="field">
                        <span>音色模型</span>
                        <Select
                          ariaLabel="音色模型"
                          value={job.voice}
                          options={caps.voice.map((v) => ({
                            value: v.id,
                            label: v.label,
                            hint: v.index ? '支持 index' : undefined,
                          }))}
                          placeholder="没有可用模型"
                          onChange={(v) => setJob((d) => ({ ...d, voice: v }))}
                        />
                      </div>
                      <div class="field">
                        <span>f0 提取方法</span>
                        <Select
                          ariaLabel="f0 提取方法"
                          value={job.f0}
                          options={caps.f0_methods.map((m) => ({ value: m, label: m }))}
                          placeholder="没有可用方法"
                          onChange={(v) => setJob((d) => ({ ...d, f0: v }))}
                        />
                      </div>
                      <div class="field">
                        <span>输出格式</span>
                        <Select
                          ariaLabel="转换输出格式"
                          value={job.format}
                          options={formatOptions}
                          placeholder="没有可用格式"
                          onChange={(v) => setJob((d) => ({ ...d, format: v }))}
                        />
                      </div>
                    </div>
                    <div class="tts-fields">
                      <label class="field">
                        <span>音高（-24 – 24）</span>
                        <input type="number" min={-24} max={24} step={1} value={job.pitch}
                               onInput={(e) => setJob((d) => ({ ...d, pitch: (e.target as HTMLInputElement).value }))} />
                      </label>
                      <label class="field">
                        <span>index_rate（0 – 1）</span>
                        <input type="number" min={0} max={1} step={0.05} value={job.indexRate}
                               onInput={(e) => setJob((d) => ({ ...d, indexRate: (e.target as HTMLInputElement).value }))} />
                      </label>
                      <label class="field">
                        <span>保护系数（0–0.5）</span>
                        <input type="number" min={0} max={0.5} step={0.01} value={job.protect}
                               onInput={(e) => setJob((d) => ({ ...d, protect: (e.target as HTMLInputElement).value }))} />
                      </label>
                    </div>
                  </>
                )}

                {job.kind === 'train' && (
                  <>
                    <div class="tts-fields">
                      <label class="field">
                        <span>模型名</span>
                        <input type="text" maxLength={64} value={job.trainName}
                               placeholder="训练完成后的模型名"
                               onInput={(e) => setJob((d) => ({ ...d, trainName: (e.target as HTMLInputElement).value }))} />
                      </label>
                      <div class="field">
                        <span>预训练底模</span>
                        <Select
                          ariaLabel="预训练底模"
                          value={job.pretrained}
                          options={[
                            { value: 'default', label: '使用默认' },
                            { value: 'none', label: '不使用' },
                            ...caps.pretrained.map((p) => ({
                              value: p.id,
                              label: `${p.label}（${p.sample_rate} Hz）`,
                            })),
                          ]}
                          onChange={(v) => setJob((d) => ({ ...d, pretrained: v }))}
                        />
                      </div>
                    </div>
                    <div class="tts-fields">
                      <label class="field">
                        <span>采样率</span>
                        <Select ariaLabel="采样率" value={job.sampleRate}
                                options={['32000', '40000', '48000'].map((rate) => ({ value: rate, label: `${rate} Hz` }))}
                                onChange={(value) => setJob((d) => ({ ...d, sampleRate: value }))} />
                      </label>
                      <label class="field">
                        <span>轮数</span>
                        <input type="number" min={1} max={2000} step={1} value={job.epochs}
                               onInput={(e) => setJob((d) => ({ ...d, epochs: (e.target as HTMLInputElement).value }))} />
                      </label>
                      <label class="field">
                        <span>批大小</span>
                        <input type="number" min={1} max={16} step={1} value={job.batchSize}
                               onInput={(e) => setJob((d) => ({ ...d, batchSize: (e.target as HTMLInputElement).value }))} />
                      </label>
                      <label class="field">
                        <span>保存间隔</span>
                        <input type="number" min={1} max={100} step={1} value={job.saveEvery}
                               onInput={(e) => setJob((d) => ({ ...d, saveEvery: (e.target as HTMLInputElement).value }))} />
                      </label>
                    </div>
                    <p class="small muted">
                      可选多个音频文件或 ZIP 数据集。训练成功后可登记模型。
                    </p>
                  </>
                )}

              </div>
              {jobErr && <p class="tts-feedback tts-feedback-bad" role="alert">{jobErr}</p>}
              <div class="tts-submit">
                <span class="tts-muted" id={`tts-queue-hint-${task.id}`}>
                  {!online ? 'Worker 离线，暂时不能入队。' : inputs.length === 0 ? (readyFiles.length ? inputHint : '请先上传可用素材，并等待就绪。') : ''}
                </span>
                <button type="button" class="btn tts-primary" disabled={busy || !online || inputs.length === 0}
                        aria-busy={submitting} aria-describedby={`tts-queue-hint-${task.id}`} onClick={() => void submitJob()}>
                  {submitting ? '正在加入队列…' : '加入队列'}
                </button>
              </div>
            </div>
          </section>

          <section class="tts-step">
            <div class="tts-step-head"><h4>执行记录</h4></div>
            {task.jobs.length === 0 ? (
              <div class="tts-empty"><strong>暂无执行记录</strong><span>加入队列后，处理进度会显示在这里。</span></div>
            ) : (
              <ul class="tts-job-list">
                {task.jobs.map((j) => {
                  const phase = phaseText(j);
                  const active = j.status === 'queued' || j.status === 'preparing'
                    || j.status === 'running' || j.status === 'uploading_result';
                  return (
                    <li class="tts-job-row" key={j.id}>
                      <div class="tts-job-title">
                        <strong class="tts-job-kind">{JOB_LABEL[j.kind] ?? j.kind}</strong>
                        <Status tone={stateTone(j.status)}>{JOB_STATE[j.status] ?? j.status}</Status>
                      </div>
                      <div class="tts-job-meta">
                        {typeof j.progress === 'number' && <span>{Math.round(j.progress)}%</span>}
                        {phase && <span>{phase}</span>}
                        <span>{j.created_at ? fmtTime(j.created_at) : '—'}</span>
                        {j.cancel_requested && j.status !== 'cancelled' && <span>已请求取消</span>}
                        {j.kind === 'train' && j.status === 'succeeded' && j.registered_at && (
                          <Status tone="good">已登记</Status>
                        )}
                      </div>
                      <div class="tts-job-actions">
                        <button type="button" class="btn btn-ghost small"
                                aria-expanded={logId === j.id} onClick={() => setLogId(logId === j.id ? null : j.id)}>
                          {logId === j.id ? '收起日志' : '日志'}
                        </button>
                        {active && (
                          <button type="button" class="btn btn-ghost small" disabled={busy}
                                  onClick={() => void cancelJob(j)}>
                            取消
                          </button>
                        )}
                        {j.kind === 'train' && j.status === 'succeeded' && !j.registered_at && (
                          <button type="button" class="btn tts-primary" disabled={busy}
                                  onClick={() => {
                                    setRegisterFor(j);
                                    setRegisterName(String(j.params.name ?? ''));
                                  }}>
                            注册模型
                          </button>
                        )}
                      </div>
                      {j.error && <p class={`tts-feedback tts-job-error ${stateTone(j.status) === 'danger' ? 'tts-feedback-bad' : 'tts-feedback-notice'}`}>{j.error}</p>}
                      {logId === j.id && (
                        <pre ref={logView} class="pre tts-job-log" aria-label="任务日志" tabIndex={0}>
                          {logs[j.id] ?? '正在读取日志…'}
                        </pre>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
          </section>

          <footer class="tts-task-footer">
            <span class="tts-muted">有排队/执行中的任务时服务端会拒绝删除。</span>
            <button type="button" class="btn tts-danger" disabled={busy} onClick={() => setConfirmTask(true)}>删除任务</button>
          </footer>

          {registerFor && (
            <Modal title="注册训练模型" onClose={() => setRegisterFor(null)}>
              <p class="small muted">
                注册成功后，这个训练产物会出现在「音色模型」列表里；元数据由 worker 生成。
              </p>
              <label class="field">
                <span>模型名</span>
                <input type="text" maxLength={64} value={registerName}
                       onInput={(e) => setRegisterName((e.target as HTMLInputElement).value)} />
              </label>
              <div class="filter-row modal-actions">
                <button type="button" class="btn btn-ghost" disabled={busy} onClick={() => setRegisterFor(null)}>
                  取消
                </button>
                <button type="button" class="btn" disabled={busy || !registerName.trim()} onClick={() => void register()}>
                  注册
                </button>
              </div>
            </Modal>
          )}

          {confirmFile && (
            <ConfirmDialog
              title={`删除「${confirmFile.name}」？`}
              danger
              busy={busy}
              confirmText="排队删除"
              onConfirm={() => void deleteFile()}
              onCancel={() => setConfirmFile(null)}
            >
              <p>会删除服务器暂存与 Windows 上的这份文件；有排队/执行中的任务引用它时服务端会拒绝。</p>
              <p class="small muted">这一步不可撤销。</p>
            </ConfirmDialog>
          )}

          {confirmTask && (
            <ConfirmDialog
              title={`删除任务「${task.name}」？`}
              danger
              busy={busy}
              confirmText="排队删除"
              onConfirm={() => void deleteTask()}
              onCancel={() => setConfirmTask(false)}
            >
              <p>会排队删除整个任务目录（素材、日志、产物）。任务还在执行时服务端会拒绝。</p>
              <p class="small muted">本地已经下载的文件不受影响。</p>
            </ConfirmDialog>
          )}
        </div>
      )}
    </li>
  );
}
