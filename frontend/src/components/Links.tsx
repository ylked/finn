import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { cls } from '../lib/format'

type Acc = { id: number; kind?: string | null }

/** Where an account leads: a person's or supplier's page for open items, else its entries (optionally a period). */
export function accountPath(a: Acc, period?: { start?: string | null; end?: string | null }): string {
  if (a.kind === 'receivable' || a.kind === 'payable') return `/open-items?account=${a.id}`
  const p = new URLSearchParams({ account_id: String(a.id) })
  if (period?.start) p.set('date_from', period.start)
  if (period?.end) p.set('date_to', period.end)
  return `/transactions?${p}`
}

/** An account name that opens the account. Not for use inside another button or link. */
export function AccountLink({ account, period, children, className = '' }: { account: Acc; period?: { start?: string | null; end?: string | null }; children: ReactNode; className?: string }) {
  return (
    <Link to={accountPath(account, period)} className={cls('hover:underline', className)} onClick={(e) => e.stopPropagation()}>
      {children}
    </Link>
  )
}
