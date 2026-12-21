import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Camera, Check, Sparkles, Star, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, qs } from '../lib/api'
import { cls, money, parseAmount, today } from '../lib/format'
import { useRefreshLedger } from '../lib/hooks'
import { useI18n } from '../lib/i18n'
import { AccountPicker } from './AccountPicker'
import { Field, Segmented, useToast } from './ui'

type Recent = { text: string; category_id: number; category: string; account_id: number; income: boolean; amount: string }
type Guess = { category_id: number; category: string; from: string } | null

/** Hook: the text once the user stops typing. */
function useSettled(value: string, ms = 300) {
  const [v, setV] = useState(value)
  useEffect(() => { const h = setTimeout(() => setV(value), ms); return () => clearTimeout(h) }, [value, ms])
  return v
}

/** An expense (or income) from an amount and a few words: the payment account is the default one, the
 * category is guessed from the merchant's last entries, or left to the rules and the AI. */
export function QuickEntry() {
  const { t } = useI18n()
  const toast = useToast()
  const qc = useQueryClient()
  const refresh = useRefreshLedger()
  const amountRef = useRef<HTMLInputElement>(null)
  const fileRef = useRef<HTMLInputElement>(null)
  const info = useQuery({ queryKey: ['quick'], queryFn: () => api.get<{ account_id: number | null; recent: Recent[] }>('/api/quick') })

  const [income, setIncome] = useState(false)
  const [amount, setAmount] = useState('')
  const [text, setText] = useState('')
  const [category, setCategory] = useState<number | null>(null)
  const [picking, setPicking] = useState(false)
  const [account, setAccount] = useState<number | null>(null)
  const [day, setDay] = useState(today())
  const [files, setFiles] = useState<File[]>([])
  const [last, setLast] = useState<{ id: number; text: string } | null>(null)
  const pay = account ?? info.data?.account_id ?? null

  const settled = useSettled(text.trim())
  const guess = useQuery({
    queryKey: ['quick-guess', settled, income],
    queryFn: () => api.get<Guess>(`/api/quick/guess${qs({ text: settled, income })}`),
    enabled: settled.length >= 2 && category == null,
  })

  const setDefault = useMutation({
    mutationFn: (id: number) => api.patch('/api/ledger', { settings: { quick_account_id: id } }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['quick'] }); qc.invalidateQueries({ queryKey: ['me'] }); setAccount(null); toast(t('quick_default_set')) },
    onError: (e) => toast(String((e as Error).message), 'error'),
  })

  const total = parseAmount(amount)
  const save = useMutation({
    mutationFn: async () => {
      const r = await api.post<{ id: number }>('/api/quick', {
        text: text.trim(), amount: total != null ? total.toFixed(2) : null, date: day, account_id: pay, category_id: category, income,
      })
      if (files.length) {
        const fd = new FormData()
        files.forEach((f) => fd.append('files', f))
        fd.append('transaction_id', String(r.id))
        await api.post('/api/receipts', fd)
      }
      return r
    },
    onSuccess: (r) => {
      setLast({ id: r.id, text: `${money(total ?? 0)} · ${text.trim()}` })
      setAmount(''); setText(''); setCategory(null); setPicking(false); setFiles([]); setDay(today())
      toast(t('saved'))
      refresh()
      qc.invalidateQueries({ queryKey: ['quick'] })
      amountRef.current?.focus()
    },
    onError: (e) => toast(String((e as Error).message), 'error'),
  })

  const again = (r: Recent) => {
    setText(r.text); setCategory(r.category_id); setAccount(r.account_id); setIncome(r.income); setPicking(false)
    amountRef.current?.focus()
  }
  const valid = text.trim().length > 0 && total != null && total > 0 && pay != null
  const g = category == null ? guess.data : null

  return (
    <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); if (valid) save.mutate() }}>
      {last && (
        <div className="card flex items-center gap-2 p-3 text-sm">
          <Check className="h-4 w-4 shrink-0 text-emerald-600" />
          <span className="min-w-0 flex-1 truncate">{t('quick_added')} {last.text}</span>
          <Link to={`/transactions/${last.id}`} className="shrink-0 font-medium text-brand-700 hover:underline dark:text-brand-300">{t('quick_view')}</Link>
        </div>
      )}

      {!!info.data?.recent.length && (
        <div>
          <span className="label">{t('quick_recent')}</span>
          <div className="-mx-4 flex gap-2 overflow-x-auto px-4 pb-1">
            {info.data.recent.map((r) => (
              <button key={`${r.text}-${r.category_id}`} type="button" onClick={() => again(r)}
                className="shrink-0 rounded-full bg-white px-3 py-1.5 text-sm ring-1 ring-slate-200 hover:ring-brand-400 dark:bg-slate-900 dark:ring-slate-700">
                {r.text} <span className="text-slate-500 dark:text-slate-400">· {r.category}</span>
              </button>
            ))}
          </div>
        </div>
      )}

      <div className="card space-y-4 p-4">
        <div className="flex items-end gap-3">
          <Field label={t('amount')} className="flex-1">
            <input ref={amountRef} inputMode="decimal" className="input text-right text-2xl font-semibold tnum" placeholder="0.00" value={amount} onChange={(e) => setAmount(e.target.value)} autoFocus />
          </Field>
          <div className="w-44 shrink-0">
            <Segmented value={income ? 'in' : 'out'} onChange={(v) => { setIncome(v === 'in'); setCategory(null) }}
              options={[{ value: 'out', label: t('mode_expense') }, { value: 'in', label: t('mode_income') }]} />
          </div>
        </div>

        <Field label={t('quick_what')}>
          <input className="input" value={text} onChange={(e) => setText(e.target.value)} placeholder={t('quick_what_ph')} autoComplete="off" />
        </Field>

        <div className="space-y-2">
          <span className="label">{t('category')}</span>
          {picking || category != null ? (
            <div className="flex items-center gap-2">
              <AccountPicker className="flex-1" value={category} types={income ? ['income'] : ['expense']} onChange={(id) => { setCategory(id); setPicking(false) }} />
              <button type="button" className="btn-ghost p-2" aria-label={t('cancel')} onClick={() => { setCategory(null); setPicking(false) }}><X className="h-4 w-4" /></button>
            </div>
          ) : (
            <div className="flex items-center gap-2 rounded-xl bg-slate-50 px-3 py-2 text-sm dark:bg-slate-800/50">
              <Sparkles className="h-4 w-4 shrink-0 text-violet-500" />
              <span className="min-w-0 flex-1">
                {g ? <><span className="font-medium">{g.category}</span> <span className="text-slate-500 dark:text-slate-400">· {t('quick_as_last', { v: g.from })}</span></>
                  : <span className="text-slate-500 dark:text-slate-400">{t('quick_auto')}</span>}
              </span>
              <button type="button" className="shrink-0 font-medium text-brand-700 hover:underline dark:text-brand-300"
                onClick={() => (g ? setCategory(g.category_id) : setPicking(true))}>{g ? t('quick_keep') : t('quick_choose')}</button>
              {g && <button type="button" className="shrink-0 text-slate-500 hover:underline dark:text-slate-400" onClick={() => setPicking(true)}>{t('quick_other')}</button>}
            </div>
          )}
        </div>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <Field label={income ? t('received_on') : t('paid_from')}
            hint={pay == null ? t('quick_no_default') : pay !== info.data?.account_id ? (
              <button type="button" className="inline-flex items-center gap-1 text-brand-700 hover:underline dark:text-brand-300" onClick={() => setDefault.mutate(pay)}>
                <Star className="h-3 w-3" /> {t('quick_make_default')}
              </button>) : <span className="inline-flex items-center gap-1"><Star className="h-3 w-3 fill-current" /> {t('quick_is_default')}</span>}>
            <AccountPicker value={pay} types={['asset', 'liability']} onChange={(id) => setAccount(id)} />
          </Field>
          <Field label={t('date')}>
            <div className="flex gap-2">
              {[0, -1].map((n) => (
                <button key={n} type="button" onClick={() => setDay(today(n))}
                  className={cls('shrink-0 rounded-xl px-3 text-sm ring-1', day === today(n) ? 'bg-brand-700 text-white ring-brand-700' : 'ring-slate-200 dark:ring-slate-700')}>
                  {n === 0 ? t('quick_today') : t('quick_yesterday')}
                </button>
              ))}
              <input type="date" className="input min-w-0 flex-1" value={day} onChange={(e) => setDay(e.target.value)} />
            </div>
          </Field>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <input ref={fileRef} type="file" accept="image/*,application/pdf,.heic" multiple hidden onChange={(e) => setFiles(Array.from(e.target.files ?? []))} />
          <button type="button" className="btn-ghost text-sm" onClick={() => fileRef.current?.click()}>
            <Camera className="h-4 w-4" /> {files.length ? `${files.length} ✓` : t('attach_receipt')}
          </button>
          <span className="flex-1" />
          <button type="submit" className="btn-primary px-6" disabled={!valid || save.isPending}>{t('save')}</button>
        </div>
      </div>
    </form>
  )
}
