import { useMutation, useQuery } from '@tanstack/react-query'
import { ArrowRightLeft, ArrowUpRight, Banknote, Bot, CircleHelp, CloudDownload, CreditCard, EyeOff, FileText, Flag, Landmark, Receipt, ScanLine, Store, User, Wallet, CheckCircle2, Link2, Lock, Paperclip, PenLine, Plus, Scale, Sparkles, Trash2, Unlink, UserPlus, Wand2, X } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../lib/api'
import { cents, cls, fmtDate, money, num, parseAmount } from '../lib/format'
import { accountLabel, useAccounts, useRefreshLedger } from '../lib/hooks'
import { TxHistory } from './History'
import { useI18n } from '../lib/i18n'
import type { Account, AccountKind, BankEntry, DocKind, Transaction } from '../lib/types'
import { AccountPicker } from './AccountPicker'
import { AccountLink, accountPath } from './Links'
import { DocList } from './Docs'
import { TxInvoice } from './Invoice'
import { MerchantLogo, MerchantPicker, TxMerchant, useRefreshMerchants } from './Merchant'
import { Badge, Field, Money, Segmented, Sheet, useToast } from './ui'

const PAYMENT = ['bank', 'credit_card', 'cash']

/** Point of view of a list filtered on an account (with its sub-accounts): amounts are that account's movement. */
export type TxView = { ids: Set<number>; flip: boolean }

export function useTxView(accountId: number | null): TxView | undefined {
  const { accounts, byId } = useAccounts()
  return useMemo(() => {
    const a = accountId ? byId.get(accountId) : undefined
    if (!a) return undefined
    const ids = new Set([a.id])
    for (let grew = true; grew; ) {
      grew = false
      for (const x of accounts) if (x.parent_id != null && ids.has(x.parent_id) && !ids.has(x.id)) { ids.add(x.id); grew = true }
    }
    // a category is seen like everywhere else: spending -, income +
    return { ids, flip: a.type === 'expense' || a.type === 'income' }
  }, [accountId, accounts, byId])
}

const payLine = (tx: Transaction) => tx.lines.find((l) => l.bank_entry_id) ?? tx.lines.find((l) => PAYMENT.includes(l.account_kind ?? ''))

/**
 * Money moved between one's own accounts, neither spent nor earned: bank/card/cash to each other, or
 * paying an invoice already counted as an expense (bank -> payable). Shown without a direction.
 */
export function isTransfer(tx: Transaction): boolean {
  const own = (l: Transaction['lines'][number]) => !!l.bank_entry_id || PAYMENT.includes(l.account_kind ?? '')
  return tx.lines.length >= 2 && tx.lines.some(own) && tx.lines.every((l) => own(l) || l.account_kind === 'payable')
}

const PL = ['expense', 'income']

/** Lines of the entry on the viewed account, when the entry also touches other accounts. */
function viewLines(tx: Transaction, view?: TxView) {
  if (!view) return null
  const own = tx.lines.filter((l) => view.ids.has(l.account_id))
  return own.length && own.length < tx.lines.length ? own : null
}

/**
 * Signed amount shown for an entry: + money in, - money out.
 * In an account's list, it is that account's movement. Elsewhere, the bank/card side; a transfer between
 * one's own accounts has no direction there and is given unsigned (see `isTransfer`).
 */
export function txAmount(tx: Transaction, view?: TxView): number {
  const own = viewLines(tx, view)
  if (own) {
    const s = own.reduce((a, l) => a + num(l.amount), 0)
    return view!.flip ? -s : s
  }
  if (isTransfer(tx)) return positive(tx)
  const pay = payLine(tx)
  if (pay) return num(pay.amount)
  // no money moved yet (an invoice booked, an accrual…): what it does to the result, spending - and income +
  const pl = tx.lines.filter((l) => PL.includes(l.account_type ?? ''))
  if (pl.length) return -pl.reduce((s, l) => s + num(l.amount), 0)
  return positive(tx)
}

const positive = (tx: Transaction) => tx.lines.filter((l) => num(l.amount) > 0).reduce((s, l) => s + num(l.amount), 0)

/** Entries shown without + / - nor color: transfers, and moves with neither money nor result involved. */
export function isNeutral(tx: Transaction): boolean {
  return isTransfer(tx) || (!payLine(tx) && !tx.lines.some((l) => PL.includes(l.account_type ?? '')))
}

export function counterLabel(tx: Transaction, view?: TxView): string {
  const own = viewLines(tx, view)
  if (!own && isTransfer(tx)) {
    const names = (pos: boolean) => tx.lines.filter((l) => num(l.amount) > 0 === pos).map((l) => l.account_name).join(', ')
    return `${names(false)} → ${names(true)}`
  }
  const pay = payLine(tx)
  const pl = tx.lines.filter((l) => PL.includes(l.account_type ?? ''))
  // without a money side (an invoice booked…), the categories say what it is
  const others = own ? tx.lines.filter((l) => !own.includes(l)) : pay ? tx.lines.filter((l) => l !== pay) : pl.length ? pl : tx.lines
  if (others.length === 1) return `${others[0].account_code} ${others[0].account_name}`
  return others.map((l) => l.account_code).join(' · ')
}

const kindIcons: Partial<Record<AccountKind, typeof Landmark>> = { bank: Landmark, credit_card: CreditCard, cash: Wallet }

