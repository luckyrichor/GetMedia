import { useEffect, useRef, useState } from 'preact/hooks';
import { isApiError, messageFor } from '@shared/errors';
import { type TtsFile, ownerApi, ttsFilePreviewUrl } from '../api';
import { ttsErrorText } from './tts-shared';

const ROLE_NAMES: Record<string, string> = {
  'vocals.wav': '人声', 'instrumental.wav': '伴奏',
  'converted.wav': '转换后的人声', 'mix.wav': '成品',
};

/** 历史分离产物常写成 `source_(Vocals)_UVR-MDX-NET-Voc_FT.wav`，只露友好主名。 */
const STEM_MARKERS: Array<[RegExp, string]> = [
  [/\(vocals?\)/i, '人声'],
  [/\(instrumental\)/i, '伴奏'],
  [/\(backing[_ ]?vocals?\)/i, '和声'],
];

export function audioLabel(name: string): string {
  const lower = name.toLowerCase();
  for (const [pattern, label] of STEM_MARKERS) {
    if (pattern.test(name)) return label;
  }
  const numbered = /^(audio|vocals|instrumental|clip|preview|silence|short)-(\d+)\.wav$/.exec(lower);
  if (!numbered) return ROLE_NAMES[lower] ?? name;
  const labels: Record<string, string> = { audio: '音轨', vocals: '人声', instrumental: '伴奏',
    clip: '片段', preview: '试听', silence: '已排除的静音片段', short: '已排除的短片段' };
  return `${labels[numbered[1] ?? "audio"]} ${Number(numbered[2])}`;
}

/** 行内试听：点图标再展开播放器，不在列表里常驻一排 audio 控件。 */
export function useFilePreview(file: TtsFile, online: boolean, onChanged: () => Promise<unknown>) {
  const [open, setOpen] = useState(false);
  const [preparing, setPreparing] = useState(false);
  const [error, setError] = useState('');
  /** 同一个文件只发一次恢复请求：收起再展开不会重复排队。 */
  const requested = useRef(false);

  // 已缓存或已经拿到传输错误时，旧的「正在准备」必须退场，别盖住结果。
  useEffect(() => {
    if (file.staged || file.transfer_error) setPreparing(false);
  }, [file.staged, file.transfer_error]);

  useEffect(() => {
    requested.current = false;
    setPreparing(false);
    setError('');
  }, [file.id]);

  async function prepare() {
    if (file.staged || !file.ready || !online || requested.current) return;
    requested.current = true;
    setPreparing(true);
    setError('');
    try {
      await ownerApi.ttsRestore(file.id);
      await onChanged();
    } catch (e) {
      requested.current = false;
      setError(isApiError(e) ? messageFor(e) : '无法准备试听，请重试。');
      setPreparing(false);
    }
  }

  function toggle() {
    const next = !open;
    setOpen(next);
    if (next) void prepare();
  }

  return {
    open,
    toggle,
    preparing,
    error,
    // 已经缓存在服务器上的文件不依赖 Worker 在线，仍可直接播放。
    canPlay: file.ready && (file.staged || online),
  };
}

export function PreviewButton({ open, preparing, disabled, onToggle }: {
  open: boolean;
  preparing: boolean;
  disabled: boolean;
  onToggle: () => void;
}) {
  const label = preparing ? '正在准备试听' : open ? '收起试听' : '试听';
  return (
    <span class="tts-tip">
      <button
        type="button"
        class="tts-icon-btn"
        aria-label={label}
        aria-expanded={open}
        disabled={disabled}
        onClick={onToggle}
      >
        <span class={preparing ? 'tts-spin' : undefined} aria-hidden="true">
          {preparing ? (
            <svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor"
                 stroke-width="1.8" stroke-linecap="round">
              <path d="M12 3a9 9 0 1 0 9 9" />
            </svg>
          ) : (
            <svg viewBox="0 0 24 24" width="17" height="17" fill="currentColor">
              {open ? <path d="M7 5h10v14H7z" /> : <path d="M8 5v14l11-7z" />}
            </svg>
          )}
        </span>
      </button>
      <span class="tts-tip-bubble" role="tooltip">{label}</span>
    </span>
  );
}

export function PreviewBody({ file, open, preparing, error }: {
  file: TtsFile;
  open: boolean;
  preparing: boolean;
  error: string;
}) {
  if (!open) return null;
  if (file.staged) {
    return (
      <div class="tts-preview-inline">
        <audio
          class="tts-file-audio"
          controls
          preload="none"
          src={ttsFilePreviewUrl(file.id)}
          aria-label={`试听 ${audioLabel(file.name)}`}
        />
      </div>
    );
  }
  if (file.transfer_error) {
    return (
      <div class="tts-preview-inline tts-preview-note tts-feedback-bad" role="alert" title={file.transfer_error}>
        {ttsErrorText(file.transfer_error)}
      </div>
    );
  }
  if (preparing) {
    return <div class="tts-preview-inline tts-preview-note" role="status">正在准备试听，工作机需要先把文件传上来…</div>;
  }
  if (error) {
    return <div class="tts-preview-inline tts-preview-note tts-feedback-bad" role="alert">{error}</div>;
  }
  return <div class="tts-preview-inline tts-preview-note">暂无可播放的试听文件。</div>;
}

/** Run 卡与数据质检仍直接展示播放器；项目文件行改用上面的行内试听。 */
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
      <span class="tts-tip tts-tip-inline">
        <button type="button" class="text-btn small" disabled={waiting || !online} onClick={() => void prepare()}>
          {waiting ? '等待试听…' : '准备试听'}
        </button>
        <span class="tts-tip-bubble" role="tooltip">试听</span>
      </span>
      {error && <small class="field-err" role="alert">{error}</small>}
    </span>
  );
}
