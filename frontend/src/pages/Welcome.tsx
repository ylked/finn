import { Bot, FileUp, Github, Landmark, PieChart, Receipt, Scale, Sparkles, Users, type LucideIcon } from 'lucide-react'
import { useI18n, type Key } from '../lib/i18n'

const REPO = 'https://github.com/ylked/finn'

const FEATURES: [LucideIcon, Key, Key][] = [
  [FileUp, 'wl_imports', 'wl_imports_d'],
  [Sparkles, 'wl_ai', 'wl_ai_d'],
  [Receipt, 'wl_receipts', 'wl_receipts_d'],
  [Users, 'wl_people', 'wl_people_d'],
  [Scale, 'wl_reconcile', 'wl_reconcile_d'],
  [PieChart, 'wl_reports', 'wl_reports_d'],
  [Bot, 'wl_assistant', 'wl_assistant_d'],
]

/** What Finn is, for a visitor who is not logged in. */
export function Welcome() {
  const { t, locale, setLocale } = useI18n()
  const login = (
    <a className="btn-primary px-5 py-2.5 text-base" href="/api/auth/login">
      {t('wl_login')}
    </a>
  )
  return (
    <div className="min-h-dvh bg-slate-50 text-slate-900 dark:bg-slate-950 dark:text-slate-100">
      <header className="pt-safe mx-auto flex max-w-5xl justify-end gap-1 px-4 py-4">
        <a className="btn-ghost" href={REPO} target="_blank" rel="noreferrer">
          <Github className="h-4 w-4" aria-hidden />
          GitHub
        </a>
        <button className="btn-ghost" onClick={() => setLocale(locale === 'fr' ? 'en' : 'fr')}>
          {locale === 'fr' ? 'English' : 'Français'}
        </button>
      </header>

      <main className="mx-auto max-w-5xl px-4 pb-16">
        <section className="flex flex-col items-center py-12 text-center sm:py-20">
          <img src="/favicon.svg" className="mb-6 h-16 w-16" alt="" />
          <h1 className="text-4xl font-bold tracking-tight sm:text-5xl">{t('app')}</h1>
          <p className="mt-4 max-w-xl text-lg text-slate-600 dark:text-slate-400">{t('wl_tagline')}</p>
          <div className="mt-8">{login}</div>
        </section>

        <section className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {FEATURES.map(([Icon, title, text]) => (
            // an odd one out on the last row spans it
            <div key={title} className="card p-5 sm:last:col-span-2 lg:last:col-span-3">
              <Icon className="mb-3 h-6 w-6 text-brand-700 dark:text-brand-400" aria-hidden />
              <h2 className="font-semibold">{t(title)}</h2>
              <p className="mt-1 text-sm text-slate-600 dark:text-slate-400">{t(text)}</p>
            </div>
          ))}
        </section>

        <p className="mt-12 flex items-center justify-center gap-2 text-center text-sm text-slate-500">
          <Landmark className="h-4 w-4" aria-hidden />
          {t('wl_private')}
        </p>
        <p className="mt-2 text-center text-sm text-slate-500">
          <a className="underline hover:text-brand-700 dark:hover:text-brand-400" href={REPO} target="_blank" rel="noreferrer">
            {t('wl_source')}
          </a>
        </p>
      </main>
    </div>
  )
}
