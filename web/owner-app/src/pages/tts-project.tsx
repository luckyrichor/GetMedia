/** 一个项目（TTS task）：素材与产物、新 Run、历史作业、归档与删除。
 *
 * 项目里同时存在两种「执行」：
 *  - Run：新目标流水线，由 `tts-run.tsx` 画步骤条与关卡；
 *  - 历史作业：旧的 separate / convert / train，保持原来的日志、取消、注册与下载/恢复，
 *    只换成只读的展示，不再提供旧的新建表单（本阶段只允许提交 cover 目标）。
 */
import { audioLabel, PreviewBody, PreviewButton, useFilePreview } from './tts-audio';
import { useEffect, useRef, useState } from 'preact/hooks';
import type { ComponentChildren } from 'preact';
import { messageFor } from '@shared/errors';
import {
  ownerApi,
  type TtsCapabilities,
  type TtsFile,
  type TtsJob,
  type TtsParamSchema,
  type TtsRun,
  type TtsRunBody,
  type TtsTask,
} from '../api';
import { ConfirmDialog, fmtBytes, fmtDateTime, Menu, Modal, relTime } from '../ui';
import { RunCard } from './tts-run';
import { TtsWizard, goalKinds, type WizardSubmit } from './tts-wizard';
import {
  FileName,
  FileTypeIcon,
  fileOrder,
  GATE_STEP,
  GOAL_LABEL,
  goalOf,
  isActiveStatus,
  isAudio,
  isRunActive,
  JOB_LABEL,
  JOB_STATE,
  newDraft,
  presetValues,
  sha256Hex,
  SKIPPABLE,
  Status,
  stateTone,
  ALL_STEP_KINDS,
  defaultValues,
  toParamsPayload,
  ttsErrorText,
  TtsFlash,
  useTtsFlash,
  type Tone,
  type TtsDraft,
} from './tts-shared';

const PROJECT_POLL_JOB_MS = 2500;

function showErr(e: unknown): string {
  if (e instanceof Error && e.message) return e.message;
  return messageFor(e);
}

function phaseText(job: TtsJob): string {
  const raw = (job.phase ?? '').trim();
  if (!raw) return '';
  const label = JOB_STATE[raw] ?? raw;
  const status = JOB_STATE[job.status] ?? job.status;
  return label === status ? '' : label;
}

interface WritableLike {
  write(data: BufferSource): Promise<void>;
  close(): Promise<void>;
  abort(): Promise<void>;
}
interface FileHandleLike { createWritable(): Promise<WritableLike> }
type SavePicker = (opts?: { suggestedName?: string }) => Promise<FileHandleLike>;
type WindowWithPicker = Window & { showSaveFilePicker?: SavePicker };

function IconAction({ label, disabled, onClick, children }: {
  label: string;
  disabled?: boolean;
  onClick: () => void;
  children: ComponentChildren;
}) {
  return (
    <span class="tts-tip">
      <button
        type="button"
        class="tts-icon-btn"
        aria-label={label}
        disabled={disabled}
        onClick={onClick}
      >
        {children}
        <span class="tts-sr-only">{label}</span>
      </button>
      <span class="tts-tip-bubble" role="tooltip">{label}</span>
    </span>
  );
}

