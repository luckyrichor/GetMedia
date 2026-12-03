import './column-resize.css';

const TABLES = 'table, [data-column-resize-grid]';
const GRIP = 'column-resize-grip';

function header(table: HTMLElement): HTMLElement | null {
  if (table instanceof HTMLTableElement) return table.tHead?.rows[0] ?? table.tBodies[0]?.rows[0] ?? null;
  return table.querySelector<HTMLElement>('[data-column-resize-head]');
}

function cells(row: HTMLElement): HTMLElement[] {
  return Array.from(row.children).filter((node): node is HTMLElement =>
    node instanceof HTMLElement && getComputedStyle(node).display !== 'none');
}

function widths(table: HTMLElement, row: HTMLElement, columns: HTMLElement[]): number[] {
  if (table instanceof HTMLTableElement) return columns.map((cell) => cell.getBoundingClientRect().width);
  return getComputedStyle(row).gridTemplateColumns.split(' ').map(parseFloat);
}

function applyWidths(table: HTMLElement, sizes: number[]): void {
  const total = sizes.reduce((sum, size) => sum + size, 0);
  if (table instanceof HTMLTableElement) {
    let group = table.querySelector<HTMLTableColElement>(':scope > colgroup');
    if (!group) {
      group = document.createElement('colgroup');
      for (const _ of sizes) group.append(document.createElement('col'));
      table.insertBefore(group, table.tHead ?? table.tBodies[0] ?? null);
    }
    if (group.children.length !== sizes.length) return;
    table.style.tableLayout = 'fixed';
    table.style.width = '100%';
    Array.from(group.children).forEach((col, i) => {
      (col as HTMLElement).style.width = `${sizes[i]! / total * 100}%`;
    });
  } else {
    table.style.setProperty('--adjusted-columns', sizes.map((size) => `minmax(0, ${size}fr)`).join(' '));
  }
}

function addGrip(table: HTMLElement, cell: HTMLElement): void {
  const grip = document.createElement('span');
  const name = cell.textContent?.trim();
  grip.className = GRIP;
  grip.tabIndex = 0;
  grip.setAttribute('role', 'separator');
  grip.setAttribute('aria-orientation', 'vertical');
  grip.setAttribute('aria-label', name ? `调整「${name}」与右侧列的宽度` : '调整相邻列的宽度');
  grip.title = '拖动分隔线调整列宽，也可使用左右方向键';
  cell.classList.add('column-resize-anchor');
  cell.append(grip);

  function begin() {
    const row = header(table);
    if (!row) return null;
    const columns = cells(row);
    const index = columns.indexOf(cell);
    const sizes = widths(table, row, columns);
    if (index < 0 || sizes.length !== columns.length || index >= columns.length - 1
        || sizes.some((size) => !Number.isFinite(size) || size <= 0)) return null;
    const left = sizes[index]!;
    const right = sizes[index + 1]!;
    return (delta: number) => {
      const min = Math.min(38, left);
      const max = left + right - Math.min(38, right);
      sizes[index] = Math.min(max, Math.max(min, left + delta));
      sizes[index + 1] = left + right - sizes[index]!;
      applyWidths(table, sizes);
    };
  }

  let drag: { id: number; x: number; change: (delta: number) => void } | null = null;
  grip.addEventListener('pointerdown', (event) => {
    if (event.button !== 0 || drag) return;
    const change = begin();
    if (!change) return;
    event.preventDefault();
    event.stopPropagation();
    drag = { id: event.pointerId, x: event.clientX, change };
    grip.setPointerCapture(event.pointerId);
    grip.classList.add('is-dragging');
  });
  grip.addEventListener('pointermove', (event) => {
    if (drag?.id === event.pointerId) drag.change(event.clientX - drag.x);
  });
  grip.addEventListener('lostpointercapture', () => {
    drag = null;
    grip.classList.remove('is-dragging');
  });
  grip.addEventListener('click', (event) => event.stopPropagation());
  grip.addEventListener('keydown', (event) => {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
    event.preventDefault();
    event.stopPropagation();
    begin()?.((event.key === 'ArrowLeft' ? -1 : 1) * (event.shiftKey ? 24 : 8));
  });
}

function enhance(table: HTMLElement): void {
  const row = header(table);
  if (!row) return;
  const columns = cells(row);
  if (table instanceof HTMLTableElement && columns.some((cell) =>
    (cell as HTMLTableCellElement).colSpan !== 1 || (cell as HTMLTableCellElement).rowSpan !== 1)) return;
  const ends = new Set(columns.slice(0, -1));
  for (const cell of Array.from(row.children)) {
    if (!(cell instanceof HTMLElement)) continue;
    const grip = cell.querySelector(`:scope > .${GRIP}`);
    if (ends.has(cell)) {
      if (!grip) addGrip(table, cell);
    } else if (grip) {
      grip.remove();
      cell.classList.remove('column-resize-anchor');
    }
  }
}

/** Both app shells install this once, including lazily mounted and nested tables. */
export function enableColumnResize(root: HTMLElement): void {
  const scan = () => root.querySelectorAll<HTMLElement>(TABLES).forEach(enhance);
  const observer = new MutationObserver((records) => {
    const dirty = new Set<HTMLElement>();
    for (const record of records) {
      const target = record.target instanceof Element ? record.target : record.target.parentElement;
      const nearest = target?.closest<HTMLElement>(TABLES);
      if (nearest) dirty.add(nearest);
      for (const node of record.addedNodes) {
        if (!(node instanceof HTMLElement) || node.classList.contains(GRIP)) continue;
        if (node.matches(TABLES)) dirty.add(node);
        node.querySelectorAll<HTMLElement>(TABLES).forEach((table) => dirty.add(table));
      }
    }
    dirty.forEach((table) => { if (table.isConnected) enhance(table); });
  });
  observer.observe(root, { subtree: true, childList: true });
  window.addEventListener('resize', () => {
    for (const grid of root.querySelectorAll<HTMLElement>('[data-column-resize-grid]')) {
      const row = header(grid);
      const adjusted = grid.style.getPropertyValue('--adjusted-columns');
      if (row && adjusted && adjusted.split('fr)').length - 1 !== cells(row).length) {
        grid.style.removeProperty('--adjusted-columns');
      }
    }
    scan();
  });
  scan();
}
