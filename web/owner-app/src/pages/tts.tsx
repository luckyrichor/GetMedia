/** 语音合成（Windows TTS worker）+ 目标流水线。
 *
 * 页面分三层：
 *  1. 细状态栏：Worker、当前作业、队列、暂存、流水线、模型能力；
 *  2. 新项目草稿：只有真的选了素材并提交时才创建 task，名字写一半不会在服务器留下东西；
 *  3. 项目列表：每个项目里区分「运行记录（Run）」与「历史作业」，旧作业继续能看日志、
 *     取消、注册模型，文件继续能下载/恢复。
 *
 * 本阶段只有「用已有模型翻唱」能提交；其余四个入口可以进向导、切回 cover、保留草稿与设定。
 * 轮询 `/state` 与 `/pipeline` 只刷新任务/运行本身；已取到的日志留在内存里，不会被刷新清空。
 */
import { useEffect, useRef, useState } from 'preact/hooks';
import { isApiError, messageFor } from '@shared/errors';
import { taskNameProblem } from '@shared/validate';
import {
  ownerApi,
  type TtsCapabilities,
  type TtsGoal,
  type TtsParamSchema,
  type TtsPipeline,
  type TtsRun,
  type TtsRunBody,
  type TtsState,
  type TtsTask,
} from '../api';
import { ErrorBox, fmtBytes, Loading, PageHead, Segmented } from '../ui';
import { ProjectCard } from './tts-project';
import { TtsModelPanel } from './tts-models';
import { TtsWizard, goalKinds } from './tts-wizard';
import {
  GATE_STEP,
  GOAL_LABEL,
  goalOf,
  GOAL_ORDER,
  isActiveStatus,
  isRunActive,
  isWaitingStatus,
  JOB_STATE,
  JOB_LABEL,
  newDraft,
  RUN_STATE,
  sha256Hex,
  SKIPPABLE,
  Status,
  TASK_STATE,
  toParamsPayload,
  uploadKey,
  defaultValues,
  type TtsDraft,
  type TtsDraftUpload,
} from './tts-shared';

const PAGE_POLL_MS = 3000;
const EMPTY_PIPELINE: TtsPipeline = { runs: [], archived: [], schema: {}, presets: {} };

const EMPTY_CAPS: TtsCapabilities = {
  separation: [], voice: [], pretrained: [], f0_methods: [], formats: [],
};

function showErr(e: unknown): string {
  if (e instanceof Error && e.message) return e.message;
  return messageFor(e);
}

type ProjectCategory = 'active' | 'failed' | 'done' | 'draft' | 'archived';
type ProjectFilter = 'all' | ProjectCategory;

function runListOf(pipeline: TtsPipeline | null, taskId: string): TtsRun[] {
  return (pipeline?.runs ?? []).filter((r) => r.task_id === taskId);
}

function projectBusy(task: TtsTask, runs: TtsRun[]): boolean {
  return runs.some(isRunActive) || task.jobs.some((j) => isActiveStatus(j.status));
}

/** 最近一次 Run / 历史作业的「完成态」，用于折叠态结果与互斥分类。 */
function latestActivity(task: TtsTask, runs: TtsRun[]): { at: number; status: string; kind: 'run' | 'job' } | null {
  let best: { at: number; status: string; kind: 'run' | 'job' } | null = null;
  for (const run of runs) {
    const at = run.updated_at || run.created_at;
    if (!best || at > best.at) best = { at, status: run.status, kind: 'run' };
  }
  for (const job of task.jobs) {
    const at = job.ended_at || job.started_at || job.created_at;
    if (!best || at > best.at) best = { at, status: job.status, kind: 'job' };
  }
  return best;
}

/** 全部 / 进行中 / 已完成 / 失败 / 草稿 / 已归档：每个项目只落一格，分项合计等于全部。
 *  已取消是「未完成」的一种，归入失败组，但徽标仍显示「已取消」，不混成没有执行记录的草稿。 */