/** Icon for an entry without merchant, from what it is: person, transfer, income, to classify… */
export function TxIcon({ tx }: { tx: Transaction }) {
  const { t } = useI18n()
  const { byId } = useAccounts()
  const kinds = tx.lines.map((l) => l.account_kind)
  const types = tx.lines.map((l) => byId.get(l.account_id)?.type)
  const pay = payLine(tx)
  let Icon = (pay && kindIcons[pay.account_kind as AccountKind]) || Receipt
  let label = ''
  if (tx.source === 'opening') [Icon, label] = [Flag, t('source_opening')]
  else if (tx.invoice || tx.source === 'invoice') [Icon, label] = [FileText, t('invoice')]
  else if (kinds.includes('receivable')) [Icon, label] = [User, t('person')]
  else if (kinds.includes('suspense')) [Icon, label] = [CircleHelp, t('state_unclassified')]
  else if (types.includes('income')) [Icon, label] = [Banknote, t('income')]
  else if (!types.includes('expense') && tx.lines.length > 1) [Icon, label] = [ArrowRightLeft, t('transfer')]
  else if (types.includes('expense') && !pay) Icon = Receipt
  return (
    <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-slate-100 text-slate-500 dark:bg-slate-800 dark:text-slate-400" title={label || undefined}>
      <Icon className="h-4 w-4" />
    </span>
  )
}

export function StateBadge({ tx }: { tx: Transaction }) {
  const { t } = useI18n()
  if (tx.ai_status === 'pending') return <Badge color="violet"><Bot className="h-3 w-3" /> IA</Badge>
  if (tx.state === 'auto') return <Badge color="amber"><Sparkles className="h-3 w-3" /> {t('state_auto')}</Badge>
  if (tx.state === 'unclassified') return <Badge color="red">{t('state_unclassified')}</Badge>
  return null
}

/** `raw`: title with the statement name ("Migros M Central") instead of the merchant, e.g. on a merchant's page. */
/** `grouped`: listed under a date heading, so the date is left out on phones. */
export function TxRow({ tx, onClick, selected, onSelect, raw = false, view, grouped = false }: { tx: Transaction; onClick?: () => void; selected?: boolean; onSelect?: (v: boolean) => void; raw?: boolean; view?: TxView; grouped?: boolean }) {
  const { t, locale } = useI18n()
  const amt = txAmount(tx, view)
  const neutral = !viewLines(tx, view) && isNeutral(tx)
  return (
    <div className="flex items-center gap-3 px-3 py-2.5 hover:bg-slate-50 dark:hover:bg-slate-800/50 md:px-4">
      {onSelect && <input type="checkbox" className="h-4 w-4 accent-brand-700" checked={!!selected} onChange={(e) => onSelect(e.target.checked)} />}
      <button className="flex min-w-0 flex-1 items-center gap-3 text-left" onClick={onClick}>
        <div className={cls('w-10 shrink-0 text-xs leading-tight text-slate-500 tnum dark:text-slate-400', grouped && 'hidden sm:block')}>{fmtDate(tx.date, locale).slice(0, 5)}</div>
        {tx.merchant ? <MerchantLogo m={tx.merchant} /> : <TxIcon tx={tx} />}
        <div className="min-w-0 flex-1">
          <div className="truncate text-sm font-medium">{(raw ? null : tx.merchant?.name) || tx.counterparty || tx.description}</div>
          <div className="flex items-center gap-1.5 truncate text-xs text-slate-500 dark:text-slate-400">
            <StateBadge tx={tx} />
            {tx.receipts.length > 0 && <Paperclip className="h-3 w-3 shrink-0" />}
            {tx.invoice && <FileText className="h-3 w-3 shrink-0" />}
            {tx.stats_hidden && <EyeOff className="h-3 w-3 shrink-0" />}
            {tx.source === 'feed' && <span title={t('source_feed')}><CloudDownload className="h-3 w-3 shrink-0" /></span>}
            {(tx.source === 'manual' || tx.source === 'receipt') && <span title={t(`source_${tx.source}`)}>{tx.source === 'manual' ? <PenLine className="h-3 w-3 shrink-0" /> : <ScanLine className="h-3 w-3 shrink-0" />}</span>}
            {!tx.reconciled && tx.reconcilable && !tx.off_statement && tx.source !== 'bank' && tx.source !== 'csv' && <span title={t('not_reconciled')}><Link2 className="h-3 w-3 shrink-0 text-amber-500" /></span>}
            <span className="truncate">{counterLabel(tx, view)}</span>
          </div>
        </div>
        <Money value={amt} sign={!neutral} colored={!neutral} className="text-sm font-medium" />
      </button>
    </div>
  )
}

// ------------------------------------------------------------------ editor
type EditLine = { key: string; account_id: number | null; debit: string; credit: string; memo: string; bank_entry_id: number | null; orig_amount?: string | null; orig_currency?: string | null }

let keySeq = 0
const k = () => `l${++keySeq}`

function toEdit(tx: Transaction): EditLine[] {
  return tx.lines.map((l) => ({
    key: k(),
    account_id: l.account_id,
    debit: num(l.amount) > 0 ? cents(num(l.amount)) : '',
    credit: num(l.amount) < 0 ? cents(-num(l.amount)) : '',
    memo: l.memo ?? '',
    bank_entry_id: l.bank_entry_id ?? null,
    orig_amount: l.orig_amount,
    orig_currency: l.orig_currency,
  }))
}

