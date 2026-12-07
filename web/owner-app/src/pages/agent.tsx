/** 5d：提取 Agent。
 *
 * 能做的：看模型是否生效、今天用了几次、开会话、发消息、看本轮回复与这一轮的动作。
 * 模型有两条路：**服务端密钥**（管理员不限次，完整版按每日上限）和**用户自己的密钥**
 * （自己付费，不计次）。服务端没配密钥时，用户可以在这一页填自己的，填完就能直接聊。
 *
 * 这里故意**不做**的：
 * - 领取动作（`/v2/agent/actions/{id}/claim`）是"谁来干活"的约定——由手机端领取并回报结果，
 *   网页领取只会把状态推到 running 然后没人执行，所以只读展示。
 * - 偏好记忆：这一版整块撤掉了（`ownerApi` 里的函数与接口都保留，以后要恢复不用重写）。
 *
 * 布局（桌面 ≥1100px）：标题行 + 一条引擎条 + 两栏（会话 / 聊天）。两栏各自内部滚动，
 * 高度由视口算出来，页面本身不再整页长滚动；窄屏把会话栏收进标题旁的「展开会话」抽屉。
 */
import type { ComponentChildren } from 'preact';
import { useEffect, useLayoutEffect, useRef, useState } from 'preact/hooks';
import { messageFor } from '@shared/errors';
import {
  openAgentStream, ownerApi, type AgentBrowserAction, type AgentConfirmation, type AgentDecision, type AgentKey,
  type AgentMode, type AgentStatus, type Conversation, type ConversationDetail,
} from '../api';
import { ACTION } from '../labels';
import { AgentConfirmationCard, AgentQuestion, AgentStep, AgentText, readAgentStream } from './agent-flow';
import { Select } from '../select';
import { ConfirmDialog, ErrorBox, Loading, Modal, fmtTime, relTime, useToast } from '../ui';

const providerLabel = (status: AgentStatus | null, id: string) =>
  status?.providers.find((p) => p.id === id)?.label ?? id;

/** 模型名的展示口径：页面写**官方名称**，提交给接口的仍是 API 模型名。
 *
 *  服务端只回 id（`GETMEDIA_LLM_MODELS`），所以这里维护一张已知对照表；没登记的按 id
 *  原样显示——宁可露出 id，也不要编一个像官方名的假名字。
 */
const MODEL_NAMES: Record<string, string> = {
  'deepseek-flash': 'DeepSeek-V4.1-Flash',
  'deepseek-v4-pro': 'DeepSeek-V4-Pro',
};
const modelName = (id: string) => MODEL_NAMES[id] ?? id;

/** 空会话时给的三条示例：只挑 Agent 真做得到的事（建批量任务 / 建定时 / 查库），每条 ≤20 字。 */
const EXAMPLES = ['库里现在有多少条媒体？', '怎么给博主建批量提取任务？', '定时任务怎么建？'];

/** 动作状态色，与 `ACTION` 文案配套。 */
const actionTone = (s: string) => (s === 'done' ? ' ok' : s === 'failed' ? ' bad' : '');

/* ---------------------------------------------------------------- 图标
 * 这一页要的垃圾桶 / 加号 / 展开箭头 / 眼睛，导航那套 icons.tsx 里没有；
 * 按同一风格（24 视框、1.7 描边、currentColor）在这里内联，不引图标库。
 */
function Svg({ size = 16, children }: { size?: number; children: ComponentChildren }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
         stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"
         aria-hidden="true" focusable="false">
      {children}
    </svg>
  );
}

const IconTrash = () => (
  <Svg>
    <path d="M4.6 7.2h14.8" />
    <path d="M9.4 7.2V5.4c0-.7.6-1.3 1.3-1.3h2.6c.7 0 1.3.6 1.3 1.3v1.8" />
    <path d="M6.6 7.2l.8 11.2c0 .9.8 1.6 1.7 1.6h5.8c.9 0 1.7-.7 1.7-1.6l.8-11.2" />
    <path d="M10.4 10.6v6M13.6 10.6v6" />
  </Svg>
);
const IconPlus = () => <Svg><path d="M12 5.4v13.2M5.4 12h13.2" /></Svg>;
const IconChevron = () => <Svg size={14}><path d="m7 10 5 5 5-5" /></Svg>;
const IconEye = ({ off }: { off: boolean }) => (
  <Svg>
    <path d="M2.8 12S6 6.4 12 6.4 21.2 12 21.2 12 18 17.6 12 17.6 2.8 12 2.8 12Z" />
    <circle cx="12" cy="12" r="2.7" />
    {off ? <path d="m4.6 4.6 14.8 14.8" /> : null}
  </Svg>
);

const SESSION_KEY = "gm.agent.session";
const CONVS_WIDTH_KEY = 'gmo.agent-convs-width';
const CONVS_WIDTH_MIN = 180;
const CONVS_WIDTH_MAX = 440;
const CONVS_WIDTH_DEFAULT = 210;

function clampConvsWidth(n: number): number {
  return Math.min(CONVS_WIDTH_MAX, Math.max(CONVS_WIDTH_MIN, Math.round(n)));
}

function readConvsWidth(): number {
  try {
    const saved = Number(localStorage.getItem(CONVS_WIDTH_KEY));
    return Number.isFinite(saved) && saved > 0 ? clampConvsWidth(saved) : CONVS_WIDTH_DEFAULT;
  } catch {
    return CONVS_WIDTH_DEFAULT;
  }
}

function saveConvsWidth(n: number): void {
  try {
    localStorage.setItem(CONVS_WIDTH_KEY, String(clampConvsWidth(n)));
  } catch {
    /* 存不了就只保留在内存里。 */
  }
}

