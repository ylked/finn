import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { EventRow, type TxEvent } from '../components/History'
import { TxSheet } from '../components/Tx'
import { Chips, PageTitle, Spinner } from '../components/ui'
import { api, qs } from '../lib/api'
import { useI18n } from '../lib/i18n'

/** Every change across the ledger: the audit trail. */
export function HistoryPage() {
  const { t } = useI18n()
  const [actor, setActor] = useState('')
  const [openTx, setOpenTx] = useState<number | null>(null)
  const q = useQuery({ queryKey: ['history', actor], queryFn: () => api.get<TxEvent[]>(`/api/history${qs({ actor: actor ? actor.split(',') : [], limit: 300 })}`) })
  return (
    <div className="space-y-4">
      <PageTitle>{t('nav_history')}</PageTitle>
      <p className="text-sm text-slate-500 dark:text-slate-400">{t('hist_help')}</p>
      <Chips
        value={actor}
        onChange={setActor}
        options={[
          { value: '', label: t('all') },
          { value: 'user', label: t('actor_user') },
          { value: 'ai,rule', label: t('hist_auto') },
          { value: 'receipt', label: t('actor_receipt') },
          { value: 'import,merge', label: t('hist_imports') },
        ]}
      />
      {!q.data ? <Spinner /> : !q.data.length ? <p className="text-sm text-slate-500 dark:text-slate-400">{t('hist_none')}</p> : (
        <div className="card divide-y divide-slate-100 px-4 dark:divide-slate-800">
          {q.data.map((e) => <EventRow key={e.id} e={e} showEntry onOpen={setOpenTx} onUndone={() => q.refetch()} />)}
        </div>
      )}
      <TxSheet id={openTx} onClose={() => setOpenTx(null)} />
    </div>
  )
}