function lineAmount(l: EditLine): number {
  return (parseAmount(l.debit) ?? 0) - (parseAmount(l.credit) ?? 0)
}

export function TxEditor({ tx, onDone, compact = false }: { tx: Transaction; onDone?: (tx: Transaction | null) => void; compact?: boolean }) {
  const { t, locale } = useI18n()
  const toast = useToast()
  const refresh = useRefreshLedger()
  const { byId } = useAccounts()
  const [date, setDate] = useState(tx.date)
  const [description, setDescription] = useState(tx.description)
  const [counterparty, setCounterparty] = useState(tx.counterparty ?? '')
  const [notes, setNotes] = useState(tx.notes ?? '')
  const [lines, setLines] = useState<EditLine[]>(() => toEdit(tx))
  const [sheet, setSheet] = useState<null | 'person' | 'rule' | 'match'>(null)

  useEffect(() => {
    setDate(tx.date)
    setDescription(tx.description)
    setCounterparty(tx.counterparty ?? '')
    setNotes(tx.notes ?? '')
    setLines(toEdit(tx))
  }, [tx.id, tx.updated_at]) // eslint-disable-line react-hooks/exhaustive-deps

  const diff = useMemo(() => Math.round(lines.reduce((s, l) => s + lineAmount(l), 0) * 100) / 100, [lines])
  const anySuspense = lines.some((l) => l.account_id && byId.get(l.account_id)?.kind === 'suspense')
  const valid = diff === 0 && lines.length >= 2 && lines.every((l) => l.account_id && lineAmount(l) !== 0)
  const locked = tx.source === 'opening'
  const payLine = lines.find((l) => l.bank_entry_id) ?? lines.find((l) => l.account_id && PAYMENT.includes(byId.get(l.account_id)?.kind ?? ''))
  // a bank/card/cash side without its statement line yet (e.g. the other half of a transfer)
  const canLink = !locked && tx.lines.some((l) => !l.bank_entry_id && PAYMENT.includes(l.account_kind ?? ''))

  const upd = (key: string, patch: Partial<EditLine>) => setLines((ls) => ls.map((l) => (l.key === key ? { ...l, ...patch } : l)))
  const setAmount = (key: string, side: 'debit' | 'credit', v: string) => upd(key, side === 'debit' ? { debit: v, credit: '' } : { credit: v, debit: '' })
  const addLine = () =>
    setLines((ls) => [...ls, { key: k(), account_id: null, debit: diff < 0 ? cents(-diff) : '', credit: diff > 0 ? cents(diff) : '', memo: '', bank_entry_id: null }])
  const absorb = (key: string) =>
    setLines((ls) =>
      ls.map((l) => {
        if (l.key !== key) return l
        const n = lineAmount(l) - diff
        return { ...l, debit: n > 0 ? cents(n) : '', credit: n < 0 ? cents(-n) : '' }
      }),
    )

  const save = useMutation({
    mutationFn: (confirm: boolean) =>
      api.put<Transaction>(`/api/transactions/${tx.id}`, {
        date,
        description,
        counterparty: counterparty || null,
        notes: notes || null,
        confirm,
        lines: lines.map((l) => ({ account_id: l.account_id, amount: cents(lineAmount(l)), memo: l.memo || null, bank_entry_id: l.bank_entry_id, orig_amount: l.orig_amount ?? null, orig_currency: l.orig_currency ?? null })),
      }),
    onSuccess: (r) => {
      toast(t('saved'))
      refresh()
      onDone?.(r)
    },
    onError: (e) => toast(String((e as Error).message), 'error'),
  })

  const action = useMutation({
    mutationFn: async (a: 'reclassify' | 'delete' | { unlink: number } | { link: [number, number] }) => {
      if (a === 'reclassify') return api.post<Transaction>(`/api/transactions/${tx.id}/reclassify`)
      if (a === 'delete') return api.del(`/api/transactions/${tx.id}`).then(() => null)
      if ('unlink' in a) return api.post<Transaction>(`/api/transactions/${tx.id}/lines/${a.unlink}/unlink`)
      return api.post<Transaction>(`/api/bank-entries/${a.link[0]}/link/${a.link[1]}`)
    },
    onSuccess: (r) => {
      refresh()
      setSheet(null)
      onDone?.(r as Transaction | null)
    },
    onError: (e) => toast(String((e as Error).message), 'error'),
  })

  const uploadDocs = (files: File[], kind: DocKind) => {
    const fd = new FormData()
    Array.from(files).forEach((f) => fd.append('files', f))
    fd.append('transaction_id', String(tx.id))
    fd.append('kind', kind)
    return api.post('/api/receipts', fd)
  }
  const hide = useMutation({
    mutationFn: (hidden: boolean) => api.post('/api/transactions/stats-hidden', { ids: [tx.id], hidden }),
    onSuccess: (_, hidden) => { toast(hidden ? t('stats_hidden_on') : t('stats_hidden_off')); refresh() },
    onError: (e) => toast(String((e as Error).message), 'error'),
  })
  const offStatement = useMutation({
    mutationFn: (value: boolean) => api.put(`/api/transactions/${tx.id}/off-statement`, { value }),
    onSuccess: () => refresh(),
    onError: (e) => toast(String((e as Error).message), 'error'),
  })
  const isExpense = tx.lines.some((l) => byId.get(l.account_id)?.type === 'expense' && num(l.amount) > 0)

  const bankEntries = tx.bank_entries ?? []

  return (
    <div className="space-y-4">
      {/* header info */}
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <Badge>{t(`source_${tx.source}`)}</Badge>
        <StateBadge tx={tx} />
        {tx.state === 'confirmed' && <Badge color="green"><CheckCircle2 className="h-3 w-3" /> {t('state_confirmed')}</Badge>}
        {tx.reconcilable && (tx.off_statement
          ? <button onClick={() => offStatement.mutate(false)} title={t('checks_off_help')}><Badge color="gray">{t('checks_off')} ✕</Badge></button>
          : tx.reconciled ? <Badge color="blue"><Link2 className="h-3 w-3" /> {t('reconciled')}</Badge>
          : <>
              <Badge color="amber">{t('not_reconciled')}</Badge>
              <button className="text-slate-500 dark:text-slate-400 underline" onClick={() => offStatement.mutate(true)} title={t('checks_off_help')}>{t('checks_off')}</button>
            </>)}
        <span className="text-slate-400">#{tx.id}</span>
      </div>

      {tx.ai_reason && (
        <div className="flex gap-2 rounded-xl bg-violet-50 p-3 text-sm text-violet-900 dark:bg-violet-950/50 dark:text-violet-200">
          <Bot className="mt-0.5 h-4 w-4 shrink-0" />
          <div>
            {tx.ai_reason}
            {tx.ai_confidence != null && <span className="ml-2 text-xs opacity-70">({t('confidence')} {Math.round(tx.ai_confidence * 100)}%)</span>}
          </div>
        </div>
      )}
      {tx.ai_status === 'pending' && <div className="text-sm text-violet-600">{t('ai_pending')}</div>}

      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Field label={t('date')}>
          <input type="date" className="input" value={date} onChange={(e) => setDate(e.target.value)} disabled={locked} />
        </Field>
        <Field label={t('counterparty')} className="md:col-span-1">
          <input className="input" value={counterparty} onChange={(e) => setCounterparty(e.target.value)} disabled={locked} />
        </Field>
        <Field label={t('description')} className="col-span-2">
          <input className="input" value={description} onChange={(e) => setDescription(e.target.value)} disabled={locked} />
        </Field>
      </div>

      {!locked && <TxMerchant tx={tx} />}

      {/* lines */}
      <div>
        <div className="mb-2 flex items-center justify-between">
          <div className="label mb-0">{t('lines')}</div>
          <div className={cls('text-xs font-medium', diff === 0 ? 'text-emerald-600' : 'text-red-600')}>
            {diff === 0 ? `✓ ${t('balanced')}` : t('unbalanced_by', { v: money(diff) })}
          </div>
        </div>
        <div className="space-y-2">
          <div className="hidden grid-cols-[1fr_7rem_7rem_2rem] gap-2 px-1 text-xs text-slate-500 dark:text-slate-400 md:grid">
            <span>{t('account')}</span>
            <span className="text-right">{t('debit')}</span>
            <span className="text-right">{t('credit')}</span>
            <span />
          </div>
          {lines.map((l) => {
            const isLocked = !!l.bank_entry_id || locked
            return (
              <div key={l.key} className={cls('rounded-xl p-2 md:p-1', isLocked ? 'bg-slate-50 dark:bg-slate-800/50' : 'ring-1 ring-slate-200 dark:ring-slate-800 md:ring-0')}>
                <div className="grid grid-cols-2 gap-2 md:grid-cols-[1fr_7rem_7rem_2rem] md:items-center">
                  <div className="col-span-2 md:col-span-1">
                    {isLocked ? (
                      <div className="flex items-center gap-2 px-2 py-2 text-sm">
                        <Lock className="h-3.5 w-3.5 text-slate-400" />
                        {l.account_id && byId.get(l.account_id)
                          ? <AccountLink account={byId.get(l.account_id)!} className="truncate">{accountLabel(byId.get(l.account_id))}</AccountLink>
                          : <span className="truncate">{accountLabel(undefined)}</span>}
                      </div>
                    ) : (
                      <div className="flex items-center gap-1">
                        <AccountPicker className="min-w-0 flex-1" value={l.account_id} onChange={(id) => upd(l.key, { account_id: id })} />
                        {l.account_id && byId.get(l.account_id) && (
                          <Link to={accountPath(byId.get(l.account_id)!)} title={t('open_account')} aria-label={t('open_account')} className="btn-ghost shrink-0 p-2">
                            <ArrowUpRight className="h-4 w-4" />
                          </Link>
                        )}
                      </div>
                    )}
                  </div>
                  <input inputMode="decimal" className="input text-right tnum" placeholder={t('debit')} value={l.debit} disabled={isLocked} onChange={(e) => setAmount(l.key, 'debit', e.target.value)} />
                  <input inputMode="decimal" className="input text-right tnum" placeholder={t('credit')} value={l.credit} disabled={isLocked} onChange={(e) => setAmount(l.key, 'credit', e.target.value)} />
                  {/* actions, when there are any on phones (the column stays on larger screens) */}
                  <div className={cls('col-span-2 flex justify-end gap-1 md:col-span-1', (isLocked || (diff === 0 && lines.length <= 2)) && 'hidden md:flex')}>
                    {!isLocked && diff !== 0 && (
                      <button type="button" title="=" className="btn-ghost p-1.5" onClick={() => absorb(l.key)}>
                        <Scale className="h-4 w-4" />
                      </button>
                    )}
                    {!isLocked && lines.length > 2 && (
                      <button type="button" className="btn-ghost p-1.5 text-red-500" onClick={() => setLines((ls) => ls.filter((x) => x.key !== l.key))}>
                        <Trash2 className="h-4 w-4" />
                      </button>
                    )}
                  </div>
                </div>
                {!compact && !isLocked && (
                  <input className="input mt-2 py-1.5 text-sm md:mt-1" placeholder={t('memo')} value={l.memo} onChange={(e) => upd(l.key, { memo: e.target.value })} />
                )}
                {isLocked && l.orig_amount && (
                  <div className="px-2 pt-1 text-xs text-slate-500 dark:text-slate-400">
                    {money(l.orig_amount)} {l.orig_currency}
                  </div>
                )}
              </div>
            )
          })}
        </div>
        {!locked && (
          <div className="mt-2 flex flex-wrap gap-2">
            <button type="button" className="btn-secondary" onClick={addLine}>
              <Plus className="h-4 w-4" /> {t('split')}
            </button>
            {payLine && (
              <button type="button" className="btn-secondary" onClick={() => setSheet('person')}>
                <UserPlus className="h-4 w-4" /> {t('advance_for')}
              </button>
            )}
            {payLine && (
              <button type="button" className="btn-secondary" onClick={() => setSheet('rule')}>
                <Wand2 className="h-4 w-4" /> {t('make_rule')}
              </button>
            )}
          </div>
        )}
      </div>

      {!compact && (
        <Field label={t('notes')}>
          <textarea className="input min-h-[4rem]" value={notes} onChange={(e) => setNotes(e.target.value)} disabled={locked} />
        </Field>
      )}

      {/* save */}
      {!locked && (
        <div className="sticky -bottom-4 z-10 -mx-4 flex flex-wrap gap-2 border-t border-slate-100 bg-white px-4 pb-4 pt-3 dark:border-slate-800 dark:bg-slate-900/95 md:static md:mx-0 md:border-0 md:bg-transparent md:p-0">
          <button className="btn-primary flex-1 md:flex-none" disabled={!valid || anySuspense || save.isPending} onClick={() => save.mutate(true)}>
            <CheckCircle2 className="h-4 w-4" /> {t('save_confirm')}
          </button>
          <button className="btn-secondary" disabled={!valid || save.isPending} onClick={() => save.mutate(false)}>
            {t('save_draft')}
          </button>
        </div>
      )}

      {/* statement details */}
      {!compact && bankEntries.length > 0 && (
        <div className="rounded-xl bg-slate-50 p-3 text-sm dark:bg-slate-800/50">
          <div className="label">{t('bank_details')}</div>
          {bankEntries.map((be) => (
            <div key={be.id} className="space-y-0.5 text-xs text-slate-600 dark:text-slate-300">
              <div className="flex justify-between gap-2">
                <span>{fmtDate(be.booking_date, locale)}{be.value_date && be.value_date !== be.booking_date && ` (val. ${fmtDate(be.value_date, locale)})`}</span>
                <Money value={be.amount} sign colored />
              </div>
              {be.counterparty && <div className="font-medium">{be.counterparty}{be.counterparty_iban && ` · ${be.counterparty_iban}`}</div>}
              <div className="break-words">{be.description}</div>
              {be.remittance_info && <div className="break-words">{be.remittance_info}</div>}
              <div className="text-slate-400">{be.tx_code} · {be.bank_ref}</div>
              {((tx.source !== 'bank' && tx.source !== 'csv') || tx.lines.filter((l) => l.bank_entry_id).length > 1) && (
                <button className="btn-ghost mt-1 px-2 py-1 text-xs" title={t('unlink_help')} onClick={() => { const ln = tx.lines.find((l) => l.bank_entry_id === be.id); if (ln?.id && confirm(t('unlink_help'))) action.mutate({ unlink: ln.id }) }}>
                  <Unlink className="h-3.5 w-3.5" /> {t('unlink')}
                </button>
              )}
            </div>
          ))}
        </div>
      )}

      {/* invoice this entry records or pays */}
      {!compact && <TxInvoice tx={tx} onChanged={refresh} />}
      {!compact && <TxHistory txId={tx.id} />}

      {/* documents: receipt, invoice, proof of payment... */}
      {!compact && (
        <div>
          <div className="label">{t('documents')}</div>
          <DocList docs={tx.receipts} upload={uploadDocs} onChanged={refresh} />
          {canLink && (
            <button className="btn-ghost text-sm" onClick={() => setSheet('match')}>
              <Link2 className="h-4 w-4" /> {t('find_statement')}
            </button>
          )}
        </div>
      )}

      {/* secondary actions */}
      {!compact && !locked && (
        <div className="flex flex-wrap gap-2 border-t border-slate-100 pt-3 dark:border-slate-800">
          {payLine && (tx.source === 'bank' || tx.source === 'csv') && (
            <button className="btn-ghost text-sm" onClick={() => action.mutate('reclassify')} disabled={action.isPending}>
              <Bot className="h-4 w-4" /> {t('reclassify_ai')}
            </button>
          )}
          {isExpense && (
            <button className="btn-ghost text-sm" title={t('stats_hidden_help')} onClick={() => hide.mutate(!tx.stats_hidden)} disabled={hide.isPending}>
              <EyeOff className="h-4 w-4" /> {tx.stats_hidden ? t('stats_show') : t('stats_hide')}
            </button>
          )}
          {!tx.lines.some((l) => l.bank_entry_id) && (
            <button className="btn-danger text-sm" onClick={() => confirm(t('delete_tx_confirm')) && action.mutate('delete')}>
              <Trash2 className="h-4 w-4" /> {t('delete')}
            </button>
          )}
        </div>
      )}

      <PersonSheet
        open={sheet === 'person'}
        onClose={() => setSheet(null)}
        lines={lines}
        payKey={payLine?.key}
        onApply={(ls) => {
          setLines(ls)
          setSheet(null)
        }}
      />
      {sheet === 'rule' && <RuleSheet tx={tx} lines={lines} payKey={payLine?.key} onClose={() => setSheet(null)} />}
      {sheet === 'match' && <MatchSheet tx={tx} onClose={() => setSheet(null)} onLink={(be, line) => action.mutate({ link: [be, line] })} />}
    </div>
  )
}

