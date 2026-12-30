export type AccountType = 'asset' | 'liability' | 'income' | 'expense'
export type AccountKind = 'bank' | 'credit_card' | 'cash' | 'receivable' | 'payable' | 'equity' | 'suspense' | 'other'

export interface Account {
  id: number
  parent_id: number | null
  code: string
  name: string
  type: AccountType
  kind: AccountKind
  is_group: boolean
  is_active: boolean
  currency: string
  iban: string | null
  description: string | null
  keywords: string | null
  opening_balance: string | null
  opening_date: string | null
  balance: string
}

export interface Line {
  id?: number
  account_id: number
  account_code?: string
  account_name?: string
  account_kind?: AccountKind
  account_type?: string
  amount: string
  memo?: string | null
  orig_amount?: string | null
  orig_currency?: string | null
  bank_entry_id?: number | null
  invoice_id?: number | null
}

export interface BankEntry {
  id: number
  account_id: number
  batch_id: number
  booking_date: string
  value_date: string | null
  amount: string
  currency: string
  orig_amount: string | null
  orig_currency: string | null
  description: string
  counterparty: string | null
  counterparty_iban: string | null
  remittance_info: string | null
  bank_ref: string | null
  tx_code: string | null
}

export type TxState = 'unclassified' | 'auto' | 'confirmed'

export interface Transaction {
  id: number
  date: string
  description: string
  counterparty: string | null
  notes: string | null
  source: 'bank' | 'csv' | 'feed' | 'manual' | 'receipt' | 'opening' | 'invoice'
  state: TxState
  ai_status: string
  ai_confidence: number | null
  ai_reason: string | null
  lines: Line[]
  receipts: { id: number; filename: string; mime_type: string; status: string; kind: DocKind }[]
  reconciled: boolean
  reconcilable: boolean
  off_statement?: boolean
  merchant: MerchantBrief | null
  merchant_locked: boolean
  stats_hidden: boolean
  invoice: InvoiceBrief | null
  bank_entries?: BankEntry[]
  created_at: string
  updated_at: string
}

export interface Receipt {
  id: number
  transaction_id: number | null
  filename: string
  mime_type: string
  status: 'pending' | 'unmatched' | 'matched' | 'failed' | 'manual'
  extracted: {
    merchant?: string
    date?: string
    total?: string
    currency?: string
    items?: { description: string; amount: number }[]
    splits?: { account_code: string; amount: string; label?: string }[]
    confidence?: number
  } | null
  error: string | null
  payment_account_id: number | null
  kind: DocKind
  invoice_id: number | null
  created_at: string
}

export type DocKind = 'receipt' | 'invoice' | 'payment' | 'other'

export interface InvoiceBrief {
  id: number
  direction?: 'in' | 'out'
  issuer: string | null
  number: string | null
  status: InvoiceStatus
  due_date: string | null
  amount: string | null
  role: 'booking' | 'payment'
}

export type InvoiceStatus = 'draft' | 'open' | 'paid' | 'carried'

export interface Invoice {
  id: number
  status: InvoiceStatus
  direction: 'in' | 'out'
  party: { id: number; code: string; name: string } | null
  sent_at?: string | null
  reading: boolean
  issuer: string | null
  merchant: MerchantBrief | null
  number: string | null
  reference: string | null
  iban: string | null
  issue_date: string | null
  due_date: string | null
  amount: string | null
  currency: string
  account_id: number | null
  account: { id: number; code: string; name: string } | null
  description: string | null
  transaction_id: number | null
  /** the bill of a debt already in the books (a credit card's): paid by a transfer to it */
  settles?: boolean
  split?: boolean
  paid_date: string | null
  remaining: string | null
  overdue: boolean
  days_left: number | null
  /** a bill whose payment is ordered in e-banking (nothing booked); late: the statements passed it without the payment */
  planned: { date: string; account: { id: number; code: string; name: string } | null; late: boolean } | null
  error: string | null
  documents: Receipt[]
  created_at: string
  payments?: { transaction: Transaction; amount: string }[]
  items?: { line_id: number; transaction_id: number; date: string; description: string; memo: string | null; amount: string }[]
}

export interface InvoiceSummary {
  open_count: number
  open_total: string
  overdue_count: number
  overdue_total: string
  due_soon_count: number
  due_soon_total: string
  planned_count: number
  planned_total: string
  plan_late_count: number
  drafts: number
  upcoming: { id: number; issuer: string | null; number: string | null; due_date: string | null; remaining: string; overdue: boolean; planned_date: string | null; merchant: MerchantBrief | null }[]
}

export interface Batch {
  id: number
  account_id: number
  kind: 'camt053' | 'csv'
  filename: string
  statement_id: string | null
  from_date: string | null
  to_date: string | null
  opening_balance: string | null
  closing_balance: string | null
  entries_total: number
  entries_new: number
  entries_matched: number
  created_at: string
  computed_balance: string | null
  ledger_balance: string | null
  balance_ok: boolean | null
  period_ok?: boolean | null
  carried_difference?: string | null
}

export interface Rule {
  id: number
  pattern: string
  direction: 'any' | 'in' | 'out'
  source_account_id: number | null
  target_account_id: number
  priority: number
  confirm: boolean
  hits: number
}

