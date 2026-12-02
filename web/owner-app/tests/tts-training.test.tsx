/** 训练目标 A 的四个可接入组件：数据质检、检查点对照、底模筛选、训练结果。 */
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { render } from 'preact';
import type { ComponentChild } from 'preact';
import { act } from 'preact/test-utils';
import { useState } from 'preact/hooks';
import type { TtsPretrained } from '../src/api';
import {
  CheckpointReview,
  DatasetReview,
  TrainingPretrainedField,
  TrainingResultsCard,
  type CheckpointDecision,
  type DatasetClip,
  type TrainingArtifact,
  type TrainingCheckpoint,
  type TrainingPretrainedValue,
} from '../src/pages/tts-training';

let root: HTMLElement;

beforeEach(() => {
  root = document.createElement('div');
  document.body.appendChild(root);
});

afterEach(() => {
  render(null, root);
  root.remove();
});

async function mount(node: ComponentChild) {
  await act(async () => {
    render(node, root);
  });
}

async function click(el: Element) {
  await act(async () => {
    (el as HTMLElement).click();
  });
}

function text(): string {
  return root.textContent ?? '';
}

function button(label: string): HTMLButtonElement {
  const hit = Array.from(root.querySelectorAll('button'))
    .find((item) => item.textContent?.trim() === label);
  if (!hit) {
    throw new Error(`找不到按钮：${label}（有：${Array.from(root.querySelectorAll('button')).map((b) => b.textContent).join('|')}）`);
  }
  return hit as HTMLButtonElement;
}

async function chooseOption(ariaLabel: string, optionText: string) {
  let options = Array.from(root.querySelectorAll('[role="option"]'));
  if (options.length === 0) {
    const trigger = root.querySelector(`button[aria-label="${ariaLabel}"]`);
    if (!trigger) throw new Error(`找不到下拉框：${ariaLabel}`);
    await click(trigger);
    options = Array.from(root.querySelectorAll('[role="option"]'));
  }
  const hit = options.find((item) => item.textContent?.trim() === optionText)
    ?? options.find((item) => item.textContent?.includes(optionText));
  if (!hit) {
    throw new Error(`找不到选项：${optionText}（有：${options.map((o) => o.textContent).join('|')}）`);
  }
  await click(hit);
}

function artifact(
  id: string, name: string, group: string, bytes: number,
  over: Partial<TrainingArtifact> = {},
): TrainingArtifact {
  return { id, name, group, bytes, ...over };
}

const CLIPS: DatasetClip[] = [
  {
    id: 'c1', name: 'clip-001.wav', durationSeconds: 60, sourceInputId: 'input-a',
    loudnessLufs: -18.25, previewUrl: '/v2/tts/files/f1/preview',
  },
  { id: 'c2', name: 'clip-002.wav', durationSeconds: 45, sourceInputId: 'input-a', loudnessLufs: -20 },
  { id: 'c3', name: 'clip-003.wav', durationSeconds: null, sourceInputId: 'input-b' },
];

function DatasetHarness({ onChange }: { onChange: (ids: string[]) => void }) {
  const [excluded, setExcluded] = useState<string[]>(['c2']);
  return (
    <DatasetReview
      clips={CLIPS}
      excludedIds={excluded}
      onChangeExcluded={(ids) => {
        setExcluded(ids);
        onChange(ids);
      }}
    />
  );
}

describe('数据质检', () => {
  test('试听、排除与有效总时长：排除只影响训练，不删除片段', async () => {
    const changed = vi.fn();
    await mount(<DatasetHarness onChange={changed} />);

    expect(text()).toContain('有效总时长 1:00');
    expect(text()).toContain('训练使用 2 段');
    expect(text()).toContain('clip-003.wav');
    expect(text()).toContain('未测量');
    expect(text()).toContain('-18.3 LUFS');
    expect(text()).toContain('不参与训练');
    expect(text()).toContain('不会删除');
    expect(root.querySelector('audio[src="/v2/tts/files/f1/preview"]')).not.toBeNull();

    const second = root.querySelector<HTMLInputElement>('input[aria-label="排除 clip-002.wav"]')!;
    expect(second.checked).toBe(true);
    await click(second);
    expect(changed).toHaveBeenLastCalledWith([]);
    expect(text()).toContain('有效总时长 1:45');
    expect(text()).toContain('训练使用 3 段');

    const first = root.querySelector<HTMLInputElement>('input[aria-label="排除 clip-001.wav"]')!;
    await click(first);
    expect(changed).toHaveBeenLastCalledWith(['c1']);
    expect(text()).toContain('有效总时长 0:45');
    expect(text()).toContain('训练使用 2 段');
  });
});