function PersonSheet({ open, onClose, lines, payKey, onApply }: { open: boolean; onClose: () => void; lines: EditLine[]; payKey?: string; onApply: (ls: EditLine[]) => void }) {
  const { t } = useI18n()
  const toast = useToast()
  const refresh = useRefreshLedger()
  const pay = lines.find((l) => l.key === payKey)
  const total = pay ? -lineAmount(pay) : 0 // >0 = I paid
  const [person, setPerson] = useState<number | null>(null)
  const [newName, setNewName] = useState('')
  const [share, setShare] = useState('')
  useEffect(() => {
    if (open) setShare(cents(Math.abs(total)))
  }, [open, total])

  const createPerson = useMutation({
    mutationFn: () => api.post<Account>('/api/accounts/persons', { name: newName }),
    onSuccess: (a) => {
      refresh()
      setPerson(a.id)
      setNewName('')
    },
    onError: (e) => toast(String((e as Error).message), 'error'),
  })

  const apply = () => {
    const s = parseAmount(share)
    if (!person || !s) return
    const signed = total > 0 ? s : -s // debit receivable when I paid; credit when I received
    const others = lines.filter((l) => l.key !== payKey && !l.bank_entry_id)
    let remaining = s
    const out: EditLine[] = []
    for (const l of lines) {
      if (!others.includes(l) || remaining <= 0) {
        out.push(l)
        continue
      }
      const a = lineAmount(l)
      const cut = Math.min(Math.abs(a), remaining)
      remaining = Math.round((remaining - cut) * 100) / 100
      const left = Math.sign(a) * (Math.abs(a) - cut)
      if (Math.abs(left) >= 0.005) out.push({ ...l, debit: left > 0 ? cents(left) : '', credit: left < 0 ? cents(-left) : '' })
    }
    out.push({ key: k(), account_id: person, debit: signed > 0 ? cents(signed) : '', credit: signed < 0 ? cents(-signed) : '', memo: '', bank_entry_id: null })
    onApply(out)
  }

  return (
    <Sheet open={open} onClose={onClose} title={t('advance_for')}>
      <p className="mb-3 text-sm text-slate-500 dark:text-slate-400">{t('advance_help')}</p>
      <div className="space-y-3">
        <Field label={t('person')}>
          <AccountPicker value={person} onChange={(id) => setPerson(id)} kinds={['receivable']} />
        </Field>
        <div className="flex gap-2">
          <input className="input" placeholder={t('new_person')} value={newName} onChange={(e) => setNewName(e.target.value)} />
          <button className="btn-secondary" disabled={!newName.trim() || createPerson.isPending} onClick={() => createPerson.mutate()}>
            <UserPlus className="h-4 w-4" />
          </button>
        </div>
        <Field label={t('share_for_person')}>
          <input inputMode="decimal" className="input text-right" value={share} onChange={(e) => setShare(e.target.value)} />
        </Field>
        <button className="btn-primary w-full" disabled={!person || !parseAmount(share)} onClick={apply}>
          {t('apply')}
        </button>
      </div>
    </Sheet>
  )
}

