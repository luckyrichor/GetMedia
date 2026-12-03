/** 5d：提取 Agent。
 *
 * 这里能做的：看模型是否生效、今天用了几次、开会话、发消息、看本轮回复、看偏好记忆（可增删改）。
 * 模型有两条路：**服务端密钥**（管理员不限次，完整版按每日上限）和**用户自己的密钥**
 * （自己付费，不计次）。服务端没配密钥时，用户可以在这一页填自己的，填完就能直接聊。
 * 这里故意**不做**的：领取动作。动作（`/v2/agent/actions/{id}/claim`）是"谁来干活"的约定——
 * 由手机端领取并回报结果，网页领取只会把状态推到 running 然后没人执行，所以只读展示。
 */
import { useEffect, useRef, useState } from 'preact/hooks';
import { messageFor } from '@shared/errors';
import {
  ownerApi, type AgentKey, type AgentStatus, type Conversation, type ConversationDetail, type Memory,
} from '../api';
import { ACTION } from '../labels';
import { Select } from '../select';
import { ErrorBox, fmtTime, Loading, Modal, NumUnit, relTime } from '../ui';

const providerLabel = (status: AgentStatus | null, id: string) =>
  status?.providers.find((p) => p.id === id)?.label ?? id;

/** 提示条停留时长：保存完就没人再看的回执，5 秒够读完一行字。 */
const TIP_MS = 5000;

interface Tip { kind: 'info' | 'warn'; text: string }

/** 页面里的提示条：右侧一个关闭按钮，到点自己消失。
 *
 *  这一页的提示都是"刚做完一件小事"的回执（存了上限、加了密钥），不是需要长期盯着的结果；
 *  一直挂在顶上会把下面的卡片和会话往下推，而用户往往已经滚到别处了。想早点收掉就点那个叉。
 */
function TipBar({ tip, onClose }: { tip: Tip; onClose: () => void }) {
  return (
    <div class={`alert ${tip.kind} small alert-tip`} role="status">
      <span class="alert-text">{tip.text}</span>
      <button type="button" class="alert-x" aria-label="关闭提示" title="关闭" onClick={onClose}>
        <svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true">
          <path d="M6 6l12 12M18 6L6 18" fill="none" stroke="currentColor"
                stroke-width="2" stroke-linecap="round" />
        </svg>
      </button>
    </div>
  );
}

/** 一条提示的生命周期：`say` 换文案（同文案再叫一次也重新计时），到点或点叉就清掉。 */
function useTip() {
  const [tip, setTip] = useState<Tip | null>(null);
  useEffect(() => {
    if (!tip) return;
    const timer = window.setTimeout(() => setTip(null), TIP_MS);
    return () => window.clearTimeout(timer);
  }, [tip]);
  return {
    tip,
    say: (kind: Tip['kind'], text: string) => setTip({ kind, text }),
    clear: () => setTip(null),
  };
}