const REFERENCE = {
  name: 'clip-001.wav',
  inputId: 'f-ref',
  previewUrl: '/v2/tts/files/f-ref/preview',
};

function checkpointFiles(prefix: string, g: number, d: number, inf: number, idx: number, prev: number): TrainingArtifact[] {
  return [
    artifact(`${prefix}-g`, `${prefix}-G.pth`, 'g', g),
    artifact(`${prefix}-d`, `${prefix}-D.pth`, 'd', d),
    artifact(`${prefix}-inf`, `${prefix}-infer.pth`, 'inference', inf),
    artifact(`${prefix}-idx`, `${prefix}.index`, 'index', idx),
    artifact(`${prefix}-prev`, `${prefix}-preview.wav`, 'preview', prev),
  ];
}

const CHECKPOINTS: TrainingCheckpoint[] = [
  {
    id: 'ck1', label: '第 1 轮', epoch: 1, previewUrl: '/v2/tts/ck1.wav',
    files: checkpointFiles('ck1', 10 * 1024 ** 2, 20 * 1024 ** 2, 5 * 1024 ** 2, 1024 ** 2, 2 * 1024 ** 2),
  },
  {
    id: 'ck2', label: '第 2 轮', epoch: 2, previewUrl: '/v2/tts/ck2.wav',
    files: checkpointFiles('ck2', 11 * 1024 ** 2, 21 * 1024 ** 2, 6 * 1024 ** 2, 2 * 1024 ** 2, 3 * 1024 ** 2),
  },
  { id: 'ck-bad', label: '第 3 轮', epoch: 3, files: [], missing: ['G 未生成'] },
];

function CheckpointHarness({
  onConfirm, onSkip,
}: {
  onConfirm: (decision: CheckpointDecision) => void;
  onSkip: () => void;
}) {
  const [selected, setSelected] = useState<string | null>(null);
  return (
    <CheckpointReview
      reference={REFERENCE}
      checkpoints={CHECKPOINTS}
      selectedId={selected}
      onSelect={setSelected}
      onConfirm={onConfirm}
      onSkip={onSkip}
    />
  );
}

