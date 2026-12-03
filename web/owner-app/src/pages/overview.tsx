/** 概览：五张运行上限卡 + 一排栏目入口卡。
 *
 * 五张卡默认只读（值来自 `/v2/config/owner`，服务端定）。唯一管理员
 * （admin 且 login_name=luckyrichor）登录时每张卡多一个「修改」：弹窗里改完直接落到
 * 服务器——服务端写 `limits.json` 并就地更新运行中的配置，下一个请求就按新值算，
 * 所以这里保存成功后就地刷新卡片，不用重开页面。
 *
 * 允许区间由服务端 `/v2/admin/limits` 给（秒 / 字节 / 条），前端只做「天 / GB / 条」的
 * 显示换算——两边各写一套范围迟早会打架。区间没读到时按钮不出现，只读展示不受影响。
 */
import { useEffect, useState } from 'preact/hooks';
import { isAdmin } from '@shared/api';
import { messageFor } from '@shared/errors';
import {
  ownerApi, type LimitField, type OwnerConfig, type OwnerLimits, type OwnerLimitsState,
} from '../api';
import { Link } from '../router';
import { visibleSections } from '../sections';
import { SectionIcon } from '../icons';
import { Modal, NumUnit, PageHead, useToast } from '../ui';
import { Select } from '../select';

const GB = 1024 ** 3;

/** 唯一能改这 5 项上限的账号：与服务端 `limits_api.LIMITS_LOGIN` 保持一致。 */
const LIMITS_LOGIN = 'luckyrichor';

type Kind = 'duration' | 'size' | 'count';

interface CardSpec {
  field: LimitField;
  label: string;
  kind: Kind;
}

const CARDS: CardSpec[] = [
  { field: 'cache_ttl_seconds', label: '媒体缓存时间', kind: 'duration' },
  { field: 'cache_quota_bytes', label: '媒体缓存上限', kind: 'size' },
  { field: 'archive_quota_bytes', label: '媒体存储上限', kind: 'size' },
  { field: 'creator_max_items', label: '最近 N 条上限', kind: 'count' },
  { field: 'creator_max_start', label: '提取起点上限', kind: 'count' },
];

/** 体积拆成「数字 + 单位」两段：卡片里数字与单位字号不同，得分开给样式。
 *  口径与原来的 `fmtGB` 一致（整 GB 不带小数，否则留一位）。 */
const gbParts = (b: number) => ({ num: (b / GB).toFixed(b % GB === 0 ? 0 : 1), unit: 'GB' });

/** 缓存时长：整天说「天」，否则说「小时」（与原来的 `fmtTTL` 同一套口径）。 */
const ttlParts = (s: number) =>
  (s % 86400 === 0 ? { num: String(s / 86400), unit: '天' } : { num: String(Math.round(s / 3600)), unit: '小时' });

const fromConfig = (cfg: OwnerConfig): OwnerLimits => ({
  cache_ttl_seconds: cfg.cache_ttl_seconds,
  cache_quota_bytes: cfg.cache_quota_bytes,
  archive_quota_bytes: cfg.archive_quota_bytes,
  creator_max_items: cfg.creator.max_items,
  creator_max_start: cfg.creator.max_start,
  // 这一项在 Agent 页改，概览页不展示；类型上补齐，值以 /v2/admin/limits 为准
  llm_daily_cap: 0,
});

const cardParts = (kind: Kind, value: number) => {
  if (kind === 'size') return gbParts(value);
  if (kind === 'duration') return ttlParts(value);
  return { num: String(value), unit: '条' };
};

/** 弹窗里的单位：时长可以按小时或天填，其余按 GB / 条。 */
type TimeUnit = 'hour' | 'day';

/** 存储口径 → 弹窗里显示的数字。 */
const displayOf = (kind: Kind, value: number, unit: TimeUnit): number => {
  if (kind === 'size') return Number((value / GB).toFixed(2));
  if (kind === 'count') return value;
  return unit === 'day' ? value / 86400 : value / 3600;
};