function RuleSheet({ tx, lines, payKey, onClose }: { tx: Transaction; lines: EditLine[]; payKey?: string; onClose: () => void }) {
  const { t } = useI18n()
  const toast = useToast()
  const pay = lines.find((l) => l.key === payKey)
  const others = lines.filter((l) => l.key !== payKey)
  const [pattern, setPattern] = useState((tx.counterparty || tx.description).slice(0, 40))
  const [target, setTarget] = useState<number | null>(others.length === 1 ? others[0].account_id : null)
  const [direction, setDirection] = useState<'any' | 'in' | 'out'>(pay && lineAmount(pay) > 0 ? 'in' : 'out')
  const [confirmDirect, setConfirmDirect] = useState(false)
  const m = useMutation({
    mutationFn: () => api.post(`/api/transactions/${tx.id}/rule`, { pattern, target_account_id: target, direction, confirm: confirmDirect }),
    onSuccess: () => {
      toast(t('rule_created'))
      onClose()
    },
    onError: (e) => toast(String((e as Error).message), 'error'),
  })
  return (
    <Sheet open onClose={onClose} title={t('make_rule')}>
      <div className="space-y-3">
        <Field label={t('rule_pattern')}>
          <input className="input" value={pattern} onChange={(e) => setPattern(e.target.value)} />
        </Field>
        <Field label={t('account')}>
          <AccountPicker value={target} onChange={(id) => setTarget(id)} />
        </Field>
        <Field label={t('direction')}>
          <select className="input" value={direction} onChange={(e) => setDirection(e.target.value as 'any')}>
            <option value="any">{t('dir_any')}</option>
            <option value="in">{t('dir_in')}</option>
            <option value="out">{t('dir_out')}</option>
          </select>
        </Field>
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" className="accent-brand-700" checked={confirmDirect} onChange={(e) => setConfirmDirect(e.target.checked)} /> {t('auto_confirm')}
        </label>
        <button className="btn-primary w-full" disabled={!target || pattern.trim().length < 2 || m.isPending} onClick={() => m.mutate()}>
          {t('create')}
        </button>
      </div>
    </Sheet>
  )
}