function projectCategory(task: TtsTask, runs: TtsRun[], archived: boolean): ProjectCategory {
  if (archived) return 'archived';
  if (projectBusy(task, runs) || isActiveStatus(task.status)) return 'active';
  const latest = latestActivity(task, runs);
  if (latest) {
    if (latest.status === 'failed' || latest.status === 'interrupted' || latest.status === 'cancelled') return 'failed';
    if (latest.status === 'succeeded' || latest.status === 'done') return 'done';
  }
  if (task.status === 'failed' || task.status === 'interrupted' || task.status === 'cancelled') return 'failed';
  if (task.status === 'succeeded' || task.status === 'done') return 'done';
  return 'draft';
}

function activeDetail(task: TtsTask, runs: TtsRun[]): string {
  const run = runs.find(isRunActive);
  if (run && isWaitingStatus(run.status)) return '等待确认';
  if (run) return RUN_STATE[run.status] ?? run.status;
  const job = task.jobs.find((item) => isActiveStatus(item.status));
  if (!job) return TASK_STATE[task.status] ?? task.status;
  if (isWaitingStatus(job.status)) return '等待确认';
  return JOB_STATE[job.status] ?? job.status;
}

function projectBadge(task: TtsTask, runs: TtsRun[], category: ProjectCategory): { text: string; tone: 'good' | 'active' | 'waiting' | 'danger' | 'neutral' } {
  if (category === 'archived') return { text: '已归档', tone: 'neutral' };
  if (category === 'active') {
    const text = activeDetail(task, runs);
    return { text, tone: text === '等待确认' ? 'waiting' : text === '排队中' ? 'waiting' : 'active' };
  }
  if (category === 'failed') {
    // 以最近一次结果为准：后面的成功不该被更早的失败盖住，取消也保留自己的文案。
    const latest = latestActivity(task, runs);
    const latestStatus = latest?.status ?? task.status;
    if (latestStatus === 'cancelled') return { text: '已取消', tone: 'neutral' };
    if (latestStatus === 'interrupted') return { text: '已中断', tone: 'danger' };
    return { text: '失败', tone: 'danger' };
  }
  if (category === 'done') return { text: '已完成', tone: 'good' };
  return { text: '草稿', tone: 'neutral' };
}

/** 短 ID：同名同分钟的项目靠它区分；至少 6 位，冲突时自动加长。 */
function shortIds(tasks: TtsTask[]): Map<string, string> {
  const out = new Map<string, string>();
  for (const task of tasks) {
    for (let n = 6; n <= Math.min(12, task.id.length); n++) {
      const prefix = task.id.slice(0, n);
      if (tasks.filter((other) => other.id.slice(0, n) === prefix).length === 1) {
        out.set(task.id, prefix);
        break;
      }
    }
    if (!out.has(task.id)) out.set(task.id, task.id.slice(0, 8));
  }
  return out;
}