/** 弹窗里填的数字 → 存储口径。 */
const storageOf = (kind: Kind, n: number, unit: TimeUnit): number => {
  if (kind === 'size') return Math.round(n * GB);
  if (kind === 'count') return Math.round(n);
  return Math.round(n * (unit === 'day' ? 86400 : 3600));
};

function MetricCard({ label, parts, onEdit }: {
  label: string;
  parts: { num: string; unit: string };
  /** 给了才画「修改」；没给就是纯展示卡（不给 hover、不设手型光标） */
  onEdit?: () => void;
}) {
  return (
    <div class={onEdit ? 'metric metric-editable' : 'metric'}>
      <div class="metric-k">
        <span>{label}</span>
        {onEdit ? (
          <button type="button" class="text-btn metric-edit" onClick={onEdit}>修改</button>
        ) : null}
      </div>
      <div class="metric-v"><NumUnit num={parts.num} unit={parts.unit} /></div>
    </div>
  );
}

/** 改一项的弹窗：只提交这一项（服务端是部分更新），保存成功把整份状态交回父组件。 */
function LimitEditor({ spec, value, range, onClose, onSaved }: {
  spec: CardSpec;
  value: number;
  range: { min: number; max: number; hint: string };
  onClose: () => void;
  onSaved: (state: OwnerLimitsState) => void;
}) {
  const [unit, setUnit] = useState<TimeUnit>(value % 86400 === 0 ? 'day' : 'hour');
  const [draft, setDraft] = useState(() =>
    String(displayOf(spec.kind, value, value % 86400 === 0 ? 'day' : 'hour')));
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');

  function changeUnit(next: TimeUnit) {
    // 换单位时把当前填的数按旧单位换算过去，不是清空重填
    const n = Number(draft);
    if (Number.isFinite(n) && draft.trim()) setDraft(String(displayOf(spec.kind, storageOf(spec.kind, n, unit), next)));
    setUnit(next);
  }

  async function save() {
    const n = Number(draft);
    if (!draft.trim() || !Number.isFinite(n) || n < 0) {
      setErr('请填一个不小于 0 的数字');
      return;
    }
    // 「条」只能是整数：填 2.5 会被 `storageOf` 里的 Math.round 悄悄存成 3——
    // 与其改个数不说，不如直接告诉用户。时长和体积本来就可以有小数（1.5 天、0.5 GB）。
    if (spec.kind === 'count' && !Number.isInteger(n)) {
      setErr(`${spec.label}要填整数条`);
      return;
    }
    const next = storageOf(spec.kind, n, unit);
    if (next < range.min || next > range.max) {
      setErr(`${spec.label}只能在 ${range.hint}之间`);
      return;
    }
    setBusy(true);
    setErr('');
    try {
      onSaved(await ownerApi.setLimits({ [spec.field]: next } as Partial<OwnerLimits>));
    } catch (e) {
      setErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  // 收尾方式和剪辑弹窗一致：只有右上角的叉、底部「取消」或 Esc 能关。
  // 点遮罩不算——改到一半手一滑点到外面，填好的值不该就这么没了。
  return (
    <Modal title={`修改${spec.label}`} onClose={onClose} closeIcon maskClose={false}>
      <div class={err ? 'field is-bad' : 'field'}>
        <span>{spec.kind === 'duration' ? '新的保留时长' : '新的上限'}</span>
        <div class="field-inline limit-field">
          <input
            type="number"
            inputMode="decimal"
            min={0}
            step={spec.kind === 'size' ? '0.1' : '1'}
            aria-label={`${spec.label}新值`}
            aria-invalid={err ? true : undefined}
            value={draft}
            onInput={(e) => setDraft(e.currentTarget.value)}
          />
          {spec.kind === 'duration' ? (
            <Select
              value={unit}
              ariaLabel="时间单位"
              options={[{ value: 'hour', label: '小时' }, { value: 'day', label: '天' }]}
              onChange={(v) => changeUnit(v as TimeUnit)}
            />
          ) : (
            <span class="small muted">{spec.kind === 'size' ? 'GB' : '条'}</span>
          )}
        </div>
        {err ? <em class="field-err">{err}</em> : null}
      </div>
      <p class="small muted">
        允许范围：{range.hint}。保存后立即写进服务器（<code>limits.json</code>），重启后也仍然有效。
        {spec.kind === 'duration'
          ? '新的保留时长从下一次写入开始算，已经缓存着的条目仍按原到期时间清理。'
          : spec.kind === 'size'
            ? '配额下一个请求就按新值算；调小后超出的部分会在下次腾地方时先淘汰最旧的。填 0 表示关闭这个存放方式。'
            : '批量提取的条数/起点校验下一个请求就按新值算。'}
      </p>
      <div class="filter-row modal-actions">
        <button type="button" class="btn btn-ghost" disabled={busy} onClick={onClose}>取消</button>
        <button type="button" class="btn" disabled={busy} onClick={() => void save()}>
          {busy ? '保存中…' : '保存'}
        </button>
      </div>
    </Modal>
  );
}

export function Overview({ cfg, tier, loginName }: { cfg: OwnerConfig; tier: string; loginName: string }) {
  const canEdit = isAdmin(tier) && loginName === LIMITS_LOGIN;
  const [state, setState] = useState<OwnerLimitsState | null>(null);
  const [loadErr, setLoadErr] = useState('');
  const [editing, setEditing] = useState<CardSpec | null>(null);
  const toast = useToast();

  // 只有能改的账号才去读区间；读不到就退回只读，不弹窗硬猜范围
  useEffect(() => {
    if (!canEdit) return;
    let alive = true;
    ownerApi.limits().then(
      (s) => {
        if (!alive) return;
        setState(s);
        setLoadErr('');
      },
      (e) => {
        if (alive) setLoadErr(messageFor(e));
      },
    );
    return () => {
      alive = false;
    };
  }, [canEdit]);

  const values = state?.values ?? fromConfig(cfg);

  return (
    <>
      <PageHead
        title="概览"
        sub={canEdit ? '这 5 项可以直接改：保存后服务器立即按新值运行，重启也保持。' : undefined}
      />

      <div class="cards">
        {CARDS.map((c) => {
          const range = state?.ranges[c.field];
          return (
            <MetricCard
              label={c.label}
              parts={cardParts(c.kind, values[c.field])}
              onEdit={canEdit && range ? () => setEditing(c) : undefined}
            />
          );
        })}
      </div>

      {canEdit && loadErr ? (
        <div class="alert warn">
          读不到可改范围（{loadErr}），这 5 项暂时只能看。刷新页面可以重试。
        </div>
      ) : null}

      {!cfg.credential_vault && (
        <div class="alert warn">
          凭据保险箱不可用（服务器未配置 <code>GETMEDIA_CRED_KEY</code>）。平台授权页会全程只读，
          已有的 Cookie 也无法解密。需要先在服务器上配置密钥并重启 API。
        </div>
      )}

      <section class="ov-section" aria-labelledby="ov-sections">
        <h2 id="ov-sections">栏目</h2>
        <ul class="sec-grid">
          {visibleSections(tier, loginName).map((s) => (
            <li>
              {/* 整张卡是一个 <a>：中键 / Ctrl+点击能在新标签页打开（Link 只接管普通左键）。
                  说明文字最多两行，全文放 tooltip。 */}
              <Link to={s.path} class="sec-card">
                <span class="sec-ico"><SectionIcon path={s.path} /></span>
                <span class="sec-body">
                  <span class="sec-name">{s.label}</span>
                  <span class="sec-desc" title={s.blurb}>{s.blurb}</span>
                </span>
                <span class="sec-go" aria-hidden="true">›</span>
              </Link>
            </li>
          ))}
        </ul>
      </section>

      {editing && state ? (
        <LimitEditor
          spec={editing}
          value={state.values[editing.field]}
          range={state.ranges[editing.field]}
          onClose={() => setEditing(null)}
          onSaved={(s) => {
            setState(s);
            setEditing(null);
            toast.show('已保存，服务器已同步');
          }}
        />
      ) : null}
      {toast.node}
    </>
  );
}