describe('检查点对照', () => {
  test('同一参考音频并排试听；选择后二次确认保留与清理清单，失败不删', async () => {
    const onConfirm = vi.fn();
    const onSkip = vi.fn();
    await mount(<CheckpointHarness onConfirm={onConfirm} onSkip={onSkip} />);

    expect(text()).toContain('所有试听使用同一参考音频');
    expect(root.querySelector('audio[src="/v2/tts/files/f-ref/preview"]')).not.toBeNull();
    expect(root.querySelector('audio[aria-label="试听 第 1 轮"]')).not.toBeNull();
    expect(root.querySelector('audio[aria-label="试听 第 2 轮"]')).not.toBeNull();

    // G/D/推理权重/索引分开列；大小与原始字节也分列。
    expect(text()).toContain('推理权重');
    expect(text()).toContain('10 MB');
    expect(text()).toContain('20 MB');
    expect(text()).toContain('38 MB');
    expect(text()).toContain('39845888');

    const bad = root.querySelector<HTMLInputElement>('input[aria-label="选择检查点 第 3 轮"]')!;
    expect(bad.disabled).toBe(true);

    // 不选就是跳过：默认保留全部文件，标注未经试听挑选。
    expect(text()).toContain('没有选择检查点就是跳过对比');
    expect(text()).toContain('登记「第 2 轮」（最后一个完整检查点）');
    expect(text()).toContain('所有文件保留，不删任何文件');
    await click(button('跳过对比（保留全部文件）'));
    expect(onSkip).toHaveBeenCalledWith({
      checkpointId: 'ck2', label: '第 2 轮', reason: 'skip',
    });

    const second = root.querySelector<HTMLInputElement>('input[aria-label="选择检查点 第 2 轮"]')!;
    await click(second);
    expect(text()).toContain('已选择「第 2 轮」');

    await click(button('保留并清理…'));
    expect(text()).toContain('确认保留并清理检查点');
    expect(text()).toContain('保留清单（5 个');
    expect(text()).toContain('ck2-G.pth');
    expect(text()).toContain('清理清单（4 个');
    expect(text()).toContain('第 1 轮（4 个 · 36 MB）');
    expect(text()).toContain('ck1-G.pth');
    expect(text()).toContain('试听与片段始终保留');
    expect(text()).toContain('此操作无法恢复');
    expect(text()).toContain('未列出的文件不会被删除');

    await click(button('确认保留并清理'));
    expect(onConfirm).toHaveBeenCalledTimes(1);
    const decision = onConfirm.mock.calls[0]![0] as CheckpointDecision;
    expect(decision.checkpointId).toBe('ck2');
    expect(decision.keep.map((item) => item.name)).toEqual([
      'ck2-G.pth', 'ck2-D.pth', 'ck2-infer.pth', 'ck2.index', 'ck2-preview.wav',
    ]);
    expect(decision.remove.map((item) => item.name)).toEqual([
      'ck1-G.pth', 'ck1-D.pth', 'ck1-infer.pth', 'ck1.index',
    ]);
    expect(decision.remove.some((item) => item.name.includes('preview'))).toBe(false);
    expect(decision.keepBytes).toBe(43 * 1024 ** 2);
    expect(decision.removeBytes).toBe(36 * 1024 ** 2);
    expect(decision.cleanupGroups).toHaveLength(1);
    expect(decision.cleanupGroups[0]!.label).toBe('第 1 轮');
    expect(decision.cleanupGroups[0]!.files.map((item) => item.name)).toContain('ck1-G.pth');
    expect(text()).not.toContain('确认保留并清理检查点');
  });
});

const PRETRAINED: TtsPretrained[] = [
  {
    id: 'h40', label: 'HiFi-GAN 40k', sample_rate: 40000, architecture: 'HiFi-GAN',
    g_present: true, d_present: true, directory: 'E:/TTS/pretrained/hifi40',
    files: { g: 'G_40k.pth', d: 'D_40k.pth' },
  },
  {
    id: 'h48', label: 'HiFi-GAN 48k', sample_rate: 48000, architecture: 'HiFi-GAN',
    g_present: true, d_present: true, directory: 'E:/TTS/pretrained/hifi48',
  },
  {
    id: 'r32', label: 'RefineGAN 32k', sample_rate: 32000, architecture: 'RefineGAN',
    g_present: true, d_present: false, directory: 'E:/TTS/pretrained/refine32',
    files: { g: 'G_refine32.pth', d: 'D_refine32.pth' },
  },
  {
    id: 'h32', label: 'HiFi-GAN 32k', sample_rate: 32000, architecture: 'HiFi-GAN',
    g_present: true, d_present: true, directory: 'E:/TTS/pretrained/hifi32',
  },
];

function PretrainedHarness({ onChange }: { onChange: (value: TrainingPretrainedValue) => void }) {
  const [value, setValue] = useState<TrainingPretrainedValue>({
    sampleRate: 40000, architecture: 'HiFi-GAN', pretrainedId: '',
  });
  return (
    <TrainingPretrainedField
      pretrained={PRETRAINED}
      value={value}
      onChange={(next) => {
        setValue(next);
        onChange(next);
      }}
    />
  );
}