type MatchCandidates = { line_id: number; account_code: string; account_name: string; entries: (BankEntry & { merge_with: { id: number; description: string; date: string } | null })[] }[]

function MatchSheet({ tx, onClose, onLink }: { tx: Transaction; onClose: () => void; onLink: (beId: number, lineId: number) => void }) {
  const { t, locale } = useI18n()
  const q = useQuery({
    queryKey: ['match', tx.id],
    queryFn: () => api.get<MatchCandidates>(`/api/transactions/${tx.id}/match-candidates`),
  })
  return (
    <Sheet open onClose={onClose} title={t('candidates')}>
      {q.isLoading && <div className="py-6 text-center text-slate-400">{t('loading')}</div>}
      {q.data && !q.data.length && <p className="text-sm text-slate-500 dark:text-slate-400">{t('no_candidates')}</p>}
      {q.data?.map((x) => (
        <div key={x.line_id} className="mb-3">
          {q.data.length > 1 && <div className="label">{x.account_code} {x.account_name}</div>}
          {x.entries.map((e) => (
            <div key={e.id} className="flex items-center gap-3 border-b border-slate-100 py-2 text-sm dark:border-slate-800">
              <div className="min-w-0 flex-1">
                <div className="truncate font-medium">{e.counterparty || e.description}</div>
                <div className="truncate text-xs text-slate-500 dark:text-slate-400">{fmtDate(e.booking_date, locale)} · {e.description}</div>
                {e.merge_with && <div className="text-xs text-amber-700 dark:text-amber-400">{t('link_merges', { id: e.merge_with.id })}</div>}
              </div>
              <Money value={e.amount} sign colored />
              <button className="btn-primary px-2.5 py-1 text-xs" onClick={() => onLink(e.id, x.line_id)}>
                {t('link')}
              </button>
            </div>
          ))}
        </div>
      ))}
    </Sheet>
  )
}