export interface CsvMapping {
  delimiter: string
  encoding: string
  skip_rows: number
  has_header: boolean
  date_column: string
  date_format: string
  value_date_column?: string | null
  description_columns: string[]
  counterparty_column?: string | null
  amount_mode: 'single' | 'debit_credit'
  amount_column?: string | null
  debit_column?: string | null
  credit_column?: string | null
  invert_sign: boolean
  decimal_separator: string
  currency_column?: string | null
  orig_amount_column?: string | null
  orig_currency_column?: string | null
  reference_column?: string | null
  balance_column?: string | null
}

export interface CsvProfile { id: number; name: string; config: CsvMapping }

export interface Me {
  user: { id: number; name: string | null; email: string | null; locale: 'fr' | 'en' }
  ledger: { id: number; name: string; base_currency: string; locale: string; settings: Record<string, unknown> }
  role: 'owner' | 'editor' | 'viewer'
  ledgers: { id: number; name: string; role: string }[]
  features: { ai: boolean; vision: boolean; auth: string }
}

export interface MerchantBrief {
  id: number
  name: string
  logo_url: string | null
}

export interface Merchant extends MerchantBrief {
  domain: string | null
  patterns: string[]
  catalog_key: string | null
  logo_status: 'none' | 'ok' | 'failed' | 'custom'
  tx_count: number
  total: string
  last_date: string | null
}

export interface QrBill {
  svg: string
  iban: string
  creditor: { name: string; street: string; building: string; postcode: string; town: string; country: string }
  reference: string
  reference_type: 'QRR' | 'SCOR'
  amount: string | null
  currency: string
  message: string
  debtor: string | null
}

export interface OpenLine {
  line_id: number
  transaction_id: number
  date: string
  description: string
  counterparty: string | null
  memo: string | null
  amount: string
  source: string
  state: string
}

export interface OpenMatch { match_id: number; open: string; closed: boolean; date: string; lines: OpenLine[] }

export interface OpenInvoice {
  invoice_id: number
  direction: 'in' | 'out'
  number: string | null
  status: InvoiceStatus
  name: string | null
  issue_date: string | null
  due_date: string | null
  amount: string | null
  open: string
  overdue: boolean
  lines: OpenLine[]
}

export interface OpenItems {
  account: { id: number; code: string; name: string; kind: string; type: string }
  balance: string
  open: OpenLine[]
  partial: OpenMatch[]
  settled: OpenMatch[]
  invoices: OpenInvoice[]
  suggestions: { line_ids: number[]; amount: string; lines: OpenLine[] }[]
}

/** The person (or organisation) behind a running account: + they owe me, - I owe them. */
export interface Contact {
  id: number
  kind: 'person' | 'organisation'
  name: string
  account: { id: number; code: string; name: string; is_active: boolean }
  street: string | null
  building: string | null
  postcode: string | null
  town: string | null
  country: string
  email: string | null
  phone: string | null
  iban: string | null
  locale: 'fr' | 'en' | null
  notes: string | null
  share_url: string | null
  shared_at: string | null
  balance: string
}

export interface EmailDraft { to: string; subject: string; body: string; can_send: boolean; attach: string | null }

export interface OpenItemsOverview {
  owed_to_me: string
  i_owe: string
  accounts: { account_id: number; code: string; name: string; kind: string; type: string; balance: string; owed_to_me: string; open_lines: number }[]
}

// ------------------------------------------------------------------ budgets
export type Frequency = 'once' | 'week' | 'month' | 'quarter' | 'year'
export type BudgetStatus = 'ok' | 'watch' | 'risk' | 'over' | 'reached'

export interface BudgetBrief { id: number; name: string; start: string; end: string; notes: string | null; lines: number }

export interface BudgetLine { id: number; account_id: number; label: string | null; amount: string; frequency: Frequency; start: string; end: string; total: string }

export interface BudgetAccount { id: number; code: string; name: string; type: 'expense' | 'income'; kind: string; is_group: boolean }

export interface BudgetStats { mean: string; median: string; sd: string; active_months: number; months: number }

/** End of the period: expected with its 80 % range, the run rate, and the chance of an unfavourable end
 * (spending over the plan, income under it). */
export interface BudgetForecast { expected: string; low: string; high: string; run_rate: string | null; p_unfavourable: number }

export interface BudgetRow {
  account: BudgetAccount
  lines: BudgetLine[]
  planned: string
  planned_to_date: string
  actual: string
  variance: string
  consumed: number | null
  last_year: string
  months: { month: string; planned: string; actual: string | null }[]
  stats: BudgetStats
  forecast: BudgetForecast
  status: BudgetStatus
}

export interface BudgetSide {
  rows: BudgetRow[]
  unbudgeted: { account: BudgetAccount; actual: string }[]
  total: { planned: string; planned_to_date: string; actual: string; budgeted_actual: string; unbudgeted: string; last_year: string; stats: BudgetStats; forecast: BudgetForecast; status: BudgetStatus }
  cumulative: { month: string; planned: string; actual: string | null; expected: string | null; low: string | null; high: string | null }[]
}

export interface BudgetView {
  budget: BudgetBrief
  today: string
  as_of: string
  elapsed_days: number
  days: number
  months: string[]
  history_from: string
  history_to: string
  expense: BudgetSide
  income: BudgetSide
}

export interface BudgetSuggestion { account: BudgetAccount; frequency: Frequency; amount: string; start: string; end: string; seen: string | null }
