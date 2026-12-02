/** 一个项目（TTS task）：素材与产物、新 Run、历史作业、归档与删除。
 *
 * 项目里同时存在两种「执行」：
 *  - Run：新目标流水线，由 `tts-run.tsx` 画步骤条与关卡；
 *  - 历史作业：旧的 separate / convert / train，保持原来的日志、取消、注册与下载/恢复，
 *    只换成只读的展示，不再提供旧的新建表单（本阶段只允许提交 cover 目标）。
 */
import { audioLabel, TtsAudio } from './tts-audio';
import { useEffect, useRef, useState } from 'preact/hooks';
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
import { ConfirmDialog, fmtBytes, fmtTime, Modal } from '../ui';
import { RunCard } from './tts-run';
import { TtsWizard, goalKinds, type WizardSubmit } from './tts-wizard';
import {
  FileName,
  GATE_STEP,
  GOAL_LABEL,
  goalOf,
  isActiveStatus,
  isAudio,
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
  TASK_STATE,
  toParamsPayload,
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
        <span>{job.created_at ? fmtTime(job.created_at) : '—'}</span>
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
      </div>
      {job.error && (
        <p class={`tts-feedback tts-job-error ${stateTone(job.status) === 'danger' ? 'tts-feedback-bad' : 'tts-feedback-notice'}`}>
          {job.error}
        </p>
      )}
      {open && (
        <pre ref={view} class="pre tts-job-log" aria-label="任务日志" tabIndex={0}>
          {log ?? '正在读取日志…'}
        </pre>
      )}
    </li>
  );
}

export function ProjectCard({ index, task, runs, archived, caps, schema, presets, online, open, hidden, onToggle, onChanged, onArchive }: {
  index: number;
  task: TtsTask;
  runs: TtsRun[];
  archived: boolean;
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
  const [note, setNote] = useState('');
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

  async function submitRun({ draft: d, inputIds }: WizardSubmit) {
    if (busy) return;
    setBusy(true);
    setErr('');
    setNote('');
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
      setNote(`已按「${d.gate ? '带试听关卡' : '无试听关卡'}」把「${GOAL_LABEL[d.goal]}」加入队列。`);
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
      setNote('已请求取消；worker 会在安全点停下。');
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
      setNote(file.ready ? `已请求从 Windows 取回「${file.name}」。` : `已重新排队传输「${file.name}」。`);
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
    setNote('');
    let writable: WritableLike | undefined;
    try {
      const picker = (window as WindowWithPicker).showSaveFilePicker;
      const handle = typeof picker === 'function' ? await picker.call(window, { suggestedName: file.name }) : null;
      const response = await ownerApi.ttsDownload(file.id);
      const bytes = await response.arrayBuffer();
      const digest = await sha256Hex(bytes);
      if (bytes.byteLength !== file.size || digest.toLowerCase() !== file.sha256.toLowerCase()) {
        throw new Error('下载大小或 SHA-256 校验失败，服务器暂存已保留。');
      }
      if (handle) {
        writable = await handle.createWritable();
        await writable.write(bytes);
        await writable.close();
        writable = undefined;
        try {
          await ack(file, bytes.byteLength, digest);
          setNote(`已保存「${file.name}」并清理服务器暂存。`);
        } catch (e) {
          setErr(`文件已保存，清理服务器暂存失败：${showErr(e)}`);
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

  async function toggleArchive() {
    setBusy(true);
    setErr('');
    try {
      await onArchive(task.id, !archived);
      setNote(archived ? '已取消归档。' : '已归档，默认列表里会收起。');
    } catch (e) {
      setErr(showErr(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <li class={open ? 'job tts-task on' : 'job tts-task'} hidden={hidden}>
      <header class="tts-task-head">
        <span class="tts-task-no" aria-label={`第 ${index + 1} 个项目`}>{index + 1}</span>
        <div class="tts-task-title">
          <h3 id={`tts-title-${task.id}`} tabIndex={-1} title={task.name}>{task.name}</h3>
          <div class="tts-task-meta">
            {task.files.length} 个文件 · {task.jobs.length} 个历史作业 · {runs.length} 次运行
            {' · '}建于 {fmtTime(task.created_at)}
          </div>
        </div>
        {archived && <span class="tts-archived">已归档</span>}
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
                服务器才会删除这份暂存。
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
              <div><h4>素材与产物</h4><span>上传音频、MP4 或训练数据；处理完成后在这里下载或恢复。</span></div>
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
                      <span title={f.name}><FileName name={audioLabel(f.name)} /></span>
                      <div class="tts-file-meta">
                        <span>{fmtBytes(f.size)}</span>
                        <Status tone={f.ready ? 'good' : 'waiting'}>{f.ready ? '就绪' : '处理中'}</Status>
                        {f.staged && <span>已暂存</span>}
                      </div>
                      {f.transfer_error && <p class="tts-feedback tts-feedback-bad tts-file-error">{f.transfer_error}</p>}
                    </div>
                    <div class="tts-file-actions">
                      {isAudio(f.name) && <TtsAudio file={f} online={online} onChanged={onChanged} />}
                      {f.kind === 'output' && f.ready && f.staged && (
                        <button type="button" class="btn btn-ghost small"
                                disabled={busy || downloading !== null}
                                onClick={() => void download(f)}>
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
            <div class="tts-step-head">
              <div>
                <h4>运行记录</h4>
                <span>
                  {activeRuns.length > 0
                    ? `${activeRuns.length} 次运行进行中`
                    : '流水线按步骤推进；等待确认的关卡会停在这里。'}
                </span>
              </div>
              <button type="button" class={wizardOpen ? 'btn tts-secondary on' : 'btn tts-secondary'}
                      aria-expanded={wizardOpen} disabled={busy}
                      onClick={() => setWizardOpen((v) => !v)}>
                {wizardOpen ? '收起向导' : '＋ 开始新目标'}
              </button>
            </div>

            {runs.length > 0 && (
              <div class="tts-run-list">
                {runs.map((run) => (
                  <RunCard key={run.id} run={run} files={task.files} caps={caps} schema={schema}
                           online={online} onChanged={onChanged} onNote={setNote}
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
                  if (removed) setNote('已重置原目标专用步骤。素材和共有步骤的参数已保留。');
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
              <div class="tts-empty">
                <strong>还没有运行记录</strong>
                <span>点「开始新目标」选一个目标；本阶段可用「用已有模型翻唱」。</span>
              </div>
            )}
          </section>

          <section class="tts-step">
            <div class="tts-step-head">
              <div><h4>历史作业</h4><span>旧版的分离、转换、训练作业；日志、取消与模型登记保持原样。</span></div>
              <span class="tts-count">{task.jobs.length} 条</span>
            </div>
            {task.jobs.length === 0 ? (
              <div class="tts-empty"><strong>暂无历史作业</strong><span>新目标会在「运行记录」里显示。</span></div>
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
          </section>

          <footer class="tts-task-footer">
            <span class="tts-muted">有排队/执行中的任务时服务端会拒绝删除。</span>
            <div class="tts-task-footer-actions">
              <button type="button" class="btn btn-ghost" disabled={busy} onClick={() => void toggleArchive()}>
                {archived ? '取消归档' : '归档项目'}
              </button>
              <button type="button" class="btn tts-danger" disabled={busy} onClick={() => setConfirmTask(true)}>
                删除项目
              </button>
            </div>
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
