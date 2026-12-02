/** 目标向导：五个入口 → 素材 → 设定 → 提交。
 *
 * 草稿全部留在浏览器里：切目标、上一步、取消再回来都不丢已选的素材和参数；
 * 只有真正提交时才创建 task（新项目）或 Run（已有项目）。本阶段只有「用已有模型翻唱」
 * 能提交，其余目标可以配置、保存草稿，但提交键明确禁用。
 */
import { TtsParameterPlans } from './tts-presets';
import { useRef, useState } from 'preact/hooks';
import { taskNameProblem } from '@shared/validate';
import { MultiSelect, Select } from '../select';
import type {
  TtsCapabilities,
  TtsFile,
  TtsGoal,
  TtsParamSchema,
  TtsPreset,
  TtsStepKind,
} from '../api';
import {
  AUDIO_RE,
  choicesFor,
  GOAL_DESC,
  GOAL_LABEL,
  GATE_STEP,
  GoalPicker,
  ParamsEditor,
  PRESET_LABEL,
  PRESET_NOTE,
  PretrainedList,
  presetValues,
  SKIPPABLE,
  STEP_LABEL,
  STEP_ORDER,
  TRAIN_STEP_ORDER,
  VOCAL_STEP_ORDER,
  CUSTOM_STEP_ORDER,
  VIDEO_RE,
  type TtsDraft,
  type TtsDraftUpload,
} from './tts-shared';
import { fmtBytes, Segmented } from '../ui';

export interface WizardSubmit {
  draft: TtsDraft;
  /** 已有项目选中的就绪文件；新项目由页面从草稿上传记录里取 ready 的 file id。 */
  inputIds: string[];
}

/** 当前目标真正会执行的步骤；跳过项与关闭的关卡不算。 */
function activeKinds(draft: TtsDraft, kinds: TtsStepKind[]): TtsStepKind[] {
  return kinds.filter((kind) => {
    if (draft.skipSteps.includes(kind)) return false;
    if (kind === 'dataset_review' || kind === 'checkpoint_compare' || kind === 'register_checkpoint') return false;
    if (kind === GATE_STEP && !draft.gate) return false;
    return true;
  });
}

/** schema 说这一步要模型、但服务端没给任何可选值时，提前拦住提交。 */
function missingModel(kind: TtsStepKind, caps: TtsCapabilities, schema: TtsParamSchema): string {
  for (const spec of schema[kind] ?? []) {
    if (spec.type !== 'model') continue;
    if (choicesFor(spec, caps, kind).length === 0) return `「${STEP_LABEL[kind]}」的${spec.label}还没有可用选项。`;
  }
  return '';
}

function allowedFor(goal: TtsGoal, name: string): boolean {
  return AUDIO_RE.test(name) || /\.mp4$/i.test(name) || (goal === 'custom' && VIDEO_RE.test(name));
}

function materialProblem(draft: TtsDraft, mode: 'draft' | 'project', count: number): string {
  if (count === 0) {
    return mode === 'draft' ? '先选择至少一个要上传的素材文件。' : '先选择至少一个已就绪的素材。';
  }
  if (['cover', 'vocals', 'custom'].includes(draft.goal) && count > 1) {
    return '这个目标一次只处理一个素材。';
  }
  return '';
}

function uploadText(upload: TtsDraftUpload): string {
  switch (upload.status) {
    case 'pending': return '等有效项目名';
    case 'uploading': return '上传中…';
    case 'syncing': return '等待工作机同步';
    case 'ready': return '就绪';
    default: return '上传失败';
  }
}

export function goalKinds(goal: TtsGoal): TtsStepKind[] {
  // 训练目标不经过翻唱流水线；只处理人声不需要转换音色与试听关卡。
  if (goal === 'train') return TRAIN_STEP_ORDER;
  if (goal === 'train_cover') return [...new Set([...TRAIN_STEP_ORDER, ...STEP_ORDER])];
  if (goal === 'vocals') return VOCAL_STEP_ORDER;
  if (goal === 'custom') return CUSTOM_STEP_ORDER;
  return STEP_ORDER;
}

