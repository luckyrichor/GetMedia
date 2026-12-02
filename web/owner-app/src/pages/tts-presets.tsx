import { useState } from 'preact/hooks';
import type { TtsGoal, TtsPreset } from '../api';
import { Select } from '../select';
import { GOAL_LABEL, PRESET_LABEL, type TtsDraft } from './tts-shared';

const STORAGE_KEY = 'getmedia.tts.parameter-plans.v1';
type Plan = {
  name: string;
  goal: TtsGoal;
  preset: TtsPreset;
  values: TtsDraft['values'];
};

function readPlans(): Plan[] {
  try {
    const data: unknown = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? '[]');
    return Array.isArray(data) ? data.filter((p) => p && typeof p.name === 'string' &&
      Object.hasOwn(GOAL_LABEL, p.goal) && Object.hasOwn(PRESET_LABEL, p.preset) &&
      p.values && typeof p.values === 'object' && !Array.isArray(p.values)) : [];
  } catch {
    return [];
  }
}

export function TtsParameterPlans({ draft, apply }: {
  draft: TtsDraft;
  apply: (plan: Plan) => void;
}) {
  const [plans, setPlans] = useState(readPlans);
  const [name, setName] = useState('');
  const [feedback, setFeedback] = useState('');
  const available = plans.filter((plan) => plan.goal === draft.goal);

  function save() {
    const title = name.trim();
    if (!title) return;
    if (available.some((plan) => plan.name === title)) {
      setFeedback('当前目标已有同名方案，请换一个名称。');
      return;
    }
    const next = [...plans, { name: title, goal: draft.goal, preset: draft.preset, values: draft.values }];
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
    } catch {
      setFeedback('浏览器无法保存此方案。');
      return;
    }
    setPlans(next);
    setName('');
    setFeedback('方案已保存在当前浏览器。');
  }

  return (
    <details>
      <summary>参数方案</summary>
      {available.length > 0 && (
        <label class="field">
          <span>选择已保存的方案</span>
          <Select
            ariaLabel="选择已保存的方案"
            value=""
            placeholder="选择方案"
            options={available.map((plan) => ({ value: plan.name, label: plan.name }))}
            onChange={(value) => {
              const selected = available.find((plan) => plan.name === value);
              if (selected) apply(selected);
            }}
          />
        </label>
      )}
      <div class="field">
        <label>方案名称
          <input type="text" value={name} maxLength={64}
                 onInput={(event) => setName(event.currentTarget.value)} />
        </label>
        <button type="button" class="btn btn-ghost small" disabled={!name.trim()} onClick={save}>保存当前参数</button>
      </div>
      {feedback && <p class="small muted" role="status">{feedback}</p>}
    </details>
  );
}
