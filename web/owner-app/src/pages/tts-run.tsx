/** 一个 Run：步骤条 + 实时日志 + 可试听产物 + 关卡三分支。
 *
 * Run 是流水线的一次执行，属于某个项目（task）。旧作业（jobs）仍由项目卡里的
 * 「历史作业」展示；这里只处理新契约里的 runs。
 *
 * 关卡（preview_clip）有三种走法，缺一不可：
 *   1. 继续转换——确认试听，沿用当前参数；
 *   2. 调整参数重试——为同一关卡发新 preview 作业，旧产物保留；
 *   3. 跳过试听——直接进入转换。
 * 因此这里不会在「试听成功」时自动 ack 或推进：必须等用户选一条。
 */
import { audioLabel, TtsAudio } from './tts-audio';
import { CheckpointReview, DatasetReview, TrainingResultsCard, type TrainingArtifact } from './tts-training';
import { useEffect, useRef, useState } from 'preact/hooks';
import { messageFor } from '@shared/errors';
import {
  ownerApi,
  type TtsCapabilities,
  type TtsControlBody,
  type TtsFile,
  type TtsJob,
  type TtsParamSchema,
  type TtsRun,
  type TtsRunStep,
  type TtsStepKind,
} from '../api';
import { fmtBytes, fmtTime } from '../ui';
import {
  decisionText,
  GATE_STEP,
  GOAL_LABEL,
  goalOf,
  isActiveStatus,
  isAudio,
  isRunActive,
  isWaitingStatus,
  JOB_LABEL,
  ParamsEditor,
  PRESET_LABEL,
  RUN_STATE,
  runProgress,
  Status,
  stateTone,
  STEP_LABEL,
  STEP_STATE,
  ALL_STEP_KINDS,
  toParamsPayload,
  defaultValues,
  ttsErrorText,
  type FlashTone,
  type Tone,
} from './tts-shared';

const LOG_POLL_MS = 2500;

function showErr(e: unknown): string {
  if (e instanceof Error && e.message) return e.message;
  return messageFor(e);
}

function stepTone(step: TtsRunStep): Tone {
  if (step.status === 'skipped') return 'neutral';
  if (isWaitingStatus(step.status)) return 'waiting';
  return stateTone(step.status);
}

function stepText(step: TtsRunStep): string {
  return STEP_STATE[step.status] ?? step.status;
}

function paramsLine(params: Record<string, unknown>): string {
  const parts = Object.entries(params)
    .filter(([, v]) => v !== null && v !== undefined && v !== '')
    .map(([k, v]) => `${k}=${typeof v === 'object' ? JSON.stringify(v) : String(v)}`);
  return parts.join(' · ');
}

function previewFiles(files: TtsFile[], step: TtsRunStep): TtsFile[] {
  return step.output_ids
    .map((id) => files.find((f) => f.id === id))
    .filter((f): f is TtsFile => Boolean(f));
}

