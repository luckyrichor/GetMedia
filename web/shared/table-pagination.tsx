import { toChildArray, type ComponentChildren } from 'preact';
import { useEffect, useState } from 'preact/hooks';
import './table-pagination.css';

export const DEFAULT_TABLE_PAGE_SIZE = 5;

function useRowPage(total: number) {
  const [requested, setPage] = useState(1);
  const pages = Math.max(1, Math.ceil(total / DEFAULT_TABLE_PAGE_SIZE));
  const page = Math.min(requested, pages);
  useEffect(() => { setPage((current) => Math.min(current, pages)); }, [pages]);
  const offset = (page - 1) * DEFAULT_TABLE_PAGE_SIZE;
  return { page, pages, offset, setPage };
}

function PageControls({ page, pages, setPage, label }: ReturnType<typeof useRowPage> & { label: string }) {
  return (
    <nav class="table-pagination" aria-label={label}>
      <button type="button" disabled={page <= 1} onClick={() => setPage(page - 1)}>上一页</button>
      <span aria-live="polite">第 {page} / {pages} 页</span>
      <button type="button" disabled={page >= pages} onClick={() => setPage(page + 1)}>下一页</button>
    </nav>
  );
}

/** Each top-level child is one entry. A keyed Fragment can group a row with its expanded detail. */
export function PagedTableBody({ children, columns, label = '表格分页' }: {
  children: ComponentChildren;
  columns: number;
  label?: string;
}) {
  const rows = toChildArray(children);
  const paging = useRowPage(rows.length);
  return (
    <>
      <tbody>{rows.slice(paging.offset, paging.offset + DEFAULT_TABLE_PAGE_SIZE)}</tbody>
      {paging.pages > 1 && (
        <tfoot><tr><td colSpan={columns}><PageControls {...paging} label={label} /></td></tr></tfoot>
      )}
    </>
  );
}

export function PagedTableList({ children, label }: { children: ComponentChildren; label: string }) {
  const rows = toChildArray(children);
  const paging = useRowPage(rows.length);
  return (
    <>
      <ul class="plain tight">{rows.slice(paging.offset, paging.offset + DEFAULT_TABLE_PAGE_SIZE)}</ul>
      {paging.pages > 1 && <PageControls {...paging} label={label} />}
    </>
  );
}