describe('预训练底模', () => {
  test('按 rate/architecture 筛选完整 G/D；缺项给出文件名与目录，不联网下载', async () => {
    const changed = vi.fn();
    await mount(<PretrainedHarness onChange={changed} />);

    expect(text()).toContain('只列当前采样率与架构下 G/D 完整的配对');
    await click(root.querySelector('button[aria-label="预训练底模"]')!);
    let labels = Array.from(root.querySelectorAll('[role="option"]')).map((item) => item.textContent ?? '');
    expect(labels.some((label) => label.includes('HiFi-GAN 40k'))).toBe(true);
    expect(labels.some((label) => label.includes('HiFi-GAN 48k'))).toBe(false);
    expect(labels.some((label) => label.includes('RefineGAN'))).toBe(false);

    await chooseOption('预训练底模', '从零训练（不使用底模）');
    expect(changed).toHaveBeenLastCalledWith({
      sampleRate: 40000, architecture: 'HiFi-GAN', pretrainedId: 'none',
    });

    await chooseOption('架构', 'RefineGAN');
    await chooseOption('采样率', '32000 Hz');
    expect(text()).toContain('RefineGAN 32k');
    expect(text()).toContain('缺 D');
    expect(text()).toContain('E:/TTS/pretrained/refine32');
    expect(text()).toContain('D_refine32.pth');
    expect(text()).toContain('不会自动联网下载');
    expect(text()).toContain('只有「从零训练」不需要底模');

    await click(root.querySelector('button[aria-label="预训练底模"]')!);
    labels = Array.from(root.querySelectorAll('[role="option"]')).map((item) => item.textContent ?? '');
    expect(labels).toHaveLength(1);
    expect(labels[0]).toContain('从零训练');
    await chooseOption('预训练底模', '从零训练（不使用底模）');

    await chooseOption('架构', 'HiFi-GAN');
    await click(root.querySelector('button[aria-label="预训练底模"]')!);
    labels = Array.from(root.querySelectorAll('[role="option"]')).map((item) => item.textContent ?? '');
    expect(labels.some((label) => label.includes('HiFi-GAN 32k'))).toBe(true);
    expect(labels.some((label) => label.includes('HiFi-GAN 40k'))).toBe(false);
    await chooseOption('预训练底模', 'HiFi-GAN 32k');
    expect(changed).toHaveBeenLastCalledWith({
      sampleRate: 32000, architecture: 'HiFi-GAN', pretrainedId: 'h32',
    });
  });
});

describe('训练结果卡', () => {
  test('按组小计与总盘占；超过暂存上限只登记元数据', async () => {
    const artifacts: TrainingArtifact[] = [
      artifact('g1', 'model-G.pth', 'g', 1024 ** 2),
      artifact('d1', 'model-D.pth', 'd', 2 * 1024 ** 2),
      artifact('d2', 'model-D-big.pth', 'd', 120 * 1024 ** 2, { metadataOnly: true }),
      artifact('i1', 'infer.pth', 'inference', 3 * 1024 ** 2),
      artifact('x1', 'model.index', 'index', 4 * 1024 ** 2),
      artifact('p1', 'preview.wav', 'preview', 5 * 1024 ** 2),
    ];
    await mount(<TrainingResultsCard artifacts={artifacts} diskFreeBytes={8 * 1024 ** 3} />);

    expect(text()).toContain('共 6 个文件 · 产物 135 MB');
    expect(text()).toContain('生成器 G');
    expect(text()).toContain('1 个 · 1.0 MB');
    expect(text()).toContain('判别器 D');
    expect(text()).toContain('2 个 · 122 MB');
    expect(text()).toContain('推理权重');
    expect(text()).toContain('3.0 MB');
    expect(text()).toContain('索引');
    expect(text()).toContain('4.0 MB');
    expect(text()).toContain('试听');
    expect(text()).toContain('5.0 MB');
    expect(text()).toContain('总盘占 135 MB');
    expect(text()).toContain('磁盘剩余 8.0 GB');
    expect(text()).toContain('仅登记元数据');
    expect(text()).toContain('超过服务端单文件暂存上限（100 MB）');
    expect(text()).toContain('只登记 Windows 元数据');
    expect(text()).toContain('不会因此判训练失败');
  });
});
