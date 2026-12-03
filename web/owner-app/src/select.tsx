/** 下拉选择：候选列表展开在**输入框下方**，已经选中的值始终留在框里看得见。
 *
 *  为什么不用原生 `<select>`：macOS/Windows 的弹出层会盖住控件本身，用户点开后
 *  看不到「我现在选的是什么」，长列表（比如媒体库几十条视频）尤其难受。原生弹出层
 *  是浏览器画的，没法用 CSS 调整，所以这里自己画一个：外观与原生一致（高度、边框、
 *  内边距沿用输入框样式），展开后是一块带阴影的列表，压在下方内容上，不会遮住当前值。
 *
 *  键盘：Enter/Space/↑/↓ 展开，↑↓ 移动，Home/End 跳首尾，Enter 选中，Esc 关闭。
 */
import { useEffect, useLayoutEffect, useRef, useState } from 'preact/hooks';

export interface SelectOption {
  value: string;
  label: string;
  /** 可选的一行说明（如存放方式），显示在名称右侧 */
  hint?: string;
  /** 悬停在这一项上时弹出的小框（长一点的解释放这里，别把选项撑成两行） */
  tip?: string;
}

export function Select({ value, options, onChange, ariaLabel, disabled, placeholder = '请选择', searchable = false }: {
  value: string;
  options: SelectOption[];
  onChange: (value: string) => void;
  ariaLabel?: string;
  disabled?: boolean;
  placeholder?: string;
  /** 候选超过 10 项时在菜单顶部加一个搜索框（模型列表动辄几十个）。默认关，别的页面行为不变。 */
  searchable?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const [tipAt, setTipAt] = useState<number | null>(null);
  const [query, setQuery] = useState('');
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLUListElement>(null);

  const current = options.find((o) => o.value === value);
  // 搜索框只在候选确实很多时才出现：三五项的东西加个搜索框纯属添乱
  const withSearch = searchable && options.length > 10;
  const q = query.trim().toLowerCase();
  const shown = withSearch && q
    ? options.filter((o) => o.label.toLowerCase().includes(q) || o.value.toLowerCase().includes(q))
    : options;
  const hasTips = shown.some((o) => o.tip);

  // 点别处关掉；页面滚动也关掉，免得列表跟控件脱节
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (root.current && !root.current.contains(e.target as Node)) setOpen(false);
    };
    const onScroll = () => setOpen(false);
    document.addEventListener('mousedown', onDown);
    window.addEventListener('scroll', onScroll, true);
    return () => {
      document.removeEventListener('mousedown', onDown);
      window.removeEventListener('scroll', onScroll, true);
    };
  }, [open]);

  // 每次展开都把高亮落在当前值上；收起时把搜索词清掉，下次打开是完整列表
  useEffect(() => {
    if (!open) {
      setTipAt(null);
      setQuery('');
      return;
    }
    const idx = options.findIndex((o) => o.value === value);
    setActive(idx >= 0 ? idx : 0);
  }, [open]);

  // 键盘移动时让高亮项始终在可视区域内（jsdom 等环境没有 scrollIntoView，直接跳过）
  useEffect(() => {
    if (!open) return;
    const el = menu.current?.querySelectorAll<HTMLElement>('[role="option"]')[active];
    if (el && typeof el.scrollIntoView === 'function') el.scrollIntoView({ block: 'nearest' });
  }, [open, active, shown.length]);

  /** 鼠标悬停 / 键盘移动时只对「有说明的那一项」弹提示；刚展开时不弹，免得一开就顶一个框。 */
  function moveTo(index: number) {
    setActive(index);
    setTipAt(shown[index]?.tip ? index : null);
  }

  function choose(index: number) {
    const opt = shown[index];
    if (!opt) return;
    onChange(opt.value);
    setOpen(false);
    trigger.current?.focus();
  }

  /** 搜索框里也要能用 ↑↓ / Enter / Esc：焦点在输入框上时按键不会冒到触发按钮。 */
  function onSearchKey(e: KeyboardEvent) {
    if (e.key === 'Escape') {
      e.preventDefault();
      setOpen(false);
      trigger.current?.focus();
    } else if (e.key === 'ArrowDown') {
      e.preventDefault();
      moveTo(Math.min(shown.length - 1, active + 1));
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      moveTo(Math.max(0, active - 1));
    } else if (e.key === 'Enter') {
      e.preventDefault();
      choose(active);
    }
  }

  function onKeyDown(e: KeyboardEvent) {
    if (disabled) return;
    if (!open) {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp' || e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        setOpen(true);
      }
      return;
    }
    if (e.key === 'Escape') {
      e.preventDefault();
      setOpen(false);
      trigger.current?.focus();
    } else if (e.key === 'ArrowDown') {
      e.preventDefault();
      moveTo(Math.min(shown.length - 1, active + 1));
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      moveTo(Math.max(0, active - 1));
    } else if (e.key === 'Home') {
      e.preventDefault();
      moveTo(0);
    } else if (e.key === 'End') {
      e.preventDefault();
      moveTo(Math.max(0, shown.length - 1));
    } else if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      choose(active);
    } else if (e.key === 'Tab') {
      setOpen(false);
    }
  }

  return (
    <div class="select" ref={root}>
      <button
        type="button"
        ref={trigger}
        class={open ? 'select-trigger on' : 'select-trigger'}
        disabled={disabled}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={ariaLabel}
        onClick={() => setOpen((v) => !v)}
        onKeyDown={onKeyDown}
      >
        <span class="select-value">{current ? current.label : placeholder}</span>
        <span class="select-caret" aria-hidden="true">▾</span>
      </button>
      {open && (
        <ul class={hasTips ? 'select-menu tips' : 'select-menu'} role="listbox" aria-label={ariaLabel} ref={menu}>
          {withSearch && (
            <li class="select-search-row" role="presentation">
              <input
                class="select-search"
                type="text"
                value={query}
                placeholder="搜索…"
                aria-label={`搜索${ariaLabel ?? ''}`}
                autoFocus
                onInput={(e) => { setQuery((e.target as HTMLInputElement).value); setActive(0); }}
                onKeyDown={onSearchKey}
                // 输入框在 <li> 里：别让点它被当成"点了某一项"
                onClick={(e) => e.stopPropagation()}
              />
            </li>
          )}
          {shown.length === 0 && (
            <li class="select-none" role="presentation">没有匹配的项</li>
          )}
          {shown.map((o, i) => (
            <li
              key={o.value}
              role="option"
              aria-selected={o.value === value}
              class={[
                'select-opt',
                o.value === value ? 'on' : '',
                i === active ? 'active' : '',
              ].filter(Boolean).join(' ')}
              onMouseDown={(e) => e.preventDefault()}
              onMouseEnter={() => moveTo(i)}
              onMouseLeave={() => setTipAt((cur) => (cur === i ? null : cur))}
              onClick={() => choose(i)}
            >
              <span class="select-label">{o.label}</span>
              {o.hint ? <span class="select-hint">{o.hint}</span> : null}
              {o.tip && tipAt === i ? <span class="select-tip" role="tooltip">{o.tip}</span> : null}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** 多选下拉：候选是一列勾选项，勾完不关闭；框里始终显示「已选哪几个」。 */
export function MultiSelect({ values, options, onChange, ariaLabel, disabled, placeholder = '请选择', maxSelections = Infinity, delimiter = '、', fitViewport = false }: {
  values: string[];
  options: SelectOption[];
  onChange: (values: string[]) => void;
  ariaLabel?: string;
  disabled?: boolean;
  placeholder?: string;
  maxSelections?: number;
  delimiter?: string;
  fitViewport?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLUListElement>(null);

  useLayoutEffect(() => {
    const button = trigger.current;
    const list = menu.current;
    if (!open || !fitViewport || !button || !list) return;
    const viewport = window.visualViewport;

    function fitMenu(button: HTMLButtonElement, list: HTMLUListElement) {
      const anchor = button.getBoundingClientRect();
      const visibleTop = viewport?.offsetTop ?? 0;
      const visibleBottom = visibleTop + (viewport?.height ?? window.innerHeight);
      const headerBottom = document.querySelector('.top')?.getBoundingClientRect().bottom ?? visibleTop;
      const side = button.closest('.layout')?.querySelector('.side')?.getBoundingClientRect();
      const navigationBottom = side && side.right > anchor.left ? side.bottom : visibleTop;
      const above = anchor.top - Math.max(visibleTop, headerBottom, navigationBottom) - 8;
      const below = visibleBottom - anchor.bottom - 8;
      const placeAbove = below < list.scrollHeight + 2 && above > below;
      list.toggleAttribute('data-above', placeAbove);
      list.style.maxHeight = `min(20rem, ${Math.max(0, Math.floor(placeAbove ? above : below))}px)`;
    }

    const update = () => fitMenu(button, list);
    let frame = 0;
    const onScroll = (event: Event) => {
      if (event.target instanceof Node && list.contains(event.target)) return;
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(update);
    };

    update();
    const resize = typeof ResizeObserver === 'function' ? new ResizeObserver(update) : null;
    resize?.observe(button);
    window.addEventListener('resize', update);
    window.addEventListener('scroll', onScroll, true);
    viewport?.addEventListener('resize', update);
    viewport?.addEventListener('scroll', onScroll);
    return () => {
      resize?.disconnect();
      cancelAnimationFrame(frame);
      window.removeEventListener('resize', update);
      window.removeEventListener('scroll', onScroll, true);
      viewport?.removeEventListener('resize', update);
      viewport?.removeEventListener('scroll', onScroll);
    };
  }, [open, disabled, fitViewport, options.length]);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (root.current && !root.current.contains(e.target as Node)) setOpen(false);
    };
    const onScroll = (event: Event) => {
      if (!(event.target instanceof Node) || !root.current?.contains(event.target)) setOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    if (!fitViewport) window.addEventListener('scroll', onScroll, true);
    return () => {
      document.removeEventListener('mousedown', onDown);
      window.removeEventListener('scroll', onScroll, true);
    };
  }, [open, fitViewport]);

  const picked = options.filter((o) => values.includes(o.value));

  /** 至少留一个：全不选等于没说，而「要什么格式」没有默认含义。 */
  function toggle(value: string) {
    if (values.includes(value)) {
      if (values.length === 1) return;
      onChange(values.filter((v) => v !== value));
    } else if (values.length < maxSelections) {
      onChange([...values, value]);
    }
  }

  return (
    <div class="select" ref={root} onKeyDown={(event) => {
      if (open && event.key === 'Escape') {
        event.preventDefault();
        setOpen(false);
        trigger.current?.focus();
      }
    }} onFocusOut={(event) => {
      if (event.relatedTarget && !root.current?.contains(event.relatedTarget as Node)) setOpen(false);
    }}>
      <button
        type="button"
        ref={trigger}
        class={open ? 'select-trigger on' : 'select-trigger'}
        disabled={disabled}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={ariaLabel}
        onClick={() => setOpen((v) => !v)}
      >
        <span class="select-value">
          {picked.length ? picked.map((o) => o.label).join(delimiter) : placeholder}
        </span>
        <span class="select-caret" aria-hidden="true">▾</span>
      </button>
      {open && !disabled && (
        <ul class={fitViewport ? 'select-menu multi fit-viewport' : 'select-menu multi'} ref={menu} role="listbox" aria-label={ariaLabel} aria-multiselectable="true">
          {options.map((o) => {
            const on = values.includes(o.value);
            const unavailable = !on && values.length >= maxSelections;
            return (
              <li
                key={o.value}
                role="option"
                aria-selected={on}
                aria-disabled={unavailable || undefined}
                tabIndex={0}
                class={on ? 'select-opt on' : 'select-opt'}
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => toggle(o.value)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' || event.key === ' ') {
                    event.preventDefault();
                    toggle(o.value);
                  }
                }}
              >
                {/* 方框只是「看得见选了几项」的标记，点这一行任何地方都算点它 */}
                <span class={on ? 'select-box on' : 'select-box'} aria-hidden="true" />
                <span class="select-label">{o.label}</span>
                {o.hint ? <span class="select-hint">{o.hint}</span> : null}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