function FileRow({ file, online, busy, downloading, onDownload, onRestore, onDelete, onChanged }: {
  file: TtsFile;
  online: boolean;
  busy: boolean;
  downloading: boolean;
  onDownload: (file: TtsFile) => void;
  onRestore: (file: TtsFile) => void;
  onDelete: (file: TtsFile) => void;
  onChanged: () => Promise<unknown>;
}) {
  const preview = useFilePreview(file, online, onChanged);
  const canPreview = isAudio(file.name) && file.ready;
  // 缓存在服务器上的任何就绪文件都能下载；产物和原始素材（MP4/WAV/ZIP）同一条路径。
  const canDownload = file.ready && file.staged && !file.windows_only;
  // 就绪但没缓存的可以请工作机重新回传；未就绪但已在服务器缓存的输入可以重试上传。
  // 超过单文件上限的只有工作机元数据，既不显示下载也不显示取回，避免伪造一个必然 413 的入口。
  const canRestore = !file.windows_only && (
    (file.ready && !file.staged)
    || (file.kind === 'input' && !file.ready && file.staged && Boolean(file.transfer_error))
  );
  const restoreLabel = file.ready ? '重新获取' : '重试';
  const displayName = audioLabel(file.name);

  return (
    <li class="tts-file-row">
      <FileTypeIcon name={file.name} />
      <div class="tts-file-main">
        <div class="tts-file-title">
          <strong title={file.name}>{displayName === file.name ? <FileName name={file.name} /> : displayName}</strong>
          <span class={`tts-file-kind tts-file-${file.kind}`}>{file.kind === 'output' ? '产物' : '素材'}</span>
        </div>
        <div class="tts-file-meta">
          <span title={`${fmtBytes(file.size)}（${file.size.toLocaleString()} 字节）`}>{fmtBytes(file.size)}</span>
          <Status tone={file.ready ? 'good' : 'waiting'}>{file.ready ? '就绪' : '处理中'}</Status>
          {file.staged && <span class="tts-tag">已缓存</span>}
          {file.windows_only && (
            <span class="tts-tag" title="文件超过服务器单文件缓存上限，只登记在工作机上，不能下载或取回">仅元数据</span>
          )}
        </div>
        {file.transfer_error && (
          <p class="tts-feedback tts-feedback-bad tts-file-error" title={file.transfer_error}>
            {ttsErrorText(file.transfer_error)}
          </p>
        )}
      </div>
      <div class="tts-file-actions">
        {canPreview && (
          <PreviewButton
            open={preview.open}
            preparing={preview.preparing}
            disabled={!preview.canPlay || busy}
            onToggle={preview.toggle}
          />
        )}
        {canDownload && (
          <IconAction label="下载" disabled={busy || downloading} onClick={() => onDownload(file)}>
            <svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor"
                 stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
              <path d="M12 4v11M7.5 10.5L12 15l4.5-4.5M5 19h14" />
            </svg>
          </IconAction>
        )}
        {canRestore && (
          <IconAction label={restoreLabel} disabled={busy || !online} onClick={() => onRestore(file)}>
            <svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor"
                 stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
              <path d="M20 11a8 8 0 1 0-2.3 6.3M20 5v6h-6" />
            </svg>
          </IconAction>
        )}
        <Menu
          ariaLabel="更多文件操作"
          variant="icon"
          align="right"
          disabled={busy}
          items={[{ text: '删除文件', danger: true, onClick: () => onDelete(file) }]}
        />
      </div>
      <PreviewBody file={file} open={preview.open} preparing={preview.preparing} error={preview.error} />
    </li>
  );
}