/** 会话栏分隔条：指针捕获保证拖出热区仍连续，键盘与双击走同一套限宽和持久化。 */
function ConvsResizer({ width, onWidth }: { width: number; onWidth: (n: number) => void }) {
  const drag = useRef<{ id: number; x: number; start: number } | null>(null);
  const latest = useRef(width);
  const [active, setActive] = useState(false);
  latest.current = width;

  function choose(next: number) {
    const value = clampConvsWidth(next);
    latest.current = value;
    onWidth(value);
    saveConvsWidth(value);
  }

  function finish(target: HTMLDivElement, pointerId: number) {
    if (drag.current?.id !== pointerId) return;
    drag.current = null;
    setActive(false);
    saveConvsWidth(latest.current);
    if (target.hasPointerCapture(pointerId)) target.releasePointerCapture(pointerId);
  }

  return (
    <div
      class={active ? 'agent-conv-resizer active' : 'agent-conv-resizer'}
      role="separator"
      aria-orientation="vertical"
      aria-label="调整会话列表宽度"
      aria-controls="agent-conversations"
      aria-valuemin={CONVS_WIDTH_MIN}
      aria-valuemax={CONVS_WIDTH_MAX}
      aria-valuenow={width}
      aria-valuetext={`${width} 像素`}
      tabIndex={0}
      title="拖动调整会话列表宽度；方向键微调，Home/End 到两端，双击复位"
      onPointerDown={(e) => {
        if (e.button !== 0 || drag.current) return;
        e.preventDefault();
        e.currentTarget.focus();
        drag.current = { id: e.pointerId, x: e.clientX, start: latest.current };
        e.currentTarget.setPointerCapture(e.pointerId);
        setActive(true);
      }}
      onPointerMove={(e) => {
        if (drag.current?.id !== e.pointerId) return;
        const next = clampConvsWidth(drag.current.start + e.clientX - drag.current.x);
        latest.current = next;
        onWidth(next);
      }}
      onPointerUp={(e) => finish(e.currentTarget, e.pointerId)}
      onPointerCancel={(e) => finish(e.currentTarget, e.pointerId)}
      onLostPointerCapture={(e) => {
        if (drag.current?.id !== e.pointerId) return;
        drag.current = null;
        setActive(false);
        saveConvsWidth(latest.current);
      }}
      onKeyDown={(e) => {
        if (e.key === 'ArrowLeft') { e.preventDefault(); choose(latest.current - (e.shiftKey ? 32 : 8)); }
        else if (e.key === 'ArrowRight') { e.preventDefault(); choose(latest.current + (e.shiftKey ? 32 : 8)); }
        else if (e.key === 'Home') { e.preventDefault(); choose(CONVS_WIDTH_MIN); }
        else if (e.key === 'End') { e.preventDefault(); choose(CONVS_WIDTH_MAX); }
      }}
      onDblClick={() => choose(CONVS_WIDTH_DEFAULT)}
    >
      <span class="agent-conv-resizer-handle" aria-hidden="true" />
    </div>
  );
}

const MODES = [
  { value: 'confirm_each', label: '逐项确认' },
  { value: 'autonomous', label: '自主模式' },
  { value: 'full_access', label: '完全访问' },
];