export function TtsPage() {
  const [phase, setPhase] = useState<'loading' | 'ok' | 'off' | 'error'>('loading');
  const [state, setState] = useState<TtsState | null>(null);
  const [pipeline, setPipeline] = useState<TtsPipeline | null>(null);
  const [pipeWarn, setPipeWarn] = useState('');
  const [err, setErr] = useState('');
  const [note, setNote] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [openIds, setOpenIds] = useState<Set<string>>(new Set());
  const [query, setQuery] = useState('');
  const [filter, setFilter] = useState<ProjectFilter>('all');
  const [targetFilter, setTargetFilter] = useState<TtsGoal | 'all'>('all');
  const [modelsOpen, setModelsOpen] = useState(false);
  const [draftOpen, setDraftOpen] = useState(false);
  const [draft, setDraft] = useState<TtsDraft>(() => newDraft({}));
  const [draftErr, setDraftErr] = useState('');
  const [refreshing, setRefreshing] = useState(false);
  const alive = useRef(true);
  const newTask = useRef<string | null>(null);
  const timer = useRef<number | null>(null);
  const manual = useRef(false);
  const uploadingDraft = useRef(false);
  const seq = useRef(0);
  const noticeTimer = useRef<number | null>(null);

  function showNotice(message: string) {
    setNotice(message);
    if (noticeTimer.current !== null) window.clearTimeout(noticeTimer.current);
    noticeTimer.current = window.setTimeout(() => {
      noticeTimer.current = null;
      setNotice('');
    }, 5000);
  }

  function dismissNotice() {
    if (noticeTimer.current !== null) {
      window.clearTimeout(noticeTimer.current);
      noticeTimer.current = null;
    }
    setNotice('');
  }

  async function load(initial = false, manualLoad = false): Promise<boolean> {
    const mine = ++seq.current;
    const [stateR, pipeR] = await Promise.allSettled([ownerApi.ttsState(), ownerApi.ttsPipeline()]);
    if (!alive.current || mine !== seq.current) return false;

    if (stateR.status === 'rejected') {
      const e = stateR.reason as unknown;
      const message = messageFor(e);
      if (isApiError(e) && e.status === 503) {
        setPhase('off');
        setErr(message);
      } else if (manualLoad) {
        setErr(`刷新失败：${message}`);
      } else if (initial) {
        setPhase('error');
        setErr(message);
      }
      return false;
    }

    setState(stateR.value);
    setPhase('ok');
    if (initial) setErr('');

    if (pipeR.status === 'fulfilled') {
      setPipeline(pipeR.value);
      setPipeWarn('');
    } else {
      // 流水线接口尚未上线时，历史作业仍然可用；保留上一次拿到的数据。
      const e = pipeR.reason as unknown;
      setPipeline((prev) => prev ?? EMPTY_PIPELINE);
      if (manualLoad || initial) {
        setPipeWarn(isApiError(e) && e.status === 404
          ? '流水线接口还没上线，当前只能查看历史作业与文件。'
          : `流水线状态获取失败：${messageFor(e)}`);
      }
    }
    return true;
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
      if (noticeTimer.current !== null) window.clearTimeout(noticeTimer.current);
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

  function openDraft() {
    setDraft(newDraft(pipeline?.schema ?? {}));
    setDraftErr('');
    setErr('');
    setNote('');
    setDraftOpen(true);
  }

  function closeDraft() {
    if (busy) return;
    setDraftOpen(false);
    setDraftErr('');
  }

  function updateUpload(key: string, patch: Partial<TtsDraftUpload>) {
    setDraft((d) => ({
      ...d, uploads: d.uploads.map((upload) => upload.key === key ? { ...upload, ...patch } : upload),
    }));
  }

  async function stageDraft(d: TtsDraft) {
    const pending = d.uploads.filter((upload) => upload.status === 'pending');
    if (uploadingDraft.current || !pending.length || taskNameProblem(d.name)) return;
    uploadingDraft.current = true;
    setBusy(true);
    setDraftErr('');
    let taskId = d.taskId;
    try {
      if (!taskId) {
        taskId = (await ownerApi.ttsCreateTask(d.name)).id;
        setDraft((current) => ({ ...current, taskId }));
      }
      for (const upload of pending) {
        updateUpload(upload.key, { status: 'uploading', error: '' });
        try {
          const localHash = await sha256Hex(await upload.file.arrayBuffer());
          const saved = await ownerApi.ttsUploadFile(taskId, upload.file);
          if (saved.sha256?.toLowerCase() !== localHash.toLowerCase()) {
            throw new Error('服务端记录的文件 SHA-256 与浏览器校验不一致。');
          }
          updateUpload(upload.key, { fileId: saved.id, status: saved.ready ? 'ready' : 'syncing' });
        } catch (error) {
          updateUpload(upload.key, { status: 'error', error: showErr(error) });
        }
      }
      await load();
    } catch (error) {
      setDraftErr(showErr(error));
    } finally {
      uploadingDraft.current = false;
      setBusy(false);
    }
  }

  function addDraftFiles(files: FileList | null) {
    if (!files || busy) return;
    const seen = new Set(draft.uploads.map((upload) => upload.key));
    const uploads = [...draft.uploads];
    for (const file of Array.from(files)) {
      const key = uploadKey(file);
      if (seen.has(key) || uploads.length >= 16) continue;
      seen.add(key);
      uploads.push({ key, file, fileId: null, status: 'pending', error: '' });
    }
    const next = { ...draft, uploads };
    setDraft(next);
    void stageDraft(next);
  }

  function changeDraft(patch: Partial<TtsDraft>) {
    const next = { ...draft, ...patch };
    if (patch.goal && patch.goal !== draft.goal) {
      const kinds = goalKinds(patch.goal);
      if (patch.goal !== 'train_cover') next.coverInputId = null;
      next.chosenSteps = next.chosenSteps.filter((kind) => kinds.includes(kind));
      if (!next.chosenSteps.length) next.chosenSteps = ['extract_audio', 'separate_vocals'];
      next.values = defaultValues(pipeline?.schema ?? {}, kinds);
      const original = new Set(goalKinds(draft.goal));
      for (const kind of kinds) {
        if (original.has(kind) && draft.values[kind]) next.values[kind] = draft.values[kind];
      }
      const removed = Object.keys(draft.values).filter((kind) => !kinds.some((k) => k === kind));
      if (removed.length) showNotice('目标已更改，原目标专用步骤的设置已重置。素材和共有步骤设置已保留。');
    }
    setDraft(next);
    if (patch.name) void stageDraft(next);
  }

  function retryDraftFile(key: string) {
    const next = { ...draft, uploads: draft.uploads.map((upload) => upload.key === key
      ? { ...upload, status: 'pending' as const, error: '' } : upload) };
    setDraft(next);
    void stageDraft(next);
  }

  const draftFiles = state?.tasks.find((task) => task.id === draft.taskId)?.files ?? [];
  const displayDraft = {
    ...draft,
    uploads: draft.uploads.map((upload) => {
      const info = draftFiles.find((file) => file.id === upload.fileId);
      if (info?.ready) return { ...upload, status: 'ready' as const, error: '' };
      if (info?.transfer_error) return { ...upload, status: 'error' as const, error: info.transfer_error };
      return upload;
    }),
  };

  async function submitDraft({ draft: d }: { draft: TtsDraft }) {
    if (busy || !d.taskId) return;
    const ids = d.uploads.flatMap((upload) => upload.status === 'ready' && upload.fileId ? [upload.fileId] : []);
    if (!ids.length || ids.length !== d.uploads.length || (['cover', 'vocals', 'custom'].includes(d.goal) && ids.length !== 1)) {
      setDraftErr('请选择当前目标所需且已同步到 Windows 的素材。');
      return;
    }
    setBusy(true);
    setDraftErr('');
    setErr('');
    setNote('');
    const taskId = d.taskId;
    try {
      const body: TtsRunBody = {
        target: d.goal,
        preset: d.preset,
        input_ids: d.goal === 'train_cover' && ids.length > 1
          ? ids.filter((id) => id !== d.coverInputId) : ids,
        skip_steps: d.skipSteps.filter((kind) => SKIPPABLE.has(kind as typeof GATE_STEP)),
        gate_enabled: d.gate,
        ...(d.goal === 'vocals' || d.goal === 'custom' ? { steps: d.chosenSteps } : {}),
        ...(d.goal === 'train' || d.goal === 'train_cover' ? { gates: d.trainingGates } : {}),
        ...(d.goal === 'train_cover' && d.coverInputId ? { cover_input_id: d.coverInputId } : {}),
        params: toParamsPayload(pipeline?.schema ?? {}, d.goal === 'train_cover' ? {
          ...d.values, convert: { ...d.values.convert, model: '' }, preview_clip: { ...d.values.preview_clip, model: '' },
        } : d.values, goalKinds(d.goal)),
      };
      await ownerApi.ttsCreateRun(taskId, body);
      newTask.current = taskId;
      setOpenIds((prev) => new Set(prev).add(taskId));
      setDraftOpen(false);
      setDraft(newDraft(pipeline?.schema ?? {}));
      setQuery('');
      setFilter('all');
      setTargetFilter('all');
      setNote(`已加入「${GOAL_LABEL[d.goal]}」运行。`);
      await load();
    } catch (error) {
      setDraftErr(showErr(error));
    } finally {
      setBusy(false);
    }
  }

  async function archive(taskId: string, archived: boolean) {
    await ownerApi.ttsArchiveTask(taskId, archived);
    await load();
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
  const caps = worker?.capabilities ?? EMPTY_CAPS;
  const schema: TtsParamSchema = pipeline?.schema ?? {};
  const archivedSet = new Set(pipeline?.archived ?? []);
  const needle = query.trim().toLocaleLowerCase();
  const allJobs = tasks.flatMap((t) => t.jobs);
  const activeJob = worker?.active_job ? allJobs.find((j) => j.id === worker.active_job) : undefined;
  const queuedJobs = allJobs.filter((j) => j.status === 'queued').length;
  const runningJobs = allJobs.filter(
    (j) => j.status === 'preparing' || j.status === 'running' || j.status === 'uploading_result',
  ).length;
  const allRuns = pipeline?.runs ?? [];
  const activeRuns = allRuns.filter(isRunActive);
  // 等待确认按 Run 计：试听关卡、数据质检与检查点都算，且从「运行」里分出去。
  const waitingRuns = allRuns.filter((r) => isWaitingStatus(r.status)
    || r.steps.some((step) => isWaitingStatus(step.status)));
  const waitingIds = new Set(waitingRuns.map((r) => r.id));
  const runningRuns = activeRuns.filter((r) => !waitingIds.has(r.id));
  const jobActive = Boolean(worker?.active_job) || runningJobs > 0;
  const jobState = jobActive ? '执行中' : queuedJobs > 0 ? '排队中' : '空闲';
  const jobTone = jobActive ? 'active' : queuedJobs > 0 ? 'waiting' : 'neutral';

  const gpu = worker?.gpu ?? null;
  const gpuName = typeof gpu?.name === 'string' ? gpu.name
    : typeof gpu?.device === 'string' ? gpu.device : '';
  const gpuUsed = typeof gpu?.memory_used === 'number' ? gpu.memory_used : null;
  const gpuTotal = typeof gpu?.memory_total === 'number' ? gpu.memory_total : null;
  // 缺上报时不拿 0 冒充：只有真有总量和已用量才画进度条。
  const gpuPct = gpuUsed != null && gpuTotal != null && gpuTotal > 0
    ? Math.min(100, Math.round((gpuUsed / gpuTotal) * 100)) : null;
  const stagingUsed = typeof state?.staging?.used === 'number' ? state.staging.used : null;
  const stagingLimit = typeof state?.staging?.limit === 'number' ? state.staging.limit : null;
  const stagingPct = stagingUsed != null && stagingLimit != null && stagingLimit > 0
    ? Math.min(100, Math.round((stagingUsed / stagingLimit) * 100)) : null;

  const categoryOf = (task: TtsTask) => projectCategory(
    task, runListOf(pipeline, task.id), archivedSet.has(task.id),
  );
  const categoryMap = new Map(tasks.map((task) => [task.id, categoryOf(task)]));
  const shortIdMap = shortIds(tasks);
  const matches = (t: TtsTask, runs: TtsRun[]) => {
    if (needle && !t.name.toLocaleLowerCase().includes(needle)) return false;
    if (targetFilter !== 'all' && !runs.some((r) => goalOf(r.target) === targetFilter)) return false;
    return true;
  };
  const visible = (t: TtsTask) => {
    const runs = runListOf(pipeline, t.id);
    if (!matches(t, runs)) return false;
    // 归档默认隐藏；「全部」的计数仍含归档，用「共 X 个 · 当前显示 Y 个」表达差。
    if (filter === 'all') return categoryMap.get(t.id) !== 'archived';
    return categoryMap.get(t.id) === filter;
  };

  const counts = {
    all: tasks.length,
    active: tasks.filter((t) => categoryMap.get(t.id) === 'active').length,
    done: tasks.filter((t) => categoryMap.get(t.id) === 'done').length,
    failed: tasks.filter((t) => categoryMap.get(t.id) === 'failed').length,
    draft: tasks.filter((t) => categoryMap.get(t.id) === 'draft').length,
    archived: tasks.filter((t) => categoryMap.get(t.id) === 'archived').length,
  };
  const shownCount = tasks.filter(visible).length;
  const targetOptions = GOAL_ORDER.filter((g) => allRuns.some((r) => goalOf(r.target) === g));

  return (
    <div class="tts-page">
      <PageHead
        title="语音合成"
        actions={
          <>
            <button type="button" class="btn tts-primary" onClick={openDraft}>＋ 新建项目</button>
            <button type="button" class="btn tts-primary tts-refresh" disabled={refreshing}
                    aria-busy={refreshing} onClick={() => void refreshNow()}>
              <span class="tts-refresh-icon" aria-hidden="true" />
              {refreshing ? '刷新中…' : '刷新'}
            </button>
          </>
        }
      />

      {notice && (
        <div class="tts-feedback tts-feedback-notice tts-notice" role="status">
          <span>{notice}</span>
          <button type="button" class="tts-notice-close" aria-label="关闭提示"
                  onClick={dismissNotice}>×</button>
        </div>
      )}
      {note && <div class="tts-feedback tts-feedback-ok" role="status">{note}</div>}
      {err && <div class="tts-feedback tts-feedback-bad" role="alert">{err}</div>}
      {pipeWarn && <div class="alert warn small">{pipeWarn}</div>}

      <section class="tts-statusbar" aria-label="系统状态">
        <div class="tts-statusbar-head">
          <h2 class="tts-statusbar-title">系统状态</h2>
          <button
            type="button"
            class={modelsOpen ? 'btn tts-secondary tts-models-btn on' : 'btn tts-secondary tts-models-btn'}
            aria-expanded={modelsOpen}
            aria-controls={modelsOpen ? 'tts-models-panel' : undefined}
            onClick={() => setModelsOpen((value) => !value)}
          >
            能力与模型库
            <span class={modelsOpen ? 'tts-chevron tts-chevron-up' : 'tts-chevron'} aria-hidden="true" />
          </button>
        </div>
        <div class="tts-statusbar-grid">
          <div class="tts-sb">
            <span class="tts-sb-k">Worker</span>
            <span class="tts-sb-v"><Status tone={worker?.online ? 'good' : 'danger'}>{worker?.online ? '在线' : '离线'}</Status></span>
          </div>
          <div class="tts-sb" title={gpuName || '工作机尚未上报 GPU'}>
            <span class="tts-sb-k">GPU</span>
            <span class="tts-sb-v">{gpuName || '未上报'}</span>
          </div>
          <div class="tts-sb">
            <span class="tts-sb-k">当前</span>
            <span class="tts-sb-v">
              <Status tone={jobTone}>
                {jobState}
              </Status>
              <span class="tts-sb-sub">
                {activeJob ? `${JOB_LABEL[activeJob.kind] ?? activeJob.kind} · ` : ''}排队 {queuedJobs} · 执行 {runningJobs}
              </span>
            </span>
          </div>
          <div class="tts-sb">
            <span class="tts-sb-k">流水线</span>
            <span class="tts-sb-v">运行 {runningRuns.length} · 等待确认 {waitingRuns.length}</span>
          </div>
          <div class="tts-sb tts-sb-meter" title={gpuUsed != null && gpuTotal != null
            ? `GPU 显存 ${fmtBytes(gpuUsed)} / ${fmtBytes(gpuTotal)}` : '工作机尚未上报显存'}>
            <span class="tts-sb-k">GPU 显存</span>
            <span class="tts-sb-v">
              {gpuUsed != null && gpuTotal != null ? `${fmtBytes(gpuUsed)} / ${fmtBytes(gpuTotal)}` : '未上报'}
            </span>
            {gpuPct != null && (
              <progress class="tts-meter" aria-label="GPU 显存占用" value={gpuPct} max={100} />
            )}
          </div>
          <div class="tts-sb tts-sb-meter" title={`暂存 ${stagingUsed != null ? fmtBytes(stagingUsed) : '未上报'} / ${stagingLimit != null && stagingLimit > 0 ? fmtBytes(stagingLimit) : '未限制'}`}>
            <span class="tts-sb-k">暂存</span>
            <span class="tts-sb-v">
              {stagingUsed != null ? fmtBytes(stagingUsed) : '未上报'} / {stagingLimit != null && stagingLimit > 0 ? fmtBytes(stagingLimit) : '未限制'}
            </span>
            {stagingPct != null && <progress class="tts-meter" aria-label="暂存占用" value={stagingPct} max={100} />}
          </div>
        </div>
        {modelsOpen && <TtsModelPanel caps={caps} />}
      </section>

      {!worker?.online && (
        <div class="alert warn small">
          worker 没有心跳；能力列表可能停在最后一次上报。项目仍可创建与上传，但会停在队列里，等 worker 上线后再执行。
        </div>
      )}

      {draftOpen && (
        <section class="tts-draft" aria-labelledby="tts-draft-heading">
          <div class="tts-section-head">
            <h2 id="tts-draft-heading">新建项目草稿</h2>
            <span class="tts-count">上传素材后保存为草稿，提交后才启动处理</span>
            <button type="button" class="tts-draft-close" aria-label="关闭新建项目草稿" title="关闭"
                    disabled={busy} onClick={closeDraft}>×</button>
          </div>
          <TtsWizard
            mode="draft"
            draft={displayDraft}
            available={draftFiles}
            caps={caps}
            schema={schema}
            presets={pipeline?.presets}
            online={worker?.online ?? false}
            busy={busy}
            err={draftErr}
            nameLocked={Boolean(draft.taskId)}
            onAddFiles={addDraftFiles}
            onRemoveUpload={(key) => setDraft((d) => ({ ...d, uploads: d.uploads.filter((u) => u.key !== key) }))}
            onRetryUpload={retryDraftFile}
            onChange={changeDraft}
            onSubmit={(payload) => void submitDraft(payload)}
            onCancel={closeDraft}
          />
        </section>
      )}

      <section class="tts-workspace" aria-labelledby="tts-tasks-heading">
        <div class="tts-section-head">
          <h2 id="tts-tasks-heading">项目</h2>
          <span class="tts-count">共 {tasks.length} 个 · 当前显示 {shownCount} 个</span>
        </div>

        {tasks.length > 0 && (
          <div class="tts-toolbar">
            <div class="tts-search">
              <input class="tts-search-input" type="search" placeholder="输入项目名"
                     aria-label="搜索项目名" value={query}
                     onInput={(e) => setQuery((e.target as HTMLInputElement).value)} />
              {query && <button type="button" class="text-btn" onClick={() => setQuery('')}>清空搜索</button>}
            </div>
            <Segmented
              ariaLabel="项目筛选"
              value={filter}
              items={[
                { key: 'all', label: '全部', n: counts.all },
                { key: 'active', label: '进行中', n: counts.active },
                { key: 'done', label: '已完成', n: counts.done },
                { key: 'failed', label: '失败', n: counts.failed },
                { key: 'draft', label: '草稿', n: counts.draft },
                { key: 'archived', label: '已归档', n: counts.archived },
              ]}
              onChange={(k) => setFilter(k as ProjectFilter)}
            />
            {targetOptions.length > 0 && (
              <label class="tts-target-filter">
                <span class="small muted">目标</span>
                <select value={targetFilter} aria-label="按目标筛选"
                        onChange={(e) => setTargetFilter((e.target as HTMLSelectElement).value as TtsGoal | 'all')}>
                  <option value="all">全部目标</option>
                  {targetOptions.map((g) => <option key={g} value={g}>{GOAL_LABEL[g]}</option>)}
                </select>
              </label>
            )}
            {tasks.length > 1 && (
              <button type="button" class="btn tts-secondary tts-collapse-all"
                      disabled={!tasks.some((task) => openIds.has(task.id))}
                      onClick={() => setOpenIds(new Set())}>全部收起</button>
            )}
          </div>
        )}

        {tasks.length === 0 ? (
          <div class="tts-empty">
            <strong>还没有项目</strong>
            <span>点「新建项目」选目标与素材；只有提交时才会在服务器创建项目。</span>
          </div>
        ) : (
          <>
            <ul class="tts-tasks">
              {tasks.map((t) => {
                const runs = runListOf(pipeline, t.id);
                const category = categoryMap.get(t.id) ?? 'draft';
                return (
                  <ProjectCard
                    key={t.id}
                    shortId={shortIdMap.get(t.id) ?? t.id.slice(0, 6)}
                    task={t}
                    runs={runs}
                    archived={archivedSet.has(t.id)}
                    category={category}
                    badge={projectBadge(t, runs, category)}
                    caps={caps}
                    schema={schema}
                    presets={pipeline?.presets}
                    online={worker?.online ?? false}
                    open={openIds.has(t.id)}
                    hidden={!visible(t)}
                    onToggle={() => toggleTask(t.id)}
                    onChanged={() => load()}
                    onArchive={archive}
                  />
                );
              })}
            </ul>
            {shownCount === 0 && (
              <div class="tts-empty">
                <strong>没有匹配的项目</strong>
                <span>{filter === 'archived' ? '还没有归档的项目，或搜索词不匹配。' : '试试其他名字、目标或筛选条件。'}</span>
              </div>
            )}
          </>
        )}
      </section>
    </div>
  );
}