export function TxSheet({ id, onClose }: { id: number | null; onClose: () => void }) {
  const { t } = useI18n()
  const q = useQuery({ queryKey: ['transaction', id], queryFn: () => api.get<Transaction>(`/api/transactions/${id}`), enabled: !!id })
  return (
    <Sheet open={!!id} onClose={onClose} title={q.data ? q.data.counterparty || q.data.description : t('tx_detail')} wide>
      {q.data ? <TxEditor tx={q.data} onDone={(r) => (r === null || r?.state === 'confirmed' ? onClose() : q.refetch())} /> : <div className="py-10 text-center text-slate-400">{t('loading')}</div>}
      {q.data && (
        <div className="mt-3 text-right">
          <Link to={`/transactions/${q.data.id}`} className="text-xs text-slate-400 underline">#{q.data.id}</Link>
        </div>
      )}
    </Sheet>
  )
}

// ------------------------------------------------------------------ multi-selection
/** Selection state for lists of entries. */
export function useSelection() {
  const [active, setActive] = useState(false)
  const [ids, setIds] = useState<Set<number>>(new Set())
  const toggle = (id: number, on?: boolean) =>
    setIds((s) => {
      const n = new Set(s)
      if (on ?? !n.has(id)) n.add(id)
      else n.delete(id)
      return n
    })
  const stop = () => {
    setActive(false)
    setIds(new Set())
  }
  return { active, start: () => setActive(true), stop, ids, toggle, setIds, has: (id: number) => ids.has(id) }
}
export type Selection = ReturnType<typeof useSelection>