export function AgentPage() {
  const [status, setStatus] = useState<AgentStatus | null>(null);
  const [statusErr, setStatusErr] = useState('');
  const [convs, setConvs] = useState<Conversation[]>([]);
  const [curId, setCurId] = useState<string | null>(null);
  const [detail, setDetail] = useState<ConversationDetail | null>(null);
  const [detailErr, setDetailErr] = useState('');
  const [draft, setDraft] = useState('');
  const [busy, setBusy] = useState(false);
  const [memories, setMemories] = useState<Memory[]>([]);
  const [memKey, setMemKey] = useState('');
  const [memVal, setMemVal] = useState('');
  const bottom = useRef<HTMLDivElement | null>(null);
  // 页面级提示 / 弹窗内提示分开：弹窗里的回执要显示在弹窗里，不能落在遮罩背后
  const page = useTip();
  const keyTip = useTip();

  // 添加密钥的子页面（弹窗）与表单
  const [keyModal, setKeyModal] = useState(false);
  const [form, setForm] = useState({ provider: 'openai', base_url: 'https://api.openai.com/v1',
                                     api_key: '', label: '', models: '' });
  // 弹窗里正在查看哪一把已保存的密钥（空 = 跟着列表第一把走）
  const [viewKeyId, setViewKeyId] = useState<number | null>(null);
  // 某把密钥还没有模型时，手动填模型名
  const [manualFor, setManualFor] = useState<number | null>(null);
  const [manualText, setManualText] = useState('');
  // 管理员改"完整版每日上限"
  const [capModal, setCapModal] = useState(false);
  const [capDraft, setCapDraft] = useState('');
  const [capErr, setCapErr] = useState('');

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
      page.say('warn', messageFor(e));
    }
  }

  async function loadMemories() {
    try {
      setMemories(await ownerApi.memories());
    } catch (e) {
      page.say('warn', messageFor(e));
    }
  }

  async function open(id: string) {
    setCurId(id);
    setDetail(null);
    setDetailErr('');
    try {
      setDetail(await ownerApi.conversation(id));
    } catch (e) {
      setDetailErr(messageFor(e));
    }
  }

  useEffect(() => {
    void loadStatus();
    void loadConvs();
    void loadMemories();
  }, []);

  useEffect(() => {
    bottom.current?.scrollIntoView({ block: 'nearest' });
  }, [detail?.messages.length]);

  async function send() {
    const message = draft.trim();
    if (!message) return;
    setBusy(true);
    page.clear();
    try {
      const out = await ownerApi.chat(message, curId);
      setDraft('');
      await loadConvs();
      await open(out.conversation_id);
      await loadStatus();
    } catch (e) {
      page.say('warn', messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  async function newConv() {
    setBusy(true);
    page.clear();
    try {
      const c = await ownerApi.newConversation('');
      await loadConvs();
      await open(c.id);
    } catch (e) {
      page.say('warn', messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  async function dropConv(c: Conversation) {
    if (!confirm(`删除会话「${c.title || '未命名'}」？消息会一起删掉，记忆不受影响。`)) return;
    setBusy(true);
    page.clear();
    try {
      await ownerApi.dropConversation(c.id);
      if (curId === c.id) {
        setCurId(null);
        setDetail(null);
      }
      await loadConvs();
    } catch (e) {
      page.say('warn', messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  async function saveMemory() {
    const key = memKey.trim();
    if (!key) {
      page.say('warn', '记忆的键不能为空');
      return;
    }
    setBusy(true);
    page.clear();
    try {
      await ownerApi.putMemory(key, memVal);
      setMemKey('');
      setMemVal('');
      await loadMemories();
    } catch (e) {
      page.say('warn', messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  async function dropMemory(m: Memory) {
    setBusy(true);
    page.clear();
    try {
      await ownerApi.dropMemory(m.key);
      await loadMemories();
    } catch (e) {
      page.say('warn', messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  // ---------- 模型与密钥 ----------
  function pickProvider(id: string) {
    const preset = status?.providers.find((p) => p.id === id);
    setForm((f) => ({ ...f, provider: id, base_url: preset?.base_url ?? f.base_url }));
  }

  async function submitKey() {
    setBusy(true);
    keyTip.clear();
    try {
      const models = form.models.split(/[,，\s]+/).map((m) => m.trim()).filter(Boolean);
      const out = await ownerApi.agentAddKey({
        provider: form.provider, base_url: form.base_url.trim(), api_key: form.api_key.trim(),
        label: form.label.trim(), models,
      });
      setForm((f) => ({ ...f, api_key: '', label: '', models: '' }));
      setViewKeyId(out.key.id);
      keyTip.say(out.warning ? 'warn' : 'info',
        out.warning
          ? `密钥已保存，但没能自动拿到模型列表：${out.warning}`
          : `已保存「${providerLabel(status, out.key.provider)}」的密钥，可以在「切换模型」里选了。`);
      await loadStatus();
    } catch (e) {
      keyTip.say('warn', messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  /** 把某把密钥设为当前：模型先用它列表里的第一个。 */
  async function useKey(k: AgentKey) {
    setBusy(true);
    keyTip.clear();
    try {
      await ownerApi.agentChooseModel({ source: 'own', key_id: k.id, model: k.models[0] ?? '' });
      await loadStatus();
      keyTip.say('info', `已切到「${providerLabel(status, k.provider)}」的密钥。`);
    } catch (e) {
      keyTip.say('warn', messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  async function dropKey(k: AgentKey) {
    if (!confirm(`删除「${providerLabel(status, k.provider)}」的密钥？删掉后这条路上的模型就不能用了。`)) return;
    setBusy(true);
    keyTip.clear();
    try {
      await ownerApi.agentDeleteKey(k.id);
      setViewKeyId(null);
      await loadStatus();
    } catch (e) {
      keyTip.say('warn', messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  async function refreshModels(k: AgentKey) {
    setBusy(true);
    keyTip.clear();
    try {
      const out = await ownerApi.agentRefreshModels(k.id);
      keyTip.say('info', `「${providerLabel(status, k.provider)}」拉到 ${out.models.length} 个模型。`);
      await loadStatus();
    } catch (e) {
      keyTip.say('warn', messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  async function saveManualModels(k: AgentKey) {
    const models = manualText.split(/[,，\s]+/).map((m) => m.trim()).filter(Boolean);
    if (models.length === 0) {
      keyTip.say('warn', '至少填一个模型名');
      return;
    }
    setBusy(true);
    keyTip.clear();
    try {
      await ownerApi.agentSaveModels(k.id, models);
      setManualFor(null);
      setManualText('');
      await loadStatus();
    } catch (e) {
      keyTip.say('warn', messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  async function chooseModel(sel: { source: 'server' | 'own'; key_id?: number | null; model: string }) {
    setBusy(true);
    page.clear();
    try {
      await ownerApi.agentChooseModel(sel);
      await loadStatus();
    } catch (e) {
      page.say('warn', messageFor(e));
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
      setCapModal(false);
      page.say('info', '完整版每日上限已保存。');
    } catch (e) {
      setCapErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  const modelName = status?.selection.model || '—';
  const currentKey = status && status.selection.source === 'own'
    ? status.keys.find((k) => k.id === status.selection.key_id) ?? null
    : null;
  // 「切换模型」下拉：有当前密钥就列它的模型，否则列服务端的
  const modelOptions = (currentKey ? currentKey.models : (status?.models ?? []))
    .map((m) => ({ value: m, label: m }));
  // 弹窗里正在看的那把：没选过就落在第一把，删掉最后一把时自然变回空
  const viewKey = status?.keys.find((k) => k.id === viewKeyId) ?? status?.keys[0] ?? null;

  return (
    <>
      <h1>提取 Agent</h1>

      {statusErr && <div class="alert warn small">{statusErr}</div>}
      {status && (
        <div class="cards">
          <div class="metric">
            <div class="metric-k">应答引擎</div>
            <div class="metric-v">{status.engine === 'model' ? '模型' : '规则'}</div>
          </div>
          {/* 管理员这里显示的是「完整版每日上限」，点「修改」就地改（与概览页同一套 limits.json） */}
          <div class={status.can_edit_cap ? 'metric metric-editable' : 'metric'}>
            <div class="metric-k">
              <span>今日调用</span>
              {status.can_edit_cap && (
                <button type="button" class="text-btn metric-edit"
                        onClick={() => { setCapDraft(String(status.daily_cap)); setCapErr(''); setCapModal(true); }}>
                  修改
                </button>
              )}
            </div>
            <div class="metric-v">
              <NumUnit num={status.calls_today} unit={`/ ${status.daily_cap}`} />
            </div>
          </div>
          <div class="metric">
            <div class="metric-k">当前模型</div>
            <div class="metric-v small">{modelName}</div>
          </div>
          <div class="metric">
            <div class="metric-k">服务端密钥</div>
            <div class="metric-v">{status.server_ready ? '已配置' : '未配置'}</div>
          </div>
        </div>
      )}

      {page.tip && <TipBar tip={page.tip} onClose={page.clear} />}

      {status && (
        <div class="row-actions">
          <button type="button" class="btn small" onClick={() => setKeyModal(true)}>
            添加 API Key{status.keys.length > 0 ? `（${status.keys.length}）` : ''}
          </button>
          <Select value={status.selection.model} ariaLabel="切换模型" placeholder="切换模型"
                  disabled={busy || modelOptions.length === 0}
                  options={modelOptions}
                  onChange={(v) => void chooseModel(
                    status.selection.source === 'own'
                      ? { source: 'own', key_id: status.selection.key_id, model: v }
                      : { source: 'server', model: v },
                  )} />
        </div>
      )}

      <div class="split">
        <div class="col">
          <div class="col-head">
            <strong>会话</strong>
            <button type="button" class="btn btn-ghost small" disabled={busy} onClick={() => void newConv()}>
              新建
            </button>
          </div>
          {convs.length === 0 ? (
            <p class="small muted">还没有会话。直接发消息会自动建一个。</p>
          ) : (
            <ul class="convs">
              {convs.map((c) => (
                <li class={curId === c.id ? 'conv on' : 'conv'}>
                  <button type="button" class="conv-main" onClick={() => void open(c.id)}>
                    {/* 侧栏只有 320px，长标题按一行省略；完整标题进 tooltip
                        （这里不放横向滚动条：会把右边的相对时间挤成一条缝） */}
                    <span class="ellipsis" title={c.title || undefined}>{c.title || '未命名'}</span>
                    <span class="small muted nowrap">{relTime(c.updated_at)}</span>
                  </button>
                  <button type="button" class="btn btn-ghost small" disabled={busy} onClick={() => void dropConv(c)}>
                    删
                  </button>
                </li>
              ))}
            </ul>
          )}

          <h2>偏好记忆</h2>
          <p class="small muted">键值对，会作为上下文交给 Agent。键最多 64 字，值最多 2000 字。</p>
          {memories.length === 0 ? (
            <p class="small muted">还没有记忆。</p>
          ) : (
            <ul class="mems">
              {memories.map((m) => (
                <li class="mem">
                  <code>{m.key}</code>
                  <span class="grow ellipsis" title={m.value}>{m.value}</span>
                  <button type="button" class="btn btn-ghost small" disabled={busy} onClick={() => void dropMemory(m)}>
                    删
                  </button>
                </li>
              ))}
            </ul>
          )}
          <div class="row-actions">
            <input class="search" placeholder="键" maxLength={64} value={memKey}
                   onInput={(e) => setMemKey((e.target as HTMLInputElement).value)} />
            <input class="search" placeholder="值" maxLength={2000} value={memVal}
                   onInput={(e) => setMemVal((e.target as HTMLInputElement).value)} />
            <button type="button" class="btn small" disabled={busy} onClick={() => void saveMemory()}>保存记忆</button>
          </div>
        </div>

        <div class="col chat">
          <div class="col-head">
            <strong>{detail?.title || (curId ? '会话' : '新对话')}</strong>
            {detail && <span class="small muted">最后更新 {fmtTime(detail.updated_at)}</span>}
          </div>

          {detailErr && <ErrorBox message={detailErr} retry={() => curId && void open(curId)} />}
          {!detail && !detailErr && curId && <Loading what="会话消息" />}

          {detail && (
            <>
              <div class="msgs">
                {detail.messages.length === 0 && <p class="small muted">这个会话还没有消息。</p>}
                {detail.messages.map((m) => (
                  <div class={`msg ${m.role}`}>
                    <div class="msg-body">{m.content}</div>
                    <div class="small muted">
                      {m.role === 'user' ? '你' : 'Agent'} · {fmtTime(m.created_at)}
                      {m.role === 'assistant' && m.meta?.engine ? ` · ${m.meta.engine === 'model' ? '模型' : '规则'}` : ''}
                      {m.meta?.model ? ` · ${m.meta.model}` : ''}
                      {m.meta?.source === 'own' ? ' · 我的密钥' : ''}
                      {m.meta?.reason ? ` · ${m.meta.reason}` : ''}
                    </div>
                  </div>
                ))}
                <div ref={bottom} />
              </div>

              {detail.actions.length > 0 && (
                <>
                  <h3>这一轮的动作</h3>
                  <ul class="plain tight">
                    {detail.actions.map((a) => (
                      <li class="item-row">
                        <span class={`tag ${a.status === 'done' ? 'ok' : a.status === 'failed' ? 'bad' : ''}`}>
                          {ACTION[a.status] ?? a.status}
                        </span>
                        <span class="grow ellipsis" title={a.input_url}>{a.input_url}</span>
                        <span class="small muted nowrap">{a.mode ? `由${a.mode === 'phone' ? '手机' : '服务器'}执行` : '未领取'}</span>
                      </li>
                    ))}
                  </ul>
                  <p class="small muted">
                    动作由手机端领取并回报结果；网页只读，不代领——代领会把状态推到"进行中"却没人执行。
                  </p>
                </>
              )}
            </>
          )}

          <div class="composer">
            <textarea
              rows={3}
              maxLength={4000}
              placeholder="发一句话开始"
              value={draft}
              onInput={(e) => setDraft((e.target as HTMLTextAreaElement).value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) void send();
              }}
            />
            <div class="row-actions">
              <button type="button" class="btn" disabled={busy || !draft.trim()} onClick={() => void send()}>
                {busy ? '等待回复…' : '发送'}
              </button>
            </div>
          </div>
        </div>
      </div>

      {capModal && (
        <Modal title="修改完整版每日上限" onClose={() => setCapModal(false)} closeIcon maskClose={false}>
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
            <button type="button" class="btn btn-ghost" onClick={() => setCapModal(false)}>取消</button>
          </div>
        </Modal>
      )}

      {/* 这个弹窗只能靠右上角的叉关：里面有正在填的密钥，手一滑点到遮罩就得重填一遍。
          Esc 仍然保留（对应手机端返回键，键盘用户的唯一退路）。 */}
      {keyModal && status && (
        <Modal title="API Key" onClose={() => setKeyModal(false)} closeIcon maskClose={false}>
          {keyTip.tip && <TipBar tip={keyTip.tip} onClose={keyTip.clear} />}

          {status.keys.length > 0 ? (
            <>
              <div class="field agent-key-field">
                <span>已保存的密钥</span>
                <Select value={viewKey ? String(viewKey.id) : ''} ariaLabel="查看已保存的密钥"
                        options={status.keys.map((k) => ({
                          value: String(k.id),
                          label: `${providerLabel(status, k.provider)} · ${k.key_hint}`,
                        }))}
                        onChange={(v) => { setViewKeyId(Number(v)); setManualFor(null); }} />
              </div>
              {viewKey && (
                <div class="agent-key-detail">
                  <div class="kv-grid">
                    <div>
                      <div class="kv-k">平台</div>
                      <div class="kv-v">{providerLabel(status, viewKey.provider)}</div>
                    </div>
                    <div>
                      <div class="kv-k">密钥</div>
                      <div class="kv-v mono">{viewKey.key_hint}</div>
                    </div>
                    {/* 地址和模型名都长，占满整行，免得在中间断成两截 */}
                    <div class="wide">
                      <div class="kv-k">接口地址</div>
                      <div class="kv-v mono">{viewKey.base_url}</div>
                    </div>
                    <div class="wide">
                      <div class="kv-k">模型（{viewKey.models.length}）</div>
                      <div class="kv-v">{viewKey.models.length > 0 ? viewKey.models.join('、') : '还没拿到，点「刷新模型」或手填'}</div>
                    </div>
                    {viewKey.label ? (
                      <div>
                        <div class="kv-k">备注</div>
                        <div class="kv-v">{viewKey.label}</div>
                      </div>
                    ) : null}
                    {viewKey.last_error ? (
                      <div>
                        <div class="kv-k">上次失败</div>
                        <div class="kv-v text-bad">{viewKey.last_error}</div>
                      </div>
                    ) : null}
                  </div>
                  <div class="row-actions">
                    <button type="button" class="btn small" disabled={busy}
                            onClick={() => void useKey(viewKey)}>
                      {status.selection.source === 'own' && status.selection.key_id === viewKey.id ? '使用中' : '使用'}
                    </button>
                    <button type="button" class="btn btn-ghost small" disabled={busy}
                            onClick={() => void refreshModels(viewKey)}>刷新模型</button>
                    <button type="button" class="btn btn-ghost small" disabled={busy}
                            onClick={() => { setManualFor(viewKey.id); setManualText(viewKey.models.join(', ')); }}>
                      手填模型
                    </button>
                    <button type="button" class="btn btn-ghost small" disabled={busy}
                            onClick={() => void dropKey(viewKey)}>删除</button>
                  </div>
                  {manualFor === viewKey.id && (
                    <div class="row-actions">
                      <input class="search grow" placeholder="模型名，逗号分隔" value={manualText}
                             onInput={(e) => setManualText((e.target as HTMLInputElement).value)} />
                      <button type="button" class="btn small" disabled={busy}
                              onClick={() => void saveManualModels(viewKey)}>保存模型</button>
                      <button type="button" class="btn btn-ghost small" onClick={() => setManualFor(null)}>取消</button>
                    </div>
                  )}
                </div>
              )}
            </>
          ) : (
            <p class="small muted">还没有密钥。填下面这一栏就能用上自己的模型。</p>
          )}

          <h3>添加新的密钥</h3>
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
            </div>
            <div class="field">
              <span>API Key</span>
              <input type="password" value={form.api_key} autocomplete="off" placeholder="sk-…"
                     onInput={(e) => setForm((f) => ({ ...f, api_key: (e.target as HTMLInputElement).value }))} />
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
            <div class="row-actions">
              <button type="button" class="btn small" disabled={busy || !form.api_key.trim()}
                      onClick={() => void submitKey()}>保存密钥</button>
              <span class="small muted">只支持 OpenAI 兼容接口</span>
            </div>
          </div>
        </Modal>
      )}
    </>
  );
}