/** 只有会「转换音色」的目标才有关卡；训练与纯人声处理没有可试听的转换结果。 */
export function goalHasGate(goal: TtsGoal): boolean {
  return goal === 'cover' || goal === 'train_cover';
}

export function TtsWizard({ mode, draft, available, caps, schema, presets, online, busy, err,
  nameLocked, onAddFiles, onRemoveUpload, onRetryUpload, onChange, onSubmit, onCancel }: {
  mode: 'draft' | 'project';
  draft: TtsDraft;
  available: TtsFile[];
  caps: TtsCapabilities;
  schema: TtsParamSchema;
  presets?: Record<string, unknown>;
  online: boolean;
  busy: boolean;
  err: string;
  /** 草稿已经建了项目：服务端没有改名接口，名称只读。 */
  nameLocked?: boolean;
  onAddFiles?: (files: FileList | null) => void;
  onRemoveUpload?: (key: string) => void;
  onRetryUpload?: (key: string) => void;
  onChange: (patch: Partial<TtsDraft>) => void;
  onSubmit: (payload: WizardSubmit) => void;
  onCancel?: () => void;
}) {
  const fileRef = useRef<HTMLInputElement | null>(null);
  const [dragging, setDragging] = useState(false);
  const kinds = goalKinds(draft.goal);
  const stepIndex = draft.step === 'target' ? 0 : draft.step === 'material' ? 1 : 2;
  const steps = [
    { key: 'target' as const, label: '选择目标' },
    { key: 'material' as const, label: '素材' },
    { key: 'settings' as const, label: '流程与参数' },
  ];
  const processing = draft.goal === 'vocals' || draft.goal === 'custom';
  const selectedKinds = processing ? kinds.filter((kind) => draft.chosenSteps.includes(kind)) : kinds;
  const count = mode === 'draft' ? draft.uploads.length : draft.selectedIds.length;

  const options = available
    .filter((f) => f.ready && allowedFor(draft.goal, f.name))
    .map((f) => ({ value: f.id, label: f.name, hint: fmtBytes(f.size) }));

  const nameIssue = mode === 'draft' && !nameLocked ? taskNameProblem(draft.name) : null;
  const nameProblem = draft.name ? nameIssue : null;
  const wrongKind = count > 0 && (mode === 'draft'
    ? draft.uploads.some((u) => !allowedFor(draft.goal, u.file.name))
    : draft.selectedIds.some((id) => !options.some((o) => o.value === id)));
  const material = wrongKind
    ? '当前目标的素材类型不适用，请返回重选。'
    : materialProblem(draft, mode, count);
  const unsynced = mode === 'draft'
    ? draft.uploads.filter((u) => u.status !== 'ready').length
    : 0;
  const combined = draft.goal === 'train_cover';
  const coverOptions = mode === 'draft'
    ? draft.uploads.flatMap((item) => item.status === 'ready' && item.fileId
      ? [{ value: item.fileId, label: item.file.name }] : [])
    : options;
  const missingCover = combined && !coverOptions.some((option) => option.value === draft.coverInputId);
  const modelIssue = activeKinds(draft, selectedKinds)
    .filter((kind) => !combined || (kind !== 'preview_clip' && kind !== 'convert'))
    .map((kind) => missingModel(kind, caps, schema))
    .find(Boolean) ?? '';
  const training = draft.goal === 'train' || draft.goal === 'train_cover';
  const noVoice = draft.goal === 'cover' && caps.voice.length === 0;
  const trainValues = draft.values.train ?? {};
  const rate = Number(trainValues.sample_rate || 40000);
  const vocoder = trainValues.vocoder || "HiFi-GAN";
  const matchingBases = caps.pretrained.filter((entry) => entry.sample_rate === rate &&
    entry.architecture === vocoder && entry.compatible !== false);
  const completeBases = matchingBases.filter((entry) => entry.available !== false &&
    entry.g_present === true && entry.d_present === true);
  const chosenBase = trainValues.pretrained || 'default';
  const missingFiles = [
    ...(!matchingBases.some((entry) => entry.g_present) ? [`f0G${rate / 1000}k.pth`] : []),
    ...(!matchingBases.some((entry) => entry.d_present) ? [`f0D${rate / 1000}k.pth`] : []),
  ];
  const baseProblem = training && chosenBase !== 'none' &&
    !completeBases.some((entry) => chosenBase === 'default' || entry.id === chosenBase)
    ? `${rate / 1000} kHz 没有所选的完整 ${vocoder} 底模。请检查 ${missingFiles.join('、') || 'G/D 配对'}，放在 E:\\TTS\\applio\\rvc\\models\\pretraineds\\${vocoder === 'RefineGAN' ? 'refinegan' : 'hifi-gan'}\\。` : '';
  const wizardSchema = training ? {
    ...schema,
    dataset_review: [],
    ...(combined ? {
      convert: (schema.convert ?? []).filter((spec) => spec.key !== 'model'),
      preview_clip: (schema.preview_clip ?? []).filter((spec) => spec.key !== 'model'),
    } : {}),
    checkpoint_compare: (schema.checkpoint_compare ?? []).filter((spec) => spec.key !== 'checkpoint_id'),
    train: (schema.train ?? []).map((spec) => spec.key === 'pretrained' ? {
      ...spec,
      choices: [
        ...(completeBases.length > 0 ? [{ value: 'default', label: '自动选择完整配对' }] : []),
        ...completeBases.map((entry) => ({ value: entry.id, label: entry.label })),
        { value: 'none', label: '从零训练' },
      ],
    } : spec),
  } : schema;
  const workflowIssue = processing && !selectedKinds.length ? '请选择至少一个处理步骤。'
    : processing && selectedKinds.includes('mix') &&
      (!selectedKinds.includes('separate_vocals') || !selectedKinds.includes('convert'))
      ? '混音需要先分离伴奏并转换人声。' : '';
  const submitReason = material
    || (mode === 'draft' && !nameLocked && nameIssue)
    || (mode === 'draft' && !draft.taskId ? '项目还没有创建，请填写名称并选择素材。' : '')
    || (unsynced > 0 ? `还有 ${unsynced} 个素材在传输。` : '')
    || (missingCover ? '请选择一首已同步的翻唱歌曲。' : '')
    || (noVoice ? '还没有可用的音色模型。' : '')
    || (training && !trainValues.name?.trim() ? '请输入登记后的模型名。' : '')
    || baseProblem || workflowIssue || modelIssue
    || (!online ? 'Worker 离线，暂时不能提交。' : '');
  const nameBlocked = mode === 'draft' && !nameLocked && Boolean(nameIssue);
  const nextReason = material || (nameBlocked ? nameIssue ?? '' : '');

  function addLocal(files: FileList | null) {
    if (!files) return;
    onAddFiles?.(files);
    if (fileRef.current) fileRef.current.value = '';
  }

  function setSkip(kind: TtsStepKind, on: boolean) {
    const set = new Set(draft.skipSteps);
    if (on) set.add(kind);
    else set.delete(kind);
    onChange({ skipSteps: [...set] });
  }

  function changePreset(preset: TtsPreset) {
    onChange({ preset, values: presetValues(presets, preset, schema, kinds) });
  }

  return (
    <div class="tts-wizard">
      <ol class="tts-stepper" aria-label="向导进度">
        {steps.map((item, index) => {
          const state = index < stepIndex ? 'done' : index === stepIndex ? 'current' : 'todo';
          const reachable = index < stepIndex;
          return (
            <li class={`tts-stepper-item tts-stepper-${state}`} key={item.key}>
              <button
                type="button"
                class="tts-stepper-btn"
                aria-current={state === 'current' ? 'step' : undefined}
                disabled={busy || !reachable}
                onClick={() => {
                  if (reachable) onChange({ step: item.key });
                }}
              >
                <span class="tts-stepper-dot" aria-hidden="true">
                  {state === 'done' ? '✓' : index + 1}
                </span>
                <span class="tts-stepper-label">{item.label}</span>
              </button>
            </li>
          );
        })}
      </ol>

      {err && <div class="tts-feedback tts-feedback-bad" role="alert">{err}</div>}

      {draft.step === 'target' ? (
        <div class="tts-wizard-body">
          <GoalPicker goal={draft.goal} onChange={(goal) => onChange({ goal, step: 'material' })} />
          <div class="tts-wizard-foot">
            <div class="tts-wizard-left">
              {onCancel && <button type="button" class="text-btn" disabled={busy} onClick={onCancel}>取消</button>}
              <span class="tts-muted">选择目标后自动进入素材。</span>
            </div>
          </div>
        </div>
      ) : draft.step === 'material' ? (
        <div class="tts-wizard-body">
          {mode === 'draft' && (
            <label class="field">
              <span>项目名</span>
              <input
                type="text"
                value={draft.name}
                placeholder="例如：某个歌手的三首歌"
                disabled={nameLocked}
                aria-invalid={Boolean(nameProblem)}
                onInput={(e) => onChange({ name: (e.target as HTMLInputElement).value })}
              />
              {nameProblem && <small class="field-err" role="alert">{nameProblem}</small>}
              {nameLocked && (
                <small class="muted">
                  项目已创建，名称不能再改；取消后它会留在项目列表里，作为未提交草稿。
                </small>
              )}
            </label>
          )}

          <div class="tts-material">
            <div class="tts-material-head">
              <strong>素材</strong>
              <span class="small muted">
                {draft.goal === 'train' || draft.goal === 'train_cover'
                  ? '音频或带音轨的 MP4，可多选。'
                  : '音频或带音轨的视频，一次一个。'}
              </span>
              {count > 0 && (
                <button type="button" class="text-btn" disabled={busy}
                        onClick={() => onChange({ selectedIds: [], uploads: [], coverInputId: null })}>清空重选</button>
              )}
            </div>

            {mode === 'draft' ? (
              <>
                <label
                  class={`tts-upload tts-dropzone${dragging ? ' on' : ''}${busy ? ' tts-upload-disabled' : ''}`}
                  onDragOver={(event) => {
                    event.preventDefault();
                    if (!busy) setDragging(true);
                  }}
                  onDragLeave={() => setDragging(false)}
                  onDrop={(event) => {
                    event.preventDefault();
                    setDragging(false);
                    if (!busy) addLocal(event.dataTransfer?.files ?? null);
                  }}
                >
                  <input ref={fileRef} type="file" multiple disabled={busy}
                         aria-label="选择素材文件" onChange={(e) => addLocal((e.target as HTMLInputElement).files)} />
                  <span class="tts-dropzone-icon" aria-hidden="true">＋</span>
                  <strong>拖拽文件到这里，或点击选择</strong>
                  <small>音频或带音轨的 MP4，可多选，最多 16 个。</small>
                </label>
                {draft.uploads.length === 0 ? (
                  <p class="tts-empty-line">还没有选素材；选好文件并且项目名有效后才会创建项目。</p>
                ) : (
                  <ul class="tts-local-files">
                    {draft.uploads.map((u) => (
                      <li key={u.key}>
                        <div class="tts-local-file-main">
                          <span class="tts-file-name" title={u.file.name}>{u.file.name}</span>
                          <span class="small muted" title={`${fmtBytes(u.file.size)}（${u.file.size.toLocaleString()} 字节）`}>
                            {fmtBytes(u.file.size)}
                          </span>
                        </div>
                        <span class={`tts-upload-state tts-upload-${u.status}`} role="status">
                          {uploadText(u)}
                        </span>
                        {u.status === 'error' && (
                          <button type="button" class="text-btn" disabled={busy}
                                  onClick={() => onRetryUpload?.(u.key)}>重试上传</button>
                        )}
                        <button type="button" class="text-btn" disabled={busy || u.status === 'uploading'}
                                aria-label={`移除 ${u.file.name}`}
                                onClick={() => onRemoveUpload?.(u.key)}>移除</button>
                        {u.error && <small class="field-err" role="alert">{u.error}</small>}
                      </li>
                    ))}
                  </ul>
                )}
                {draft.taskId && (
                  <p class="small muted" role="status">
                    草稿项目已创建；素材同步到工作机后按钮才会变成可提交。现在取消不会删除项目与已传素材。
                  </p>
                )}
              </>
            ) : (
              <>
                {options.length === 0 ? (
                  <p class="small muted">这个项目还没有适用于「{GOAL_LABEL[draft.goal]}」的就绪素材；先在上面的素材区上传并等它就绪。</p>
                ) : draft.goal === 'cover' || processing ? (
                  <div class="field">
                    <span>选择一个素材</span>
                    <Select
                      ariaLabel="输入素材"
                      value={draft.selectedIds[0] ?? ''}
                      options={options}
                      placeholder="选择一个就绪素材"
                      onChange={(v) => onChange({ selectedIds: v ? [v] : [] })}
                    />
                  </div>
                ) : (
                  <div class="field">
                    <span>选择素材</span>
                    <MultiSelect
                      ariaLabel="输入素材"
                      values={draft.selectedIds}
                      options={options}
                      placeholder="选择一个或多个"
                      onChange={(v) => onChange({ selectedIds: v })}
                    />
                  </div>
                )}
              </>
            )}
            {combined && (
              <div class="field">
                <span>翻唱歌曲</span>
                <Select ariaLabel="翻唱歌曲" value={draft.coverInputId ?? ''} options={coverOptions}
                        placeholder="选择一份已同步的歌曲" disabled={coverOptions.length === 0}
                        onChange={(value) => onChange({ coverInputId: value })} />
                <small class="muted">登记本次训练的模型后，自动翻唱这首歌。</small>
              </div>
            )}
          </div>

          <div class="tts-wizard-foot">
            <div class="tts-wizard-left">
              {onCancel && (
                <button type="button" class="text-btn" disabled={busy} onClick={onCancel}>取消</button>
              )}
              <span class="tts-muted">{nextReason || ''}</span>
            </div>
            <div class="tts-wizard-acts">
              <button type="button" class="btn tts-secondary" disabled={busy}
                      onClick={() => onChange({ step: 'target' })}>上一步</button>
              <button
                type="button"
                class="btn tts-primary"
                disabled={busy || Boolean(nextReason)}
                title={nextReason || '进入流程与参数'}
                onClick={() => onChange({ step: 'settings' })}
              >
                下一步：流程与参数
              </button>
            </div>
          </div>
        </div>
      ) : (
        <div class="tts-wizard-body">
          <div class="tts-wizard-target">
            <div>
              <strong>{GOAL_LABEL[draft.goal]}</strong>
              <span class="small muted">{GOAL_DESC[draft.goal]}</span>
            </div>
            <button type="button" class="text-btn" disabled={busy} onClick={() => onChange({ step: 'target' })}>
              返回重选
            </button>
          </div>

          {noVoice && (
            <div class="alert warn small" role="alert">
              <strong>还没有可用的音色模型。</strong>{' '}
              可以先用「训练声音模型」训练并登记一个模型。
            </div>
          )}

          <section class="tts-wizard-section">
            <h5>预设</h5>
            <Segmented
              ariaLabel="参数预设"
              value={draft.preset}
              items={(['fast', 'standard', 'quality'] as TtsPreset[]).map((p) => ({ key: p, label: PRESET_LABEL[p] }))}
              onChange={(k) => changePreset(k as TtsPreset)}
            />
            <p class="small muted">{PRESET_NOTE[draft.preset]}</p>
          </section>

          {(draft.goal === 'train' || draft.goal === 'train_cover') && (
            <section class="tts-wizard-section">
              <h5>预训练底模清单</h5>
              <PretrainedList caps={caps} />
            </section>
          )}

          {kinds.length > 0 && (
            <section class="tts-wizard-section">
              <h5>步骤</h5>
              <div class="tts-skip-row">
                {processing && kinds.map((kind) => {
                  const checked = draft.chosenSteps.includes(kind);
                  return <label class={checked ? 'tts-check on' : 'tts-check'} key={kind}>
                    <input type="checkbox" checked={checked} onChange={(event) => onChange({
                      chosenSteps: event.currentTarget.checked ? [...draft.chosenSteps, kind]
                        : draft.chosenSteps.filter((item) => item !== kind),
                    })} />
                    <span><strong>{STEP_LABEL[kind]}</strong></span>
                  </label>;
                })}
                {!processing && kinds.filter((kind) => SKIPPABLE.has(kind)).map((kind) => (
                  <label class={draft.skipSteps.includes(kind) ? 'tts-check on' : 'tts-check'} key={kind}>
                    <input type="checkbox"
                           checked={draft.skipSteps.includes(kind)}
                           onChange={(e) => setSkip(kind, (e.target as HTMLInputElement).checked)} />
                    <span><strong>跳过「{STEP_LABEL[kind]}」</strong><small>这一步可选；跳过不影响后面。</small></span>
                  </label>
                ))}
                {goalHasGate(draft.goal) && <label class={draft.gate ? 'tts-check on' : 'tts-check'}>
                  <input type="checkbox" checked={draft.gate}
                         onChange={(e) => onChange({ gate: (e.target as HTMLInputElement).checked })} />
                  <span>
                    <strong>开启试听关卡（{STEP_LABEL[GATE_STEP]}）</strong>
                    <small>试听成功后会停下来等你确认；关闭则自动进入转换。</small>
                  </span>
                </label>}
                {training && (['dataset_review', 'checkpoint_compare'] as const).map((gate) => (
                  <label class="tts-check" key={gate}>
                    <input type="checkbox" checked={draft.trainingGates[gate]} onChange={(event) => onChange({
                      trainingGates: { ...draft.trainingGates, [gate]: event.currentTarget.checked },
                    })} />
                    <span><strong>{STEP_LABEL[gate]}</strong><small>{gate === 'dataset_review'
                      ? '关闭后，全部片段参与训练。'
                      : '关闭后，直接登记最后一个检查点，保留所有检查点。'}</small></span>
                  </label>
                ))}
              </div>
            </section>
          )}

          {kinds.length > 0 && (
            <section class="tts-wizard-section">
              <h5>参数</h5>
              {training && <p class="small muted">
                34.84 秒样本、40 kHz、batch 2 实测首轮约 8 分钟（含启动）。较长素材和后续轮次耗时随数据变化。
                {Number(trainValues.batch_size || 2) > 4 && <strong> 当前批大小超出实测范围，8 GB 显存可能不足。</strong>}
              </p>}
              <TtsParameterPlans draft={draft} apply={(plan) => onChange({
                preset: plan.preset,
                values: presetValues({ [plan.preset]: { params: plan.values } }, plan.preset, schema, kinds),
              })} />
              <details class="tts-advanced" open={training ? true : undefined}>
                <summary>调整参数</summary>
                <ParamsEditor
                schema={wizardSchema}
                kinds={selectedKinds}
                values={draft.values}
                caps={caps}
                onChange={(kind, key, value) => onChange({
                  values: {
                    ...draft.values,
                    [kind]: {
                      ...(draft.values[kind] ?? {}),
                      ...(kind === 'train' && ['sample_rate', 'vocoder'].includes(key) ? { pretrained: 'default' } : {}),
                      [key]: value,
                    },
                  },
                })}
                />
              </details>
            </section>
          )}

          <div class="tts-wizard-foot">
            <div class="tts-wizard-left">
              {onCancel && (
                <button type="button" class="text-btn" disabled={busy} onClick={onCancel}>取消</button>
              )}
              <span class="tts-muted">{submitReason}</span>
            </div>
            <div class="tts-wizard-acts">
              <button type="button" class="btn tts-secondary" disabled={busy}
                      onClick={() => onChange({ step: 'material' })}>上一步</button>
              <button type="button" class="btn tts-primary"
                      disabled={busy || Boolean(submitReason)}
                      title={submitReason || (mode === 'draft' ? '提交并开始' : '开始处理')}
                      onClick={() => onSubmit({ draft, inputIds: mode === 'project' ? draft.selectedIds : [] })}>
                {busy ? '提交中…' : mode === 'draft' ? '提交并开始' : '开始处理'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
