import { useMutation, useQuery } from '@tanstack/react-query'
import { Bot, FileUp, GitMerge, History as HistoryIcon, ReceiptText, Sparkles, Undo2, User, Wand2, FileText } from 'lucide-react'
import { useState } from 'react'
import { api } from '../lib/api'
import { cls, fmtDate } from '../lib/format'
import { useRefreshLedger } from '../lib/hooks'
import { useI18n } from '../lib/i18n'
import { Spinner, useToast } from './ui'

export interface TxEvent {
  id: number
  transaction_id: number
  at: string
  actor: string
  action: 'created' | 'changed' | 'deleted'
  summary: string
  undone_by: number | null
  description: string | null
  date: string | null
  can_undo: boolean
}

const actorIcons: Record<string, typeof User> = { user: User, ai: Bot, rule: Wand2, receipt: ReceiptText, import: FileUp, merge: GitMerge, invoice: FileText, assistant: Sparkles }

function when(at: string, locale: string) {
  const d = new Date(at)
  return `${fmtDate(at.slice(0, 10), locale)} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

export function EventRow({ e, onUndone, showEntry, onOpen }: { e: TxEvent; onUndone: () => void; showEntry?: boolean; onOpen?: (id: number) => void }) {
  const { t, locale } = useI18n()
  const toast = useToast()
  const refresh = useRefreshLedger()
  const undo = useMutation({
    mutationFn: () => api.post(`/api/history/${e.id}/undo`),
    onSuccess: () => { toast(t('hist_undone')); refresh(); onUndone() },
    onError: (x) => toast(String((x as Error).message), 'error'),
  })
  const Icon = actorIcons[e.actor] ?? User
  return (
    <div className={cls('flex items-start gap-2 py-2 text-sm', e.undone_by != null && 'opacity-50')}>
      <Icon className="mt-0.5 h-4 w-4 shrink-0 text-slate-400" />
      <div className="min-w-0 flex-1">
        <div className="text-xs text-slate-500 dark:text-slate-400">
          {when(e.at, locale)} · {t(`actor_${e.actor}` as 'actor_user')} · {t(`hist_${e.action}` as 'hist_changed')}
        </div>
        {/* the entry, on its own line: a link that reads as one */}
        {showEntry && <button className="block max-w-full truncate text-left text-sm font-medium text-brand-700 hover:underline dark:text-brand-300" onClick={() => onOpen?.(e.transaction_id)}>#{e.transaction_id} {e.description}</button>}
        <div className="break-words">{e.summary}</div>
        {e.undone_by && <div className="text-xs text-slate-500 dark:text-slate-400">{t('hist_was_undone')}</div>}
      </div>
      {e.can_undo && (
        <button className="btn-ghost shrink-0 px-2 py-1 text-xs" title={t('hist_undo')} aria-label={t('hist_undo')} disabled={undo.isPending}
          onClick={() => confirm(t('hist_undo_confirm')) && undo.mutate()}>
          <Undo2 className="h-3.5 w-3.5" /> <span className="hidden sm:inline">{t('hist_undo')}</span>
        </button>
      )}
    </div>
  )
}

/** The changes of one entry, newest first (in the entry editor). */
export function TxHistory({ txId }: { txId: number }) {
  const { t } = useI18n()
  const [open, setOpen] = useState(false)
  const q = useQuery({ queryKey: ['transaction', txId, 'history'], queryFn: () => api.get<TxEvent[]>(`/api/transactions/${txId}/history`), enabled: open })
  return (
    <div>
      <button className="btn-ghost text-sm" onClick={() => setOpen((v) => !v)}><HistoryIcon className="h-4 w-4" /> {t('hist_title')}</button>
      {open && (q.data ? (
        q.data.length ? <div className="divide-y divide-slate-100 dark:divide-slate-800">{q.data.map((e) => <EventRow key={e.id} e={e} onUndone={() => q.refetch()} />)}</div>
          : <p className="text-sm text-slate-500 dark:text-slate-400">{t('hist_none')}</p>
      ) : <Spinner />)}
    </div>
  )
}