/** Floating bar shown while selecting: count, select all, move to another account. */
export function BulkBar({ sel, allIds }: { sel: Selection; allIds: number[] }) {
  const { t } = useI18n()
  const [moving, setMoving] = useState(false)
  const [pickMerchant, setPickMerchant] = useState(false)
  const toast = useToast()
  const refresh = useRefreshMerchants()
  const setMerchant = useMutation({
    mutationFn: (c: { merchant_id: number } | { name: string } | { none: true }) =>
      api.post<{ updated: number }>('/api/transactions/bulk-merchant', {
        ids: [...sel.ids],
        merchant_id: 'merchant_id' in c ? c.merchant_id : null,
        name: 'name' in c ? c.name : null,
      }),
    onSuccess: (r) => {
      refresh()
      toast(t('bulk_done', { n: r.updated }))
      setPickMerchant(false)
      sel.stop()
    },
    onError: (e) => toast(String((e as Error).message), 'error'),
  })
  const refreshLedger = useRefreshLedger()
  const hideMany = useMutation({
    mutationFn: () => api.post<{ updated: number }>('/api/transactions/stats-hidden', { ids: [...sel.ids], hidden: true }),
    onSuccess: (r) => {
      refreshLedger()
      toast(t('bulk_hidden', { n: r.updated }))
      sel.stop()
    },
    onError: (e) => toast(String((e as Error).message), 'error'),
  })
  if (!sel.active) return null
  const all = allIds.length > 0 && allIds.every((id) => sel.ids.has(id))
  return (
    <>
      <div className="pb-safe fixed inset-x-0 bottom-16 z-40 px-3 md:bottom-6 md:left-60 md:px-8">
        <div className="mx-auto flex max-w-3xl items-center gap-2 rounded-2xl bg-slate-900 p-2 pl-4 text-white shadow-xl dark:bg-slate-100 dark:text-slate-900">
          <span className="min-w-0 flex-1 truncate text-sm font-medium">{t('n_selected', { n: sel.ids.size })}</span>
          <button className="rounded-lg px-2 py-1.5 text-sm opacity-80 hover:opacity-100" onClick={() => sel.setIds(all ? new Set() : new Set(allIds))}>
            {all ? t('select_none') : t('select_all')}
          </button>
          <button className="btn-secondary px-3 text-slate-900" aria-label={t('merchant')} title={t('merchant')} disabled={!sel.ids.size} onClick={() => setPickMerchant(true)}>
            <Store className="h-4 w-4" />
          </button>
          <button className="btn-secondary px-3 text-slate-900" aria-label={t('stats_hide')} title={t('stats_hidden_help')} disabled={!sel.ids.size || hideMany.isPending} onClick={() => hideMany.mutate()}>
            <EyeOff className="h-4 w-4" />
          </button>
          <button className="btn-primary px-3" aria-label={t('bulk_move')} disabled={!sel.ids.size} onClick={() => setMoving(true)}>
            <ArrowRightLeft className="h-4 w-4" /> <span className="hidden sm:inline">{t('bulk_move')}</span>
          </button>
          <button className="rounded-lg p-2 opacity-80 hover:opacity-100" onClick={sel.stop} aria-label={t('close')}>
            <X className="h-4 w-4" />
          </button>
        </div>
      </div>
      <MerchantPicker open={pickMerchant} onClose={() => setPickMerchant(false)} title={t('merchant_set_n', { n: sel.ids.size })} onPick={(c) => setMerchant.mutate(c)} />
      <BulkMoveSheet open={moving} ids={[...sel.ids]} onClose={() => setMoving(false)} onDone={() => { setMoving(false); sel.stop() }} />
    </>
  )
}

const SKIP_REASONS = ['split', 'no_payment_side', 'account_not_used', 'statement_line', 'same_account', 'opening'] as const

function BulkMoveSheet({ open, ids, onClose, onDone }: { open: boolean; ids: number[]; onClose: () => void; onDone: () => void }) {
  const { t } = useI18n()
  const toast = useToast()
  const refresh = useRefreshLedger()
  const [mode, setMode] = useState<'counter' | 'replace'>('counter')
  const [from, setFrom] = useState<number | null>(null)
  const [target, setTarget] = useState<number | null>(null)
  const [confirm, setConfirm] = useState(true)
  const run = useMutation({
    mutationFn: () =>
      api.post<{ updated: number; skipped: { id: number; reason: string }[] }>('/api/transactions/bulk-account', {
        ids, account_id: target, from_account_id: mode === 'replace' ? from : null, confirm,
      }),
    onSuccess: (r) => {
      refresh()
      const reasons = SKIP_REASONS.map((k) => [k, r.skipped.filter((s) => s.reason === k).length] as const).filter(([, n]) => n)
      const skipped = reasons.map(([k, n]) => `${n} ${t(`skip_${k}`)}`).join(', ')
      toast(t('bulk_done', { n: r.updated }) + (skipped ? ` · ${t('bulk_skipped')}: ${skipped}` : ''), r.updated ? 'ok' : 'error')
      if (r.updated) onDone()
    },
    onError: (e) => toast(String((e as Error).message), 'error'),
  })
  const ready = !!target && (mode === 'counter' || (!!from && from !== target))
  return (
    <Sheet open={open} onClose={onClose} title={t('bulk_title', { n: ids.length })}>
      <div className="space-y-4">
        <Segmented value={mode} onChange={setMode} options={[{ value: 'counter', label: t('bulk_mode_counter') }, { value: 'replace', label: t('bulk_mode_replace') }]} />
        <p className="text-xs text-slate-500 dark:text-slate-400">{mode === 'counter' ? t('bulk_counter_help') : t('bulk_replace_help')}</p>
        {mode === 'replace' && (
          <Field label={t('bulk_from')}>
            <AccountPicker value={from} onChange={(id) => setFrom(id)} />
          </Field>
        )}
        <Field label={t('bulk_target')}>
          <AccountPicker value={target} onChange={(id) => setTarget(id)} exclude={from ? [from] : []} />
        </Field>
        <label className="flex items-start gap-2 text-sm">
          <input type="checkbox" className="mt-0.5 accent-brand-700" checked={confirm} onChange={(e) => setConfirm(e.target.checked)} />
          {t('bulk_confirm')}
        </label>
        <button className="btn-primary w-full" disabled={!ready || run.isPending} onClick={() => run.mutate()}>
          {t('bulk_apply', { n: ids.length })}
        </button>
      </div>
    </Sheet>
  )
}