export function RunCard({ run, files, caps, schema, online, onChanged, onNote, onReselect }: {
  run: TtsRun;
  files: TtsFile[];
  caps: TtsCapabilities;
  schema: TtsParamSchema;
  online: boolean;
  onChanged: () => Promise<unknown>;
  onNote: (text: string, tone?: FlashTone) => void;
  onReselect: () => void;
}) {
  const [open, setOpen] = useState(() => isRunActive(run));
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const [selectedStep, setSelectedStep] = useState<string | null>(null);
  const [logStep, setLogStep] = useState<string | null>(null);
  const [jobs, setJobs] = useState<Record<string, TtsJob>>({});
  const [logs, setLogs] = useState<Record<string, string>>({});
  const [excluded, setExcluded] = useState<string[]>([]);
  const [checkpoint, setCheckpoint] = useState<string | null>(null);
  const [cleanupOpen, setCleanupOpen] = useState(false);
  const [gateOpen, setGateOpen] = useState(false);
  const [gateValues, setGateValues] = useState<Record<string, Record<string, string>>>({});
  const logView = useRef<HTMLPreElement | null>(null);
  /** 用户自己点过日志后不再自动跟随活动步骤，免得刚打开旧日志就被抢走。 */
  const manualLog = useRef(false);

  const activeStep = run.steps.find((s) => isActiveStatus(s.status))
    ?? run.steps.find((s) => s.status === 'failed' || s.status === 'interrupted')
    ?? run.steps.find((s) => s.status === 'pending')
    ?? null;
  const displayedStep = run.steps.find((item) => item.id === selectedStep)?.id
    ?? activeStep?.id ?? run.steps[run.steps.length - 1]?.id;
  const gateStep = run.steps.find((s) => s.kind === GATE_STEP) ?? null;
  const gateWaiting = Boolean(gateStep) && (
    isWaitingStatus(gateStep?.status)
    // 兼容「步骤已完成、Run 停在 waiting 等确认」的后端写法。
    || (run.status === 'waiting' && gateStep?.status === 'succeeded' && !gateStep.decision)
  );
  const progress = runProgress(run);
  const compareStep = run.steps.find((step) => step.kind === 'checkpoint_compare');
  const reference = files.find((file) => file.id === compareStep?.input_ids[0]);

  function player(file: TtsFile | undefined) {
    return file ? <TtsAudio file={file} online={online} onChanged={onChanged} /> : null;
  }

  function describeArtifact(file: TtsFile): TrainingArtifact {
    const role = file.name.startsWith('G_') ? 'g' : file.name.startsWith('D_') ? 'd'
      : file.name.endsWith('.index') ? 'index' : file.name.endsWith('.pth') ? 'inference' : 'other';
    return { id: file.id, name: file.name, path: file.path, bytes: file.size, group: role, metadataOnly: file.windows_only };
  }

  const checkpoints = (run.checkpoints ?? []).map((item) => {
    const order = (compareStep?.input_ids.indexOf(item.id) ?? -1) - 1;
    const expected = `preview-${String(order).padStart(3, '0')}.wav`;
    const preview = files.find((file) =>
      compareStep?.output_ids.includes(file.id) && file.name === expected);
    return { id: item.id, label: `第 ${item.epoch} 轮`, epoch: item.epoch,
      player: player(preview), files: [item.inference, item.index, item.g, item.d].map(describeArtifact) };
  });

  // 活动步骤换了，日志灯跟着移过去；用户手动点过就不抢。
  useEffect(() => {
    if (!activeStep?.job_id || manualLog.current) return;
    setLogStep(activeStep.id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeStep?.id, activeStep?.job_id]);

  // 关卡一出现就准备好参数表，值优先用这一步已经生效的参数。
  useEffect(() => {
    if (!gateWaiting) return;
    const base = defaultValues({ [GATE_STEP]: schema[GATE_STEP] ?? [] }, [GATE_STEP]);
    const row = base[GATE_STEP] ?? {};
    for (const spec of schema[GATE_STEP] ?? []) {
      const v = gateStep?.params?.[spec.key];
      if (v !== undefined && v !== null) row[spec.key] = String(v);
    }
    base[GATE_STEP] = row;
    setGateValues(base);
    setGateOpen(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [gateWaiting, gateStep?.id, JSON.stringify(gateStep?.params ?? {})]);

  const step = logStep ? run.steps.find((s) => s.id === logStep) ?? null : null;
  const jobId = step?.job_id ?? null;

  useEffect(() => {
    if (!open || !jobId) return;
    let alive = true;
    let reading = false;
    const read = async () => {
      if (reading) return;
      reading = true;
      try {
        const job = await ownerApi.ttsJob(jobId);
        if (!alive) return;
        setJobs((prev) => ({ ...prev, [jobId]: job }));
        setLogs((prev) => ({ ...prev, [jobId]: job.log ?? prev[jobId] ?? '' }));
      } catch {
        // 轮询失败不打断页面，下一次再试。
      } finally {
        reading = false;
      }
    };
    void read();
    const timer = window.setInterval(() => void read(), LOG_POLL_MS);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, [open, jobId]);

  useEffect(() => {
    if (logView.current) logView.current.scrollTop = logView.current.scrollHeight;
  }, [jobId, jobId ? logs[jobId] : '']);

  async function control(action: TtsControlBody['action'], stepId?: string, params?: Record<string, unknown>, reselect = false) {
    setBusy(true);
    setErr('');
    try {
      await ownerApi.ttsControlRun(run.id, { action, step_id: stepId, params });
      onNote(`已提交「${action}」。`);
      await onChanged();
      if (reselect) onReselect();
    } catch (e) {
      setErr(showErr(e));
    } finally {
      setBusy(false);
    }
  }

  function retryGate() {
    const params = toParamsPayload({ [GATE_STEP]: schema[GATE_STEP] ?? [] }, gateValues, [GATE_STEP])[GATE_STEP];
    if (!gateStep) return;
    if (run.target === 'train_cover' && params) delete params.model;
    void control('preview', gateStep.id, params ?? {});
  }

  const target = goalOf(run.target);

  return (
    <article class={open ? 'tts-run on' : 'tts-run'}>
      <header class="tts-run-head">
        <div class="tts-run-title">
          <strong>{GOAL_LABEL[target]} · {PRESET_LABEL[run.preset as keyof typeof PRESET_LABEL] ?? run.preset}</strong>
          <span class="tts-run-meta">
            {progress.done}/{progress.total} 步 · 更新 {fmtTime(run.updated_at)} · 建于 {fmtTime(run.created_at)}
          </span>
        </div>
        <Status tone={stateTone(run.status)}>{RUN_STATE[run.status] ?? run.status}</Status>
        <button type="button" class={open ? 'btn tts-toggle tts-toggle-open' : 'btn tts-secondary'}
                aria-expanded={open} onClick={() => setOpen((v) => !v)}>
          {open ? '收起' : '展开'}<span class="tts-chevron" aria-hidden="true" />
        </button>
      </header>

      <ol class="tts-steps" aria-label="流水线步骤">
        {run.steps.map((s, i) => {
          const kind = (ALL_STEP_KINDS as string[]).includes(s.kind) ? s.kind as TtsStepKind : null;
          return (
            <li key={s.id} class={`tts-step-chip tts-step-${stepTone(s)}${s.id === activeStep?.id ? ' current' : ''}`}>
              <button type="button" aria-pressed={displayedStep === s.id} onClick={() => {
                setSelectedStep(s.id);
                setOpen(true);
              }}>
                <span class="tts-step-dot" aria-hidden="true" />
                <span class="tts-step-no">{i + 1}</span>
                <span class="tts-step-name">{kind ? STEP_LABEL[kind] : (JOB_LABEL[s.kind] ?? s.kind)}</span>
                <span class="tts-step-state">{stepText(s)}</span>
              </button>
            </li>
          );
        })}
      </ol>

      {open && (
        <div class="tts-run-body">
          {err && <div class="tts-feedback tts-feedback-bad" role="alert">{err}</div>}

          <div class="tts-run-actions">
            {isRunActive(run) && (
              <>
                {(run.status === 'running' || run.status === 'preparing' || run.status === 'queued') && (
                  <button type="button" class="btn btn-ghost small" disabled={busy || !online}
                          onClick={() => void control('pause')}>暂停</button>
                )}
                {run.status === 'paused' && (
                  <button type="button" class="btn btn-ghost small" disabled={busy || !online}
                          onClick={() => void control('resume')}>继续</button>
                )}
                <button type="button" class="btn tts-danger small" disabled={busy}
                        onClick={() => void control('cancel')}>取消运行</button>
                <button type="button" class="btn btn-ghost small" disabled={busy}
                        onClick={() => void control('cancel', undefined, undefined, true)}>取消并重选目标</button>
              </>
            )}
            {(run.status === 'failed' || run.status === 'interrupted') && (
              <button type="button" class="btn tts-secondary small" disabled={busy || !online}
                      onClick={() => void control('retry', activeStep?.id)}>重试失败步骤</button>
            )}
          </div>

          <div class="tts-run-columns">
          <ul class="tts-run-steps">
            {run.steps.map((s, i) => {
              if (displayedStep !== s.id) return null;
              const kind = (ALL_STEP_KINDS as string[]).includes(s.kind) ? s.kind as TtsStepKind : null;
              const out = previewFiles(files, s);
              const audio = out.filter((f) => isAudio(f.name));
              const job = s.job_id ? jobs[s.job_id] : undefined;
              const line = paramsLine(s.params);
              return (
                <li key={s.id} class={`tts-run-step tts-run-step-${stepTone(s)}`}>
                  <div class="tts-run-step-head">
                    <span class="tts-step-no">{i + 1}</span>
                    <strong>{kind ? STEP_LABEL[kind] : (JOB_LABEL[s.kind] ?? s.kind)}</strong>
                    <Status tone={stepTone(s)}>{stepText(s)}</Status>
                    {s.decision && <span class="tts-decision">{decisionText(s.decision)}</span>}
                    {typeof job?.progress === 'number' && (
                      <span class="tts-run-progress">{Math.round(job.progress)}%</span>
                    )}
                    <span class="tts-run-step-actions">
                      {s.job_id && (
                        <button type="button" class="text-btn"
                                aria-expanded={logStep === s.id}
                                onClick={() => {
                                  manualLog.current = true;
                                  setLogStep(logStep === s.id ? null : s.id);
                                }}>
                          {logStep === s.id ? '收起日志' : '日志'}
                        </button>
                      )}
                      {(s.status === 'failed' || s.status === 'interrupted') && (
                        <button type="button" class="text-btn" disabled={busy || !online}
                                onClick={() => void control('retry', s.id)}>重试</button>
                      )}
                    </span>
                  </div>
                  {line && <p class="tts-run-params" title={line}>{line}</p>}
                  {s.error && (
                    <>
                      <p class="tts-feedback tts-feedback-bad">{ttsErrorText(s.error)}</p>
                      <details class="tts-raw-error">
                        <summary>原始错误</summary>
                        <pre>{s.error}</pre>
                      </details>
                    </>
                  )}
                  {s.kind === 'dataset_review' && isWaitingStatus(s.status) && (
                    <div class="tts-gate">
                      <DatasetReview clips={audio.map((file) => ({
                        id: file.id, name: file.name, durationSeconds: file.duration_seconds ?? null,
                        sourceInputId: '', player: player(file),
                      }))} excludedIds={excluded} onChangeExcluded={setExcluded} disabled={busy} />
                      <div class="tts-gate-branches">
                        <button type="button" class="btn tts-primary" disabled={busy || excluded.length >= audio.length}
                          onClick={() => void control('continue', s.id, { excluded_ids: excluded })}>
                          确认并开始训练
                        </button>
                        <button type="button" class="btn btn-ghost" disabled={busy}
                          onClick={() => void control('skip', s.id)}>跳过并使用全部片段</button>
                      </div>
                    </div>
                  )}
                  {s.kind === 'checkpoint_compare' && isWaitingStatus(s.status) && !s.job_id && (
                    <div class="tts-gate">
                      <p>生成同一片段的检查点对比，或直接登记最后一个完整检查点。</p>
                      <button type="button" class="btn tts-primary" disabled={busy || !online}
                        onClick={() => void control('preview', s.id)}>生成检查点试听</button>
                      <button type="button" class="btn btn-ghost" disabled={busy}
                        onClick={() => void control('skip', s.id)}>跳过并保留全部检查点</button>
                    </div>
                  )}
                  {s.kind === 'checkpoint_compare' && ((isWaitingStatus(s.status) && s.job_id) || cleanupOpen) && (
                    <CheckpointReview
                      title={cleanupOpen ? '清理其他检查点' : '检查点对比'}
                      reference={{ name: reference?.name ?? '参考片段', player: player(reference) }}
                      checkpoints={checkpoints} selectedId={checkpoint} onSelect={setCheckpoint} busy={busy}
                      onConfirm={(decision) => {
                        void control(cleanupOpen ? 'cleanup' : 'continue', s.id, {
                          checkpoint_id: decision.checkpointId,
                          cleanup_ids: decision.remove.map((file) => file.id),
                        });
                        setCleanupOpen(false);
                      }}
                      onSkip={cleanupOpen ? undefined : () => void control('skip', s.id)}
                    />
                  )}
                  {s.kind === 'train' && out.length > 0 && (
                    <TrainingResultsCard artifacts={out.map(describeArtifact)}
                      diskFreeBytes={caps.disk_free_bytes} diskUsedBytes={run.training_disk_bytes} />
                  )}
                  {s.kind === 'register_checkpoint' && s.status === 'succeeded' && (
                    <div>
                      {checkpoints.length > 1 && (
                        <button type="button" class="btn btn-ghost small" disabled={busy}
                          onClick={() => {
                            const selected = compareStep?.params.checkpoint_id;
                            setCheckpoint(typeof selected === 'string' ? selected : null);
                            setCleanupOpen(true);
                            if (compareStep) setSelectedStep(compareStep.id);
                          }}>
                          {cleanupOpen ? '收起检查点清理' : '清理其他检查点'}
                        </button>
                      )}
                      {typeof s.params.cleanup_bytes === 'number' && (
                        <p class="small muted">已保留第 {String(s.params.kept_epoch)} 轮。
                          清理 {Array.isArray(s.params.cleanup_ids) ? s.params.cleanup_ids.length : 0} 个文件，
                          释放 {fmtBytes(s.params.cleanup_bytes)}（{s.params.cleanup_bytes} 字节）。
                          由 {String(s.params.confirmed_by)} 于 {fmtTime(Number(s.params.confirmed_at))} 确认。
                        </p>
                      )}
                    </div>
                  )}
                  {s.kind === GATE_STEP && gateWaiting && (
                    <div class="tts-gate">
                      <div class="tts-gate-head">
                        <Status tone="waiting">关卡等待确认</Status>
                        <span>试听不会消费暂存；确认后才继续转换整首。</span>
                      </div>
                      <div class="tts-gate-branches">
                        <button type="button" class="btn tts-primary" disabled={busy || !online}
                                onClick={() => void control('continue', s.id)}>
                          继续转换
                        </button>
                        <button type="button" class={gateOpen ? 'btn tts-secondary on' : 'btn tts-secondary'}
                                aria-expanded={gateOpen} disabled={busy}
                                onClick={() => setGateOpen((v) => !v)}>
                          调整参数重试
                        </button>
                        <button type="button" class="btn btn-ghost" disabled={busy || !online}
                                onClick={() => void control('skip', s.id)}>
                          跳过试听
                        </button>
                      </div>
                      {gateOpen && (
                        <div class="tts-gate-form">
                          <p class="small muted">
                            为同一关卡发一次新试听：旧产物保留，试听成功后会重新等待确认。
                          </p>
                          <ParamsEditor
                            schema={run.target === 'train_cover' ? {
                              [GATE_STEP]: (schema[GATE_STEP] ?? []).filter((spec) => spec.key !== 'model'),
                            } : schema}
                            kinds={[GATE_STEP]}
                            values={gateValues}
                            caps={caps}
                            onChange={(kind, key, value) => setGateValues((prev) => ({
                              ...prev,
                              [kind]: { ...(prev[kind] ?? {}), [key]: value },
                            }))}
                          />
                          <div class="tts-gate-submit">
                            <button type="button" class="btn tts-secondary" disabled={busy || !online}
                                    onClick={retryGate}>
                              重新试听
                            </button>
                          </div>
                        </div>
                      )}
                    </div>
                  )}

                  {logStep === s.id && (
                    <pre ref={logView} class="pre tts-job-log" aria-label="步骤日志" tabIndex={0}>
                      {jobId ? (logs[jobId] ?? '正在读取日志…') : '这个步骤还没有作业日志。'}
                    </pre>
                  )}
                </li>
              );
            })}
          </ul>
          <aside class="tts-run-files" aria-label="按步骤分组的文件">
            <h4>文件</h4>
            {run.steps.map((step) => {
              if (step.kind === 'dataset_review') return null;
              const out = previewFiles(files, step);
              if (!out.length) return null;
              return <details key={step.id} open={step.id === displayedStep || undefined}>
                <summary>{STEP_LABEL[step.kind as TtsStepKind] ?? step.kind} · {out.length}</summary>
                <ul>
                  {out.map((file) => {
                    const label = audioLabel(file.name);
                    const variants = out.filter((item) => item.name === file.name);
                    const suffix = variants.length > 1 ? ` · 版本 ${variants.indexOf(file) + 1}` : '';
                    return <li key={file.id}>
                      <div class="tts-file-caption">
                        <span title={file.name}>{label}{suffix}</span>
                        <span>{fmtBytes(file.size)}</span>
                      </div>
                      {isAudio(file.name) && player(file)}
                    </li>;
                  })}
                </ul>
              </details>;
            })}
            {!run.steps.some((step) => step.output_ids.length > 0) && <p class="small muted">暂无产物</p>}
          </aside>
          </div>
        </div>
      )}
    </article>
  );
}
