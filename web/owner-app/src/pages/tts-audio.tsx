import { useState } from 'preact/hooks';
import { isApiError, messageFor } from '@shared/errors';
import { type TtsFile, ownerApi, ttsFilePreviewUrl } from '../api';

const ROLE_NAMES: Record<string, string> = {
  'vocals.wav': '人声', 'instrumental.wav': '伴奏',
  'converted.wav': '转换后的人声', 'mix.wav': '成品',
};

export function audioLabel(name: string): string {
  const lower = name.toLowerCase();
  const numbered = /^(audio|vocals|instrumental|clip|preview|silence|short)-(\d+)\.wav$/.exec(lower);
  if (!numbered) return ROLE_NAMES[lower] ?? name;
  const labels: Record<string, string> = { audio: '音轨', vocals: '人声', instrumental: '伴奏',
    clip: '片段', preview: '试听', silence: '已排除的静音片段', short: '已排除的短片段' };
  return `${labels[numbered[1] ?? "audio"]} ${Number(numbered[2])}`;
}

export function TtsAudio({ file, online, onChanged }: {
  file: TtsFile;
  online: boolean;
  onChanged: () => Promise<unknown>;
}) {
  const [preparing, setPreparing] = useState(false);
  const [error, setError] = useState('');

  async function prepare() {
    setPreparing(true);
    setError('');
    try {
      await ownerApi.ttsRestore(file.id);
      await onChanged();
    } catch (e) {
      setError(isApiError(e) ? messageFor(e) : '无法准备试听，请重试。');
      setPreparing(false);
    }
  }

  if (!file.ready) return null;
  if (file.staged) {
    return <audio class="tts-file-audio" controls preload="none" src={ttsFilePreviewUrl(file.id)}
                  aria-label={`试听 ${audioLabel(file.name)}`} />;
  }
  const waiting = preparing && !file.transfer_error;
  return (
    <span>
      <button type="button" class="text-btn small" disabled={waiting || !online} onClick={() => void prepare()}>
        {waiting ? '等待试听…' : '准备试听'}
      </button>
      {error && <small class="field-err" role="alert">{error}</small>}
    </span>
  );
}