export function AgentPage() {
  const [status, setStatus] = useState<AgentStatus | null>(null);
  const [statusErr, setStatusErr] = useState('');
  const [convs, setConvs] = useState<Conversation[]>([]);
  const [curId, setCurId] = useState<string | null>(null);
  const [detail, setDetail] = useState<ConversationDetail | null>(null);
  const [detailErr, setDetailErr] = useState('');
  const [draft, setDraft] = useState('');
  const [busy, setBusy] = useState(false);
  const [pageErr, setPageErr] = useState('');
  const [mode, setMode] = useState<AgentMode>('confirm_each');
  const [pending, setPending] = useState<AgentConfirmation | null>(null);
  const [elapsedConfirmation, setElapsedConfirmation] = useState('');
  const [runId, setRunId] = useState<string | null>(null);
  const [live, setLive] = useState<{ message: string; text: string; steps: Record<string, { name: string; state: string; summary?: string; action?: AgentBrowserAction }> } | null>(null);
  const request = useRef<AbortController | null>(null);
  const selection = useRef(0);
  const initialized = useRef(false);
  const toast = useToast(4000);

  const [convsOpen, setConvsOpen] = useState(false);
  const [convsCollapsed, setConvsCollapsed] = useState(false);
  const [convsWidth, setConvsWidth] = useState(readConvsWidth);
  const [showLatest, setShowLatest] = useState(false);
  const followLatest = useRef(true);

  // 会话命名与删除
  const [rename, setRename] = useState<{ id: string; title: string } | null>(null);
  const [renameBusy, setRenameBusy] = useState(false);
  const [renameError, setRenameError] = useState('');
  const [inlineRename, setInlineRename] = useState<{ conversation: Conversation; drawer: boolean } | null>(null);
  const [inlineSaving, setInlineSaving] = useState(false);
  const inlineTitle = useRef<HTMLInputElement>(null);
  const pickTimer = useRef<number | undefined>(undefined);
  const [dropConv, setDropConv] = useState<Conversation | null>(null);

  // 密钥两弹窗：我的密钥 / 添加 API Key
  const [keysOpen, setKeysOpen] = useState(false);
  const [addOpen, setAddOpen] = useState(false);
  const [keyBusy, setKeyBusy] = useState(false);
  const [keyErr, setKeyErr] = useState('');
  const [addErr, setAddErr] = useState('');
  const [dropKey, setDropKey] = useState<AgentKey | null>(null);
  const [manualFor, setManualFor] = useState<number | null>(null);
  const [manualText, setManualText] = useState('');
  const [form, setForm] = useState({ provider: 'openai', base_url: 'https://api.openai.com/v1',
                                     api_key: '', label: '', models: '' });
  const [showKey, setShowKey] = useState(false);

  // 管理员改「完整版每日上限」
  const [capOpen, setCapOpen] = useState(false);
  const [capDraft, setCapDraft] = useState('');
  const [capErr, setCapErr] = useState('');

  const msgs = useRef<HTMLDivElement | null>(null);
  const box = useRef<HTMLTextAreaElement | null>(null);
  const pop = useRef<HTMLDivElement | null>(null);

  async function loadStatus() {
    try {
      const st = await ownerApi.agentStatus();
      setStatus(st);
      setCapDraft(String(st.daily_cap));
      setStatusErr('');
    } catch (e) {
      setStatusErr(messageFor(e));
    }
  }

  async function loadConvs() {
    try {
      setConvs(await ownerApi.conversations());
    } catch (e) {
      setPageErr(messageFor(e));
    }
  }

  async function open(id: string, streaming = status?.streaming) {
    initialized.current = true;
    const version = ++selection.current;
    if (curId !== id) {
      setCurId(id);
      setDetail(null);
      setPending(null);
      setRunId(null);
    }
    setDetailErr('');
    setConvsOpen(false);
    try {
      const next = await (streaming ? ownerApi.agentSession(id) : ownerApi.conversation(id));
      if (version !== selection.current) return;
      setDetail(next);
      if (streaming) {
        try { sessionStorage.setItem(SESSION_KEY, id); } catch { /* Browsers can disable storage. */ }
      }
      setMode(next.mode ?? 'confirm_each');
      setPending(next.pending_confirmation ?? null);
      setRunId(next.active_run ?? null);
    } catch (e) {
      if (version === selection.current) setDetailErr(messageFor(e));
    }
  }

  useEffect(() => {
    void loadStatus();
    void loadConvs();
  }, []);

  useEffect(() => {
    if (status?.streaming && convs.length && !initialized.current && !curId) {
      initialized.current = true;
      let saved: string | null = null;
      try { saved = sessionStorage.getItem(SESSION_KEY); } catch { /* Use the most recent conversation. */ }
      const first = convs.find((conversation) => conversation.id === saved) ?? convs[0];
      if (first) void open(first.id, true);
    }
  }, [status?.streaming, convs, curId]);

  useEffect(() => () => request.current?.abort(), []);

  useEffect(() => {
    if (!pending) return;
    const until = Math.max(0, pending.expires_at * 1000 - Date.now());
    const timer = window.setTimeout(() => setElapsedConfirmation(pending.confirmation_id), until);
    return () => window.clearTimeout(timer);
  }, [pending]);

  function jumpToLatest() {
    const el = msgs.current;
    followLatest.current = true;
    setShowLatest(false);
    if (el) el.scrollTop = el.scrollHeight;
  }

  function trackScroll() {
    const el = msgs.current;
    if (!el) return;
    const atBottom = el.scrollHeight - el.clientHeight - el.scrollTop <= 32;
    followLatest.current = atBottom;
    setShowLatest(!atBottom);
  }

  useLayoutEffect(jumpToLatest, [curId]);

  useLayoutEffect(() => {
    if (followLatest.current && msgs.current) msgs.current.scrollTop = msgs.current.scrollHeight;
  }, [detail?.messages.length, live, pending, draft]);

  useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    el.style.height = 'auto';
    if (el.scrollHeight > 0) el.style.height = `${el.scrollHeight + 2}px`;
  }, [draft]);

  // 点击时才关闭抽屉，让标题输入框先收到 blur 并保存。
  useEffect(() => {
    if (!convsOpen) return;
    const onOutsideClick = (e: MouseEvent) => {
      if (!pop.current?.contains(e.target as Node)) {
        if (inlineTitle.current && pop.current?.contains(inlineTitle.current)) inlineTitle.current.blur();
        setConvsOpen(false);
      }
    };
    document.addEventListener('click', onOutsideClick);
    return () => document.removeEventListener('click', onOutsideClick);
  }, [convsOpen]);

  useLayoutEffect(() => {
    inlineTitle.current?.focus();
    inlineTitle.current?.select();
  }, [inlineRename]);

  useEffect(() => () => window.clearTimeout(pickTimer.current), [convsOpen, convsCollapsed]);

  /** 在光标处插一个换行。
   *
   *  **不能指望浏览器的默认行为**：⌘ / Ctrl + 回车在 Chromium 里压根不会往 textarea
   *  里插换行（macOS 上 Cmd 是系统修饰键，组合键被吞掉），所以这里自己插——改值，
   *  等重渲染把 value 设回来之后，再把光标放回插入点后面。
   */
  function newline() {
    const el = box.current;
    if (!el) return;
    const start = el.selectionStart ?? el.value.length;
    const end = el.selectionEnd ?? start;
    setDraft(el.value.slice(0, start) + '\n' + el.value.slice(end));
    requestAnimationFrame(() => {
      el.selectionStart = el.selectionEnd = start + 1;
    });
  }

  async function stream(path: string, body: Record<string, unknown>, message = '', session = curId) {
    if (busy) return;
    setBusy(true);
    setPageErr('');
    setLive({ message, text: '', steps: {} });
    const controller = new AbortController();
    request.current = controller;
    let target = session;
    function step(id: string, value: { name: string; state: string; summary?: string; action?: AgentBrowserAction }) {
      setLive((current) => current && { ...current, steps: { ...current.steps, [id]: value } });
    }
    try {
      const response = await openAgentStream(path, body, controller.signal);
      if (message) setDraft('');
      setPending(null);
      await readAgentStream(response, ({ event, data }) => {
        switch (event) {
          case 'message_start':
            target = data.session_id;
            setRunId(data.run_id);
            break;
          case 'content_block_delta':
            if (data.delta.type === 'text_delta') {
              setLive((current) => current && { ...current, text: current.text + (data.delta.text ?? '') });
            }
            break;
          case 'tool_start':
            step(data.call_id, { name: data.tool, state: '执行中' });
            break;
          case 'tool_end':
            step(data.call_id, { name: data.tool, state: data.ok ? '完成' : '未执行或失败', summary: data.summary, action: data.browser_action });
            break;
          case 'confirmation_required':
            setPending(data);
            break;
          case 'job_progress':
            step(String(data.job_id), { name: `任务 ${data.job_id}`, state: data.state ?? '已提交',
              summary: typeof data.progress === 'number' ? `进度 ${data.progress}%` : undefined });
            break;
          case 'error':
            setPageErr(data.message);
            break;
        }
      });
    } catch (e) {
      if (!controller.signal.aborted) setPageErr(messageFor(e));
    } finally {
      if (target) await open(target, true);
      setLive(null);
      await Promise.all([loadConvs(), loadStatus()]);
      if (request.current === controller) request.current = null;
      setBusy(false);
    }
  }

  async function send(value = draft) {
    const message = value.trim();
    if (!message || busy) return;
    if (status?.streaming) {
      if (pending && pending.expires_at * 1000 > Date.now()) return;
      await stream('/v2/agent/chat', { message, session_id: curId }, message);
      return;
    }
    setBusy(true);
    setPageErr('');
    try {
      const out = await ownerApi.chat(message, curId);
      setDraft('');
      await loadConvs();
      await open(out.conversation_id);
      await loadStatus();
    } catch (e) {
      setPageErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  async function changeMode(value: AgentMode) {
    setPageErr('');
    if (curId) {
      try {
        setMode((await ownerApi.agentMode(curId, value)).mode);
      } catch (e) {
        setPageErr(messageFor(e));
      }
      return;
    }
    setBusy(true);
    try {
      const created = await ownerApi.newConversation('');
      await ownerApi.agentMode(created.id, value);
      await open(created.id, true);
      await loadConvs();
    } catch (e) {
      setPageErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  async function stop() {
    if (!runId) return;
    try {
      await ownerApi.agentAbort(runId);
      if (request.current) request.current.abort();
      else if (curId) await open(curId, true);
    } catch (e) {
      setPageErr(messageFor(e));
    }
  }

  function confirm(decision: AgentDecision, reason = '') {
    if (!pending) return;
    void stream(`/v2/agent/confirmations/${encodeURIComponent(pending.confirmation_id)}`, { decision, reason });
  }

  async function newConv() {
    window.clearTimeout(pickTimer.current);
    setBusy(true);
    setPageErr('');
    setConvsOpen(false);
    try {
      const c = await ownerApi.newConversation('');
      await loadConvs();
      await open(c.id);
    } catch (e) {
      setPageErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  function startRename(conversation: Conversation) {
    window.clearTimeout(pickTimer.current);
    setRenameError('');
    setRename({ id: conversation.id, title: conversation.title });
  }

  function pickConversation(id: string, clicks: number) {
    window.clearTimeout(pickTimer.current);
    if (clicks === 0) void open(id);
    if (clicks === 1) pickTimer.current = window.setTimeout(() => void open(id), 350);
  }

  async function updateTitle(id: string, title: string) {
    const saved = await ownerApi.renameConversation(id, title);
    setConvs((current) => current.map((item) => item.id === saved.id ? { ...item, title: saved.title } : item));
    setDetail((current) => current?.id === saved.id ? { ...current, title: saved.title } : current);
  }

  async function saveInlineTitle(conversation: Conversation, value: string) {
    setInlineRename(null);
    const title = value.trim();
    if (!title || title === conversation.title) return;
    setInlineSaving(true);
    try {
      await updateTitle(conversation.id, title);
    } catch (e) {
      toast.show(`重命名失败：${messageFor(e)}`, 'warn');
    } finally {
      setInlineSaving(false);
    }
  }

  async function saveTitle() {
    if (!rename || !rename.title.trim() || renameBusy) return;
    setRenameBusy(true);
    setRenameError('');
    try {
      await updateTitle(rename.id, rename.title.trim());
      setRename(null);
    } catch (e) {
      setRenameError(messageFor(e));
    } finally {
      setRenameBusy(false);
    }
  }

  async function confirmDropConv(c: Conversation) {
    setBusy(true);
    setPageErr('');
    try {
      await ownerApi.dropConversation(c.id);
      if (curId === c.id) {
        setCurId(null);
        setDetail(null);
      }
      setDropConv(null);
      await loadConvs();
      toast.show('会话已删除');
    } catch (e) {
      setPageErr(messageFor(e));
      setDropConv(null);
    } finally {
      setBusy(false);
    }
  }

  // ---------- 密钥与模型 ----------
  function pickProvider(id: string) {
    const preset = status?.providers.find((p) => p.id === id);
    setForm((f) => ({ ...f, provider: id, base_url: preset?.base_url ?? f.base_url }));
  }

  async function submitKey() {
    setKeyBusy(true);
    setAddErr('');
    try {
      const models = form.models.split(/[,，\s]+/).map((m) => m.trim()).filter(Boolean);
      const out = await ownerApi.agentAddKey({
        provider: form.provider, base_url: form.base_url.trim(), api_key: form.api_key.trim(),
        label: form.label.trim(), models,
      });
      setForm((f) => ({ ...f, api_key: '', label: '', models: '' }));
      setShowKey(false);
      setAddOpen(false);
      await loadStatus();
      toast.show(out.warning
        ? `密钥已保存，但没能自动拿到模型列表：${out.warning}`
        : `已保存「${providerLabel(status, out.key.provider)}」的密钥`);
    } catch (e) {
      setAddErr(messageFor(e));
    } finally {
      setKeyBusy(false);
    }
  }

  /** 选一把自己的密钥：模型用它列表里的第一个。弹窗不关，就地变成「使用中」。 */
  async function useKey(k: AgentKey) {
    setKeyBusy(true);
    setKeyErr('');
    try {
      await ownerApi.agentChooseModel({ source: 'own', key_id: k.id, model: k.models[0] ?? '' });
      await loadStatus();
      toast.show(`已切到「${k.label || providerLabel(status, k.provider)}」`);
    } catch (e) {
      setKeyErr(messageFor(e));
    } finally {
      setKeyBusy(false);
    }
  }

  /** 切回服务器默认密钥：模型先落到服务端列表的第一个。 */
  async function useServer() {
    setKeyBusy(true);
    setKeyErr('');
    try {
      await ownerApi.agentChooseModel({ source: 'server', model: status?.models[0] ?? '' });
      await loadStatus();
      toast.show('已切到服务器默认密钥');
    } catch (e) {
      setKeyErr(messageFor(e));
    } finally {
      setKeyBusy(false);
    }
  }

  async function confirmDropKey(k: AgentKey) {
    setKeyBusy(true);
    setKeyErr('');
    try {
      await ownerApi.agentDeleteKey(k.id);
      setDropKey(null);
      setManualFor(null);
      await loadStatus();
      toast.show('密钥已删除');
    } catch (e) {
      setKeyErr(messageFor(e));
      setDropKey(null);
    } finally {
      setKeyBusy(false);
    }
  }

  async function refreshModels(k: AgentKey) {
    setKeyBusy(true);
    setKeyErr('');
    try {
      const out = await ownerApi.agentRefreshModels(k.id);
      await loadStatus();
      toast.show(`拉到 ${out.models.length} 个模型`);
    } catch (e) {
      setKeyErr(messageFor(e));
    } finally {
      setKeyBusy(false);
    }
  }

  async function saveManualModels(k: AgentKey) {
    const models = manualText.split(/[,，\s]+/).map((m) => m.trim()).filter(Boolean);
    if (models.length === 0) {
      setKeyErr('至少填一个模型名');
      return;
    }
    setKeyBusy(true);
    setKeyErr('');
    try {
      await ownerApi.agentSaveModels(k.id, models);
      setManualFor(null);
      setManualText('');
      await loadStatus();
    } catch (e) {
      setKeyErr(messageFor(e));
    } finally {
      setKeyBusy(false);
    }
  }

  async function chooseModel(sel: { source: 'server' | 'own'; key_id?: number | null; model: string }) {
    setBusy(true);
    setPageErr('');
    try {
      await ownerApi.agentChooseModel(sel);
      await loadStatus();
    } catch (e) {
      setPageErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  async function saveCap() {
    const n = Number(capDraft);
    if (!capDraft.trim() || !Number.isFinite(n) || n < 0 || !Number.isInteger(n)) {
      setCapErr('请填一个不小于 0 的整数');
      return;
    }
    setBusy(true);
    setCapErr('');
    try {
      await ownerApi.setLimits({ llm_daily_cap: n });
      await loadStatus();
      setCapOpen(false);
      toast.show('完整版每日上限已保存');
    } catch (e) {
      setCapErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  // ---------- 派生值 ----------
  const currentKey = status && status.selection.source === 'own'
    ? status.keys.find((k) => k.id === status.selection.key_id) ?? null
    : null;
  const usingServer = !currentKey;
  const keyLabel = !status
    ? '—'
    : currentKey
      ? (currentKey.label || `${providerLabel(status, currentKey.provider)} · ${currentKey.key_hint}`)
      : '服务器默认';
  // 模型清单跟着当前密钥走：用自己的密钥就列它支持的，否则列服务端的
  const models = currentKey ? currentKey.models : (status?.models ?? []);
  const modelOptions = models.map((m) => ({ value: m, label: modelName(m) }));
  const noModels = modelOptions.length === 0;

  /** 标题行右侧的额度说法。
   *
   *  **管理员看的是参数本身，不是自己的用量**：他本来就不限次，说「今日用了几次」
   *  只会让人以为有额度。所以管理员这一格显示「完整版每日 50 次」——那 50 就是
   *  `llm_daily_cap`，是**给完整版账号**用的上限，旁边「修改」改的也是它。
   *
   *  普通账号才显示自己的额度：完整版「今日 12 / 50」，用自有密钥「不计次」
   *  （服务端走自有密钥时压根不记账）。
   */
  const quota = status?.limit;
  const isAdmin = !!status?.can_edit_cap;
  const quotaText = !status
    ? ''
    : isAdmin
      ? `完整版每日 ${status.daily_cap} 次`
      : quota?.reason === 'own_key'
        ? '自有密钥 · 不计次'
        : `今日 ${quota?.used ?? 0} / ${quota?.cap ?? status.daily_cap}`;
  const quotaHint = !status
    ? ''
    : isAdmin
      ? '这是完整版账号用服务端密钥时的每日上限，点「修改」可改；管理员自己不限次'
      : quota?.reason === 'own_key'
        ? '用的是你自己的密钥，不计次'
        : `完整版账号每天 ${quota?.cap ?? status.daily_cap} 次，今天已用 ${quota?.used ?? 0} 次`;

  const messages = detail?.messages ?? [];
  const lastUser = [...messages].reverse().find((m) => m.role === 'user')?.id ?? 0;
  const confirmation = pending ?? detail?.expired_confirmation;
  const waiting = Boolean(pending && pending.confirmation_id !== elapsedConfirmation &&
    pending.expires_at > Date.now() / 1000);
  const actsById = new Map((detail?.actions ?? []).map((a) => [a.id, a]));
  const referenced = new Set(messages.map((m) => m.meta?.action_id).filter(Boolean));
  const orphans = (detail?.actions ?? []).filter((a) => !referenced.has(a.id));
  const lastAssistant = [...messages].reverse().find((m) => m.role === 'assistant')?.id;
  /** 一条回复下面挂哪些动作：自己那条 action_id 的，加上没人认领的（老数据）挂最后一条回复上。 */
  const actionsFor = (id: number, actionId?: string) => {
    const out = [];
    const hit = actionId ? actsById.get(actionId) : undefined;
    if (hit) out.push(hit);
    if (id === lastAssistant) out.push(...orphans);
    return out;
  };

  /** 会话列表：左栏和窄屏抽屉共用同一份，避免两处各写一遍。 */
  const convList = (drawer: boolean) => (
    <>
      <div class="agent-conv-head">
        <strong>会话</strong>
        <button type="button" class="btn btn-ghost small" disabled={busy} onClick={() => void newConv()}>
          新建
        </button>
      </div>
      <div class="agent-conv-list">
        {convs.length === 0 ? (
          <div class="agent-conv-empty">
            <p class="small muted">还没有会话</p>
            <button type="button" class="btn small" disabled={busy} onClick={() => void newConv()}>
              新建
            </button>
          </div>
        ) : convs.map((c) => (
          <div key={c.id} class={curId === c.id ? 'agent-conv-item on' : 'agent-conv-item'}>
            {inlineRename?.conversation.id === c.id && inlineRename.drawer === drawer ? (
              <input ref={inlineTitle} class="agent-conv-title-input" type="text" aria-label="编辑会话标题"
                     defaultValue={inlineRename.conversation.title} maxLength={80}
                     onBlur={(e) => void saveInlineTitle(inlineRename.conversation, e.currentTarget.value)}
                     onKeyDown={(e) => {
                       if (e.isComposing) return;
                       if (e.key === 'Enter') e.currentTarget.blur();
                       if (e.key === 'Escape') {
                         e.currentTarget.value = inlineRename.conversation.title;
                         e.currentTarget.blur();
                       }
                     }} />
            ) : (
              <button type="button" class="agent-conv-main" disabled={busy}
                      onClick={(e) => pickConversation(c.id, e.detail)}
                      onDblClick={() => {
                        window.clearTimeout(pickTimer.current);
                        if (!inlineSaving) setInlineRename({ conversation: c, drawer });
                      }}>
                <span class="agent-conv-title" title={c.title || undefined}>{c.title || '未命名'}</span>
              </button>
            )}
            <button type="button" class="agent-conv-del agent-conv-rename" disabled={busy}
                    aria-label={`重命名会话「${c.title || '未命名'}」`}
                    title="重命名会话" onClick={() => startRename(c)}>
              <span aria-hidden="true">✎</span>
            </button>
            <button type="button" class="agent-conv-del" disabled={busy}
                    aria-label={`删除会话「${c.title || '未命名'}」`}
                    title="删除会话"
                    onClick={() => { window.clearTimeout(pickTimer.current); setDropConv(c); }}>
              <IconTrash />
            </button>
          </div>
        ))}
      </div>
    </>
  );

  return (
    <div class="agent-page">
      <div class="agent-head">
        <div class="agent-head-main">
          <h1>Agent</h1>
          {status && (
            <span class="tag agent-engine-tag">{status.engine === 'model' ? '模型' : '规则'}</span>
          )}
        </div>
        {status && (
          <div class="agent-head-right">
            <span class="agent-cap" title={quotaHint}>{quotaText}</span>
            {status.can_edit_cap && (
              <button type="button" class="text-btn agent-cap-edit"
                      title="完整版账号用服务端密钥时的每日上限"
                      onClick={() => { setCapDraft(String(status.daily_cap)); setCapErr(''); setCapOpen(true); }}>
                修改
              </button>
            )}
          </div>
        )}
      </div>

      {statusErr && <div class="alert warn small">{statusErr}</div>}

      {status && (
        <div class="agent-bar">
          <button type="button" class="agent-bar-key" onClick={() => setKeysOpen(true)} title="我的密钥">
            <span class="agent-bar-k">密钥</span>
            <span class="agent-bar-v">{keyLabel}</span>
            <IconChevron />
          </button>
          <div class={noModels ? 'agent-bar-model is-empty' : 'agent-bar-model'}>
            <span class="agent-bar-k">模型</span>
            {noModels ? (
              // 没有模型时下拉还留着一条路：点开只有「去刷新模型」，点它去密钥弹窗
              <Select value="" ariaLabel="切换模型" placeholder="暂无模型"
                      options={[{ value: '__refresh__', label: '去刷新模型' }]}
                      onChange={() => setKeysOpen(true)} />
            ) : (
              <Select value={status.selection.model} ariaLabel="切换模型" searchable
                      disabled={busy}
                      options={modelOptions}
                      onChange={(v) => void chooseModel(
                        status.selection.source === 'own'
                          ? { source: 'own', key_id: status.selection.key_id, model: v }
                          : { source: 'server', model: v },
                      )} />
            )}
          </div>
          <button type="button" class="btn agent-bar-add" onClick={() => setAddOpen(true)}>
            <IconPlus />
            <span>添加 API Key</span>
          </button>
        </div>
      )}

      {status?.streaming && mode === 'full_access' && <div class="agent-full-access">
        完全访问：Agent 的所有操作将不再询问确认，请慎重选择。
      </div>}

      <div class={convsCollapsed ? 'agent-main conversations-collapsed' : 'agent-main'}
           style={`--agent-convs-width: ${convsWidth}px`}>
        {!convsCollapsed && <>
          <aside id="agent-conversations" class="agent-conv" aria-label="会话列表">
            <button type="button" class="agent-conv-collapse text-btn"
                    onClick={() => setConvsCollapsed(true)}>
              收起会话
            </button>
            {convList(false)}
          </aside>
          <ConvsResizer width={convsWidth} onWidth={setConvsWidth} />
        </>}

        <section class="agent-chat">
          <div class="agent-chat-head">
            {convsCollapsed && <button type="button" class="agent-conv-expand text-btn"
                    onClick={() => setConvsCollapsed(false)}>
              展开会话
            </button>}
            <div class="agent-conv-wrap" ref={pop}>
              <button type="button" class="text-btn small agent-conv-toggle"
                      aria-expanded={convsOpen} onClick={() => setConvsOpen((v) => !v)}>
                {convsOpen ? '收起会话' : '展开会话'}
              </button>
              {convsOpen && <div class="agent-conv-pop">{convList(true)}</div>}
            </div>
            <div class="agent-chat-title">
              <strong title={detail?.title}>{detail?.title || (curId ? '会话' : '新对话')}</strong>
              {detail && <>
                <button type="button" class="text-btn small" disabled={busy}
                        onClick={() => startRename(detail)}>重命名</button>
                <span class="agent-chat-meta" title={`最后更新 ${fmtTime(detail.updated_at)}`}>
                  <span class="agent-chat-meta-full">最后更新 {fmtTime(detail.updated_at)}</span>
                  <span class="agent-chat-meta-short">{relTime(detail.updated_at)}</span>
                </span>
              </>}
            </div>
            {status?.streaming && <div class={mode === 'full_access' ? 'agent-mode danger' : 'agent-mode'}>
              <Select ariaLabel="Agent 操作模式" value={mode} options={MODES}
                disabled={busy && !curId} onChange={(value) => void changeMode(value as AgentMode)} />
            </div>}
          </div>

          <div class="agent-msgs" ref={msgs} onScroll={trackScroll}>
            {detailErr && <ErrorBox message={detailErr} retry={() => curId && void open(curId)} />}
            {!detail && !detailErr && curId && <Loading what="会话消息" />}

            {messages.length === 0 && !detailErr && !live && (
              <div class="agent-empty">
                <p class="agent-empty-title">说一句你要做什么，我按现有能力帮你安排。</p>
                <div class="agent-examples">
                  {EXAMPLES.map((t) => (
                    <button type="button" class="agent-example" onClick={() => {
                      setDraft(t);
                      box.current?.focus();
                    }}>
                      {t}
                    </button>
                  ))}
                </div>
              </div>
            )}

            {messages.map((m) => {
              const tool = m.blocks?.find((block) => block.type === 'tool_result');
              if (tool?.type === 'tool_result') return <AgentStep key={m.id} name={tool.tool}
                state={tool.ok ? '完成' : '未执行或失败'} summary={tool.summary} action={tool.browser_action} />;
              const ask = m.blocks?.find((block) => block.type === 'question');
              if (ask?.type === 'question') return m.id > lastUser
                ? <AgentQuestion key={m.id} block={ask} busy={busy} answer={(answer) => void send(answer)} />
                : <div class="agent-msg" key={m.id}><AgentText content={ask.text} /></div>;
              const calls = m.blocks?.filter((block) => block.type === 'tool_use') ?? [];
              if (!m.content && calls.length) return null;
              const acts = actionsFor(m.id, m.meta?.action_id);
              return (
                <div key={m.id} class={m.role === 'user' ? 'agent-msg user' : 'agent-msg'}>
                  {m.role === 'assistant'
                    ? <AgentText content={m.content} /> : <div class="agent-msg-body">{m.content}</div>}
                  <div class="agent-msg-meta">
                    {m.role === 'user' ? '你' : 'Agent'} · {fmtTime(m.created_at)}
                    {m.role === 'assistant' && m.meta?.engine
                      ? ` · ${m.meta.engine === 'model' ? '模型' : '规则'}` : ''}
                    {m.meta?.model ? ` · ${modelName(m.meta.model)}` : ''}
                    {m.meta?.source === 'own' ? ' · 我的密钥' : ''}
                    {m.meta?.reason ? ` · ${m.meta.reason}` : ''}
                  </div>
                  {acts.length > 0 && (
                    <details class="agent-acts">
                      <summary>查看这一轮的动作（{acts.length}）</summary>
                      <ul class="agent-acts-list">
                        {acts.map((a) => (
                          <li>
                            <span class={`tag${actionTone(a.status)}`}>{ACTION[a.status] ?? a.status}</span>
                            <span class="agent-acts-url" title={a.input_url}>{a.input_url}</span>
                            <span class="small muted nowrap">
                              {a.mode ? `由${a.mode === 'phone' ? '手机' : '服务器'}执行` : '未领取'}
                            </span>
                          </li>
                        ))}
                      </ul>
                      <p class="small muted">
                        动作由手机端领取并回报结果；网页只读，不代领——代领会把状态推到"进行中"却没人执行。
                      </p>
                    </details>
                  )}
                </div>
              );
            })}
            {live?.message && <div class="agent-msg user"><div class="agent-msg-body">{live.message}</div></div>}
            {live?.text && <div class="agent-msg"><AgentText content={live.text} /></div>}
            {live && Object.entries(live.steps).map(([id, step]) => <AgentStep key={id} {...step} />)}
            {confirmation && <AgentConfirmationCard key={confirmation.confirmation_id} card={confirmation}
              expired={!pending && !detail?.pending_confirmation} busy={busy} decide={confirm} />}
          </div>

          <div class="agent-composer-wrap">
            {showLatest && <button type="button" class="btn btn-ghost small agent-jump-latest"
                                   onClick={jumpToLatest}>回到底部 ↓</button>}
            {pageErr && <div class="alert warn small agent-composer-err">{pageErr}</div>}
            <div class="agent-composer">
              <textarea
                ref={box}
                rows={2}
                maxLength={4000}
                placeholder="说一句你要什么…" aria-label="消息" title="Enter 发送，Shift / ⌘ / Ctrl + Enter 换行"
                value={draft}
                onInput={(e) => setDraft(e.currentTarget.value)}
                onKeyDown={(e) => {
                  if (e.key !== 'Enter') return;
                  // 中文输入法选词时那一下回车是确认候选词，不是发送
                  if (e.isComposing || e.keyCode === 229) return;
                  // Shift / ⌘ / Ctrl + 回车 = 换行（自己插，见 newline()）
                  if (e.shiftKey || e.metaKey || e.ctrlKey) {
                    e.preventDefault();
                    newline();
                    return;
                  }
                  e.preventDefault();
                  void send();
                }}
              />
              <div class="agent-composer-buttons">
                {runId && <button type="button" class="btn btn-ghost" onClick={() => void stop()}>停止</button>}
                <button type="button" class="btn agent-send" disabled={busy || waiting || !draft.trim()}
                        onClick={() => void send()}>
                  {busy ? '发送中…' : '发送'}
                </button>
              </div>
            </div>

          </div>
        </section>
      </div>

      {/* 修改完整版每日上限 */}
      {capOpen && (
        <Modal title="修改完整版每日上限" onClose={() => setCapOpen(false)} closeIcon maskClose={false}>
          <div class={capErr ? 'field is-bad' : 'field'}>
            <span>完整版账号用服务端密钥时每天可调用的次数</span>
            <div class="field-inline limit-field">
              <input type="number" inputMode="numeric" min={0} max={100000} step="1"
                     aria-label="完整版每日上限" aria-invalid={capErr ? true : undefined}
                     value={capDraft} onInput={(e) => setCapDraft(e.currentTarget.value)} />
              <span class="small muted">次</span>
            </div>
            {capErr ? <em class="field-err">{capErr}</em> : null}
          </div>
          <p class="small muted">
            允许范围 0 到 100000 次；0 表示关闭完整版调用。管理员不受此上限限制，用自己的密钥也不计次。
          </p>
          <div class="row-actions">
            <button type="button" class="btn" disabled={busy} onClick={() => void saveCap()}>保存</button>
            <button type="button" class="btn btn-ghost" onClick={() => setCapOpen(false)}>取消</button>
          </div>
        </Modal>
      )}

      {/* 我的密钥 */}
      {keysOpen && status && (
        <Modal title="我的密钥" onClose={() => setKeysOpen(false)} closeIcon maskClose={false} wide>
          {keyErr && <div class="alert warn small agent-modal-err">{keyErr}</div>}

          <div class="agent-key-list">
            {/* 服务器默认密钥：内置那一把，只有「使用」，没有删除和手填 */}
            <div class={usingServer ? 'agent-key-card on' : 'agent-key-card'}>
              <div class="agent-key-head">
                <strong class="agent-key-name">服务器默认密钥</strong>
                <span class="tag">内置</span>
                {usingServer && <span class="agent-key-badge">使用中</span>}
              </div>
              <div class="agent-key-meta">
                {status.server_ready
                  ? (status.models.length > 0
                    ? `模型：${status.models.map(modelName).join('、')}`
                    : '服务端还没配模型')
                  : '未配置'}
              </div>
              {!usingServer && (
                <div class="agent-key-acts">
                  <button type="button" class="btn small" disabled={keyBusy || !status.server_ready}
                          onClick={() => void useServer()}>使用</button>
                </div>
              )}
            </div>

            {status.keys.map((k) => {
              const on = !usingServer && status.selection.key_id === k.id;
              return (
                <div class={on ? 'agent-key-card on' : 'agent-key-card'}>
                  <div class="agent-key-head">
                    <strong class="agent-key-name">{providerLabel(status, k.provider)}</strong>
                    <code class="agent-key-hint">{k.key_hint}</code>
                    {k.label ? <span class="small muted agent-key-note">{k.label}</span> : null}
                    {on && <span class="agent-key-badge">使用中</span>}
                  </div>
                  <div class="agent-key-meta mono">{k.base_url}</div>
                  <div class="agent-key-meta">
                    {k.models.length > 0
                      ? `模型（${k.models.length}）：${k.models.map(modelName).join('、')}`
                      : '还没拿到模型，点「刷新模型」或手填'}
                  </div>
                  {k.last_error ? (
                    <div class="agent-key-meta text-bad">上次失败：{k.last_error}</div>
                  ) : null}
                  <div class="agent-key-acts">
                    {!on && (
                      <button type="button" class="btn small" disabled={keyBusy}
                              onClick={() => void useKey(k)}>使用</button>
                    )}
                    <button type="button" class="btn btn-ghost small" disabled={keyBusy}
                            onClick={() => void refreshModels(k)}>刷新模型</button>
                    <button type="button" class="btn btn-ghost small" disabled={keyBusy}
                            onClick={() => { setManualFor(k.id); setManualText(k.models.join(', ')); }}>
                      手填模型
                    </button>
                    <button type="button" class="btn btn-ghost small agent-key-drop" disabled={keyBusy}
                            onClick={() => setDropKey(k)}>删除</button>
                  </div>
                  {manualFor === k.id && (
                    <div class="row-actions agent-key-manual">
                      <input class="search grow" placeholder="模型名，逗号分隔" value={manualText}
                             onInput={(e) => setManualText((e.target as HTMLInputElement).value)} />
                      <button type="button" class="btn small" disabled={keyBusy}
                              onClick={() => void saveManualModels(k)}>保存模型</button>
                      <button type="button" class="btn btn-ghost small"
                              onClick={() => setManualFor(null)}>取消</button>
                    </div>
                  )}
                </div>
              );
            })}
          </div>

          {status.keys.length === 0 ? (
            <div class="agent-key-empty">
              <p class="small muted">还没有添加自己的密钥</p>
              <button type="button" class="btn small"
                      onClick={() => { setKeysOpen(false); setAddOpen(true); }}>
                添加 API Key
              </button>
            </div>
          ) : (
            <div class="row-actions agent-modal-foot">
              <button type="button" class="btn small"
                      onClick={() => { setKeysOpen(false); setAddOpen(true); }}>
                添加 API Key
              </button>
            </div>
          )}
        </Modal>
      )}

      {/* 添加 API Key：只负责添加，不列已保存的 */}
      {addOpen && status && (
        <Modal title="添加 API Key" onClose={() => setAddOpen(false)} closeIcon maskClose={false}>
          {addErr && <div class="alert warn small agent-modal-err">{addErr}</div>}
          <div class="agent-key-form">
            <div class="field">
              <span>平台</span>
              <Select value={form.provider} ariaLabel="平台"
                      options={status.providers.map((p) => ({ value: p.id, label: p.label }))}
                      onChange={pickProvider} />
            </div>
            <div class="field">
              <span>接口地址（OpenAI 兼容）</span>
              <input value={form.base_url} placeholder="https://…"
                     onInput={(e) => setForm((f) => ({ ...f, base_url: (e.target as HTMLInputElement).value }))} />
              <em class="agent-field-note">只支持 OpenAI 兼容接口</em>
            </div>
            <div class="field">
              <span>API Key</span>
              <div class="agent-key-input">
                {/* Preact 把 input 的 type 做成了互斥联合，算出来的 `'text' | 'password'` 过不了
                    类型检查；收窄成字面量就行，运行时还是普通的属性切换。 */}
                <input type={(showKey ? 'text' : 'password') as 'text'} value={form.api_key} autocomplete="off"
                       placeholder="sk-…"
                       onInput={(e) => setForm((f) => ({ ...f, api_key: (e.target as HTMLInputElement).value }))} />
                <button type="button" class="agent-key-eye"
                        aria-label={showKey ? '隐藏 API Key' : '显示 API Key'}
                        title={showKey ? '隐藏' : '显示'}
                        onClick={() => setShowKey((v) => !v)}>
                  <IconEye off={showKey} />
                </button>
              </div>
            </div>
            <div class="field">
              <span>模型（可选，逗号分隔；留空自动拉取）</span>
              <input value={form.models} placeholder="deepseek-flash, hy4-flash…"
                     onInput={(e) => setForm((f) => ({ ...f, models: (e.target as HTMLInputElement).value }))} />
            </div>
            <div class="field">
              <span>备注（可选）</span>
              <input value={form.label} maxLength={60} placeholder="例如：自己的 DeepSeek"
                     onInput={(e) => setForm((f) => ({ ...f, label: (e.target as HTMLInputElement).value }))} />
            </div>
            <div class="agent-form-actions">
              <button type="button" class="btn btn-ghost" disabled={keyBusy}
                      onClick={() => setAddOpen(false)}>取消</button>
              <button type="button" class="btn" disabled={keyBusy || !form.api_key.trim()}
                      onClick={() => void submitKey()}>
                {keyBusy ? '保存中…' : '保存密钥'}
              </button>
            </div>
          </div>
        </Modal>
      )}

      {/* 删除会话 / 删除密钥：两个都用页面内确认框，不碰原生 confirm */}
      {rename && (
        <Modal title="重命名会话" onClose={() => { if (!renameBusy) setRename(null); }} closeIcon>
          <form onSubmit={(e) => { e.preventDefault(); void saveTitle(); }}>
            <label class="field">
              <span>会话标题</span>
              <input type="text" value={rename.title} maxLength={80} required autoFocus disabled={renameBusy}
                     onInput={(e) => setRename({ id: rename.id, title: e.currentTarget.value })} />
            </label>
            {renameError && <div class="alert warn" role="alert">{renameError}</div>}
            <div class="agent-form-actions">
              <button type="button" class="btn btn-ghost" disabled={renameBusy} onClick={() => setRename(null)}>取消</button>
              <button type="submit" class="btn" disabled={renameBusy || !rename.title.trim()}>保存</button>
            </div>
          </form>
        </Modal>
      )}
      {dropConv && (
        <ConfirmDialog title="删除会话" danger confirmText="删除" busy={busy}
                       maskClose={false} closeIcon
                       onCancel={() => setDropConv(null)}
                       onConfirm={() => void confirmDropConv(dropConv)}>
          删除会话「{dropConv.title || '未命名'}」？消息会一起删掉。
        </ConfirmDialog>
      )}

      {dropKey && (
        <ConfirmDialog title="删除密钥" danger confirmText="删除" busy={keyBusy}
                       maskClose={false} closeIcon
                       onCancel={() => setDropKey(null)}
                       onConfirm={() => void confirmDropKey(dropKey)}>
          删除「{providerLabel(status, dropKey.provider)}」的密钥？删掉后这条路上的模型就不能用了。
        </ConfirmDialog>
      )}

      {toast.node}
    </div>
  );
}