/** 历史作业行：日志按需轮询，正文不会被页面轮询冲掉。 */
function LegacyJobRow({ job, busy, online, onCancel, onRegister }: {
  job: TtsJob;
  busy: boolean;
  online: boolean;
  onCancel: (job: TtsJob) => void;
  onRegister: (job: TtsJob) => void;
}) {
  const [open, setOpen] = useState(false);
  const [log, setLog] = useState<string | null>(null);
  const view = useRef<HTMLPreElement | null>(null);
  const active = isActiveStatus(job.status);
  const phase = phaseText(job);
  const failed = job.status === 'failed' || job.status === 'interrupted';

  useEffect(() => {
    if (!open) return;
    let alive = true;
    let reading = false;
    const read = async () => {
      if (reading) return;
      reading = true;
      try {
        const result = await ownerApi.ttsJob(job.id);
        if (alive) setLog((prev) => result.log ?? prev ?? '');
      } catch {
        // 下一轮再试。
      } finally {
        reading = false;
      }
    };
    void read();
    const timer = window.setInterval(() => void read(), PROJECT_POLL_JOB_MS);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, [open, job.id, job.status]);

  useEffect(() => {
    if (view.current) view.current.scrollTop = view.current.scrollHeight;
  }, [log]);

  return (
    <li class="tts-job-row">
      <div class="tts-job-title">
        <strong class="tts-job-kind">{JOB_LABEL[job.kind] ?? job.kind}</strong>
        <Status tone={stateTone(job.status)}>{JOB_STATE[job.status] ?? job.status}</Status>
      </div>
      <div class="tts-job-meta">
        {typeof job.progress === 'number' && <span>{Math.round(job.progress)}%</span>}
        {phase && <span>{phase}</span>}
        <span title={fmtDateTime(job.created_at)}>{job.created_at ? relTime(job.created_at) : '—'}</span>
        {job.cancel_requested && job.status !== 'cancelled' && <span>已请求取消</span>}
        {job.kind === 'train' && job.status === 'succeeded' && job.registered_at && (
          <Status tone="good">已登记</Status>
        )}
      </div>
      <div class="tts-job-actions">
        <button type="button" class="btn btn-ghost small" aria-expanded={open}
                onClick={() => setOpen((v) => !v)}>
          {open ? '收起日志' : '日志'}
        </button>
        {active && (
          <button type="button" class="btn btn-ghost small" disabled={busy}
                  onClick={() => onCancel(job)}>取消</button>
        )}
        {job.kind === 'train' && job.status === 'succeeded' && !job.registered_at && (
          <button type="button" class="btn tts-primary" disabled={busy}
                  onClick={() => onRegister(job)}>注册模型</button>
        )}
        {failed && (
          // TODO: 服务端还没有历史作业的重试接口；接口补齐前只显示禁用占位，绝不伪造调用。
          <button
            type="button"
            class="btn btn-ghost small"
            disabled
            title="历史作业没有重试接口；请用「开始新目标」重新发起。接口补齐后会接到这里。"
          >
            重试
          </button>
        )}
      </div>
      {job.error && (
        <div class="tts-job-error-wrap">
          <p class={`tts-feedback tts-job-error ${stateTone(job.status) === 'danger' ? 'tts-feedback-bad' : 'tts-context'}`}>
            {ttsErrorText(job.error)}
          </p>
          <details class="tts-raw-error">
            <summary>原始错误</summary>
            <pre>{job.error}</pre>
          </details>
        </div>
      )}
      {open && (
        <pre ref={view} class="pre tts-job-log" aria-label="任务日志" tabIndex={0}>
          {log ?? '正在读取日志…'}
        </pre>
      )}
    </li>
  );
}

export function ProjectCard({ shortId, task, runs, archived, category, badge, caps, schema, presets, online, open, hidden, onToggle, onChanged, onArchive }: {
  shortId: string;
  task: TtsTask;
  runs: TtsRun[];
  archived: boolean;
  category: 'active' | 'failed' | 'done' | 'draft' | 'archived';
  badge: { text: string; tone: Tone };
  caps: TtsCapabilities;
  schema: TtsParamSchema;
  presets?: Record<string, unknown>;
  online: boolean;
  open: boolean;
  /** 搜索时只隐藏，不卸载：展开状态、未提交的表单与日志都留在原处。 */
  hidden: boolean;
  onToggle: () => void;
  onChanged: () => Promise<unknown>;
  onArchive: (taskId: string, archived: boolean) => Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [err, setErr] = useState('');
  const flash = useTtsFlash();
  const [wizardOpen, setWizardOpen] = useState(false);
  const [draft, setDraft] = useState<TtsDraft>(() => newDraft(schema));
  const [registerFor, setRegisterFor] = useState<TtsJob | null>(null);
  const [registerName, setRegisterName] = useState('');
  const [confirmFile, setConfirmFile] = useState<TtsFile | null>(null);
  const [confirmTask, setConfirmTask] = useState(false);
  const [downloading, setDownloading] = useState<string | null>(null);
  const [pending, setPending] = useState<{ file: TtsFile; size: number; sha256: string; url: string } | null>(null);
  const fileRef = useRef<HTMLInputElement | null>(null);
  const hydrated = useRef(false);

  // schema 晚于页面到达：第一次拿到非空 schema 时把默认值补进草稿，不覆盖用户已改的目标/素材。
  useEffect(() => {
    if (hydrated.current || Object.keys(schema).length === 0) return;
    hydrated.current = true;
    setDraft((d) => ({ ...d, values: presetValues(presets, d.preset, schema, ALL_STEP_KINDS) }));
  }, [schema, presets]);

  useEffect(() => () => {
    if (pending?.url) URL.revokeObjectURL(pending.url);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pending?.url]);

  const activeRuns = runs.filter((r) => r.status !== 'succeeded' && r.status !== 'failed'
    && r.status !== 'cancelled' && r.status !== 'interrupted');
  const activeNow = runs.some(isRunActive) || task.jobs.some((job) => isActiveStatus(job.status));
  const inputs = task.files.filter((file) => file.kind === 'input')
    .sort((a, b) => fileOrder(a.name) - fileOrder(b.name) || a.name.localeCompare(b.name));
  const outputs = task.files.filter((file) => file.kind === 'output')
    .sort((a, b) => fileOrder(a.name) - fileOrder(b.name) || a.name.localeCompare(b.name));
  const latestRun = [...runs].sort((a, b) => (b.updated_at || b.created_at) - (a.updated_at || a.created_at))[0];
  const latestJob = [...task.jobs].sort((a, b) => (b.ended_at || b.started_at || b.created_at)
    - (a.ended_at || a.started_at || a.created_at))[0];
  const latestAt = Math.max(latestRun?.updated_at || 0, latestJob?.ended_at || latestJob?.started_at || latestJob?.created_at || 0);
  const latestText = latestRun && (latestRun.updated_at || latestRun.created_at) >= (latestJob?.ended_at || latestJob?.started_at || latestJob?.created_at || 0)
    ? `最近运行：${JOB_STATE[latestRun.status] ?? latestRun.status}`
    : latestJob
      ? `最近作业：${JOB_STATE[latestJob.status] ?? latestJob.status}`
      : '暂无运行';

  async function upload(files: FileList | null) {
    if (!files || files.length === 0) return;
    setUploading(true);
    setErr('');
    flash.dismiss();
    try {
      for (const f of Array.from(files)) {
        const local = await sha256Hex(await f.arrayBuffer());
        const out = await ownerApi.ttsUploadFile(task.id, f);
        if (out.sha256 && out.sha256.toLowerCase() !== local.toLowerCase()) {
          throw new Error(
            `「${f.name}」上传后 sha256 不一致（本地 ${local.slice(0, 12)}… / 服务器 ${out.sha256.slice(0, 12)}…），请重新上传。`,
          );
        }
        flash.show(`已上传「${f.name}」（${fmtBytes(out.size ?? f.size)}，sha256 已核对）。等工作机处理完即可用于任务。`);
      }
      await onChanged();
    } catch (e) {
      setErr(showErr(e));
    } finally {
      setUploading(false);
      if (fileRef.current) fileRef.current.value = '';
    }
  }

  async function submitRun({ draft: d, inputIds }: WizardSubmit) {
    if (busy) return;
    setBusy(true);
    setErr('');
    flash.dismiss();
    try {
      const body: TtsRunBody = {
        target: d.goal,
        preset: d.preset,
        input_ids: inputIds,
        skip_steps: d.skipSteps.filter((k) => SKIPPABLE.has(k as typeof GATE_STEP)),
        gate_enabled: d.gate,
        ...(d.goal === 'vocals' || d.goal === 'custom' ? { steps: d.chosenSteps } : {}),
        ...(d.goal === 'train' || d.goal === 'train_cover' ? { gates: d.trainingGates } : {}),
        ...(d.goal === 'train_cover' && d.coverInputId ? { cover_input_id: d.coverInputId } : {}),
        params: toParamsPayload(schema, d.goal === 'train_cover' ? {
          ...d.values, convert: { ...d.values.convert, model: '' }, preview_clip: { ...d.values.preview_clip, model: '' },
        } : d.values, goalKinds(d.goal)),
      };
      await ownerApi.ttsCreateRun(task.id, body);
      setWizardOpen(false);
      setDraft(newDraft(schema));
      flash.show(`已按「${d.gate ? '带试听关卡' : '无试听关卡'}」把「${GOAL_LABEL[d.goal]}」加入队列。`);
      await onChanged();
    } catch (e) {
      setErr(showErr(e));
    } finally {
      setBusy(false);
    }
  }

  async function cancelJob(job: TtsJob) {
    setBusy(true);
    setErr('');
    try {
      await ownerApi.ttsCancelJob(job.id);
      flash.show('已请求取消；工作机会在安全点停下。');
      await onChanged();
    } catch (e) {
      setErr(showErr(e));
    } finally {
      setBusy(false);
    }
  }

  async function restore(file: TtsFile) {
    setBusy(true);
    setErr('');
    try {
      await ownerApi.ttsRestore(file.id);
      flash.show(file.ready
        ? `已请求取回「${file.name}」。`
        : `已重新请求传送「${file.name}」。`);
      await onChanged();
    } catch (e) {
      setErr(showErr(e));
    } finally {
      setBusy(false);
    }
  }

  async function ack(file: TtsFile, size: number, sha256: string) {
    await ownerApi.ttsAck(file.id, size, sha256);
    await onChanged();
  }

  async function download(file: TtsFile) {
    if (downloading) return;
    setDownloading(file.id);
    setErr('');
    flash.dismiss();
    let writable: WritableLike | undefined;
    try {
      const picker = (window as WindowWithPicker).showSaveFilePicker;
      const handle = typeof picker === 'function' ? await picker.call(window, { suggestedName: file.name }) : null;
      const response = await ownerApi.ttsDownload(file.id);
      const bytes = await response.arrayBuffer();
      const digest = await sha256Hex(bytes);
      if (bytes.byteLength !== file.size || digest.toLowerCase() !== file.sha256.toLowerCase()) {
        throw new Error('下载大小或 SHA-256 校验失败，服务器缓存已保留。');
      }
      if (handle) {
        writable = await handle.createWritable();
        await writable.write(bytes);
        await writable.close();
        writable = undefined;
        try {
          await ack(file, bytes.byteLength, digest);
          flash.show(`已保存「${file.name}」并清理服务器缓存。`);
        } catch (e) {
          setErr(`文件已保存，清理服务器缓存失败：${showErr(e)}`);
        }
      } else {
        const url = URL.createObjectURL(new Blob([bytes], { type: 'application/octet-stream' }));
        const a = document.createElement('a');
        a.href = url;
        a.download = file.name;
        a.rel = 'noopener';
        a.hidden = true;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setPending({ file, size: bytes.byteLength, sha256: digest, url });
        flash.show('下载内容已校验。浏览器保存成功后，可确认清理服务器缓存。', 'warn');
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
      flash.show('已确认保存，服务器缓存已清理。');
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
    flash.show('未确认保存：服务器缓存保留，可以稍后重新下载。', 'warn');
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
      flash.show(`已排队注册模型「${n}」；元数据由工作机补齐。`);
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
      flash.show(`已排队删除「${confirmFile.name}」；真正删除由工作机执行。`);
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

  async function toggleArchive() {
    setBusy(true);
    setErr('');
    try {
      await onArchive(task.id, !archived);
      flash.show(archived ? '已取消归档。' : '已归档，可在「已归档」筛选中查看。');
    } catch (e) {
      setErr(showErr(e));
    } finally {
      setBusy(false);
    }
  }

  function fileGroup(title: string, files: TtsFile[], empty: string) {
    return (
      <section class="tts-file-group">
        <div class="tts-file-group-head">
          <h5>{title}</h5>
          <span>{files.length} 个</span>
        </div>
        {files.length === 0 ? (
          <p class="tts-empty-line">{empty}</p>
        ) : (
          <ul class="tts-file-list">
            {files.map((file) => (
              <FileRow
                key={file.id}
                file={file}
                online={online}
                busy={busy}
                downloading={downloading === file.id}
                onDownload={(item) => void download(item)}
                onRestore={(item) => void restore(item)}
                onDelete={setConfirmFile}
                onChanged={onChanged}
              />
            ))}
          </ul>
        )}
      </section>
    );
  }

  return (
    <li class={`job tts-task tts-task-cat-${category}${open ? ' on' : ''}`} hidden={hidden}>
      <header class="tts-task-head">
        <div class="tts-task-title">
          <h3 id={`tts-title-${task.id}`} tabIndex={-1} title={task.name}>{task.name}</h3>
          <div class="tts-task-meta">
            <code class="tts-short-id" title={`项目 ID：${task.id}`}>#{shortId}</code>
            <span>{inputs.length} 个素材</span>
            <span>{latestText}</span>
            <span title={fmtDateTime(latestAt || task.created_at)}>{relTime(latestAt || task.created_at)}</span>
          </div>
        </div>
        <Status tone={badge.tone}>{badge.text}</Status>
        <button type="button" class={`btn tts-toggle ${open ? 'tts-toggle-open' : 'tts-secondary'}`}
                aria-expanded={open} aria-controls={open ? `tts-task-${task.id}` : undefined} onClick={onToggle}>
          {open ? '收起' : '展开'}<span class="tts-chevron" aria-hidden="true" />
        </button>
      </header>

      {open && (
        <div class="tts-task-body" id={`tts-task-${task.id}`}>
          {flash.flash && <TtsFlash flash={flash.flash} onClose={flash.dismiss} />}
          {err && <div class="tts-feedback tts-feedback-bad" role="alert">{err}</div>}
          {pending && (
            <div class="alert info">
              <strong>已交给浏览器保存：{pending.file.name}（{fmtBytes(pending.size)}）</strong>
              <p class="small" style="margin:6px 0 0">
                sha256 已核对。请确认浏览器已经把文件保存到本机；只有你点「确认已保存」后，
                服务器才会删除这份缓存。
              </p>
              <div class="row-actions">
                <button type="button" class="btn small" disabled={busy} onClick={() => void confirmSaved()}>
                  确认已保存，清理服务器缓存
                </button>
                <button type="button" class="btn btn-ghost small" disabled={busy} onClick={dismissPending}>
                  还没保存，先别删
                </button>
              </div>
            </div>
          )}

          <section class="tts-step">
            <div class="tts-step-head">
              <div><h4>素材与产物</h4><span>上传音频、MP4 或训练数据；处理完成后在这里试着听、下载或恢复。</span></div>
              <label class={`tts-upload btn tts-secondary tts-upload-accent${uploading || busy ? ' tts-upload-disabled' : ''}`}>
                <input ref={fileRef} type="file" multiple disabled={uploading || busy}
                       aria-label="上传素材" onChange={(e) => void upload((e.target as HTMLInputElement).files)} />
                <span aria-hidden="true">{uploading ? '上传并校验中…' : '＋ 上传素材'}</span>
              </label>
            </div>
            {uploading && <span class="tts-muted" role="status">正在上传并校验…</span>}
            {fileGroup('原始素材', inputs, '还没有原始素材，点「上传素材」添加。')}
            {fileGroup('产物', outputs, '还没有产物，运行完成后会出现在这里。')}
          </section>

          <section class="tts-step">
            <div class="tts-step-head">
              <div>
                <h4>运行记录</h4>
                <span>
                  {activeRuns.length > 0
                    ? `${activeRuns.length} 次运行进行中`
                    : '流水线按步骤推进；等待确认的关卡会停在这里。'}
                </span>
              </div>
              <button type="button" class={wizardOpen ? 'btn tts-secondary on' : 'btn tts-primary'}
                      aria-expanded={wizardOpen} disabled={busy}
                      onClick={() => setWizardOpen((v) => !v)}>
                {wizardOpen ? '收起向导' : '开始新目标'}
              </button>
            </div>

            {runs.length > 0 && (
              <div class="tts-run-list">
                {runs.map((run) => (
                  <RunCard key={run.id} run={run} files={task.files} caps={caps} schema={schema}
                           online={online} onChanged={onChanged} onNote={(text, tone) => flash.show(text, tone)}
                           onReselect={() => {
                             const fresh = newDraft(schema, goalOf(run.target));
                             setDraft({ ...fresh, selectedIds: run.input_ids, coverInputId: run.cover_input_id ?? null });
                             setWizardOpen(true);
                           }} />
                ))}
              </div>
            )}

            {wizardOpen && (
              <TtsWizard
                mode="project"
                draft={draft}
                available={task.files.filter((file) => file.ready)}
                caps={caps}
                schema={schema}
                presets={presets}
                online={online}
                busy={busy}
                err=""
                onChange={(patch) => setDraft((current) => {
                  if (!patch.goal || patch.goal === current.goal) return { ...current, ...patch };
                  const kinds = goalKinds(patch.goal);
                  const original = new Set(goalKinds(current.goal));
                  const values = defaultValues(schema, kinds);
                  for (const kind of kinds) {
                    if (original.has(kind) && current.values[kind]) values[kind] = current.values[kind];
                  }
                  const removed = [...original].some((kind) => !kinds.includes(kind));
                  if (removed) flash.show('已重置原目标专用步骤。素材和共有步骤的参数已保留。', 'warn');
                  return { ...current, ...patch, values,
                    coverInputId: patch.goal === 'train_cover' ? current.coverInputId : null,
                    chosenSteps: current.chosenSteps.filter((kind) => kinds.includes(kind)),
                  };
                })}
                onSubmit={(payload) => void submitRun(payload)}
                onCancel={() => setWizardOpen(false)}
              />
            )}

            {runs.length === 0 && !wizardOpen && (
              <p class="tts-empty-line">还没有运行记录。点「开始新目标」选一个目标；本阶段可用「用已有模型翻唱」。</p>
            )}
          </section>

          <details class="tts-step tts-history-block">
            <summary>
              <span class="tts-subhead-title">历史作业</span>
              <span class="tts-count">{task.jobs.length} 条</span>
              <span class="tts-history-hint">旧版分离、转换、训练；展开后仍可看日志、取消与登记模型。</span>
            </summary>
            {task.jobs.length === 0 ? (
              <p class="tts-empty-line">暂无历史作业；新目标会在「运行记录」里显示。</p>
            ) : (
              <ul class="tts-job-list">
                {task.jobs.map((job) => (
                  <LegacyJobRow key={job.id} job={job} busy={busy} online={online}
                                onCancel={(j) => void cancelJob(j)}
                                onRegister={(j) => {
                                  setRegisterFor(j);
                                  setRegisterName(String(j.params.name ?? ''));
                                }} />
                ))}
              </ul>
            )}
          </details>

          <footer class="tts-task-footer">
            <span class="tts-muted">
              {activeNow ? '项目还在排队或执行中，删除已禁用；请先取消或等它结束。' : '归档只改变筛选归类，不会删除文件。'}
            </span>
            <div class="tts-task-footer-actions">
              <button type="button" class="btn btn-ghost" disabled={busy} onClick={() => void toggleArchive()}>
                {archived ? '取消归档' : '归档项目'}
              </button>
              <button
                type="button"
                class="btn tts-danger"
                disabled={busy || activeNow}
                title={activeNow ? '项目还有排队或执行中的任务；完成或取消后才能删除。' : '删除整个项目'}
                onClick={() => setConfirmTask(true)}
              >
                删除项目
              </button>
            </div>
          </footer>

          {registerFor && (
            <Modal title="注册训练模型" onClose={() => setRegisterFor(null)}>
              <p class="small muted">
                注册成功后，这个训练产物会出现在「音色模型」列表里；元数据由工作机生成。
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
              <p>会删除服务器缓存与工作机上的这份文件；有排队/执行中的任务引用它时服务端会拒绝。</p>
              <p class="small muted">这一步不可撤销。</p>
            </ConfirmDialog>
          )}

          {confirmTask && (
            <ConfirmDialog
              title={`删除项目「${task.name}」？`}
              danger
              busy={busy}
              confirmText="排队删除"
              onConfirm={() => void deleteTask()}
              onCancel={() => setConfirmTask(false)}
            >
              <p>会排队删除整个项目目录（素材、日志、产物）。项目还在执行时服务端会拒绝。</p>
              <p class="small muted">本地已经下载的文件不受影响。</p>
            </ConfirmDialog>
          )}
        </div>
      )}
    </li>
  );
}
