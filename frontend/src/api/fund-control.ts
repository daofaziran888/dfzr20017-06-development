/** 经费年度额度 / 占用凭单 / 冲销管控接口封装。 */
import { request } from './client'

export interface QuotaSnapshot {
  year: string
  registered: boolean
  budget: number
  disbursed: number
  occupied_pending: number
  quota_used: number
  remaining: number
  released: number
  pending_reversal_count: number
  active_voucher_count: number
  voucher_count: number
  remark?: string
  [key: string]: unknown
}

export interface PaymentRecord {
  id: number
  payment_no: string
  voucher_id: number
  amount: number
  status: string
  note: string
  created_at?: string
}

export interface ReversalRecord {
  id: number
  reversal_no: string
  voucher_id: number
  allocation_no: string
  year: string
  original_amount: number
  reversed_amount: number
  refund_amount: number
  refund_destination: string
  difference: number
  reason: string
  status: string
  released_amount: number
  confirmed_at?: string | null
}

export interface VoucherRecord {
  id: number
  voucher_no: string
  allocation_no: string
  funding_id?: number | null
  project: string
  purpose: string
  year: string
  occupation_amount: number
  paid_amount: number
  remaining_amount: number
  status: string
  reversal_id?: number | null
  remark?: string
  created_at?: string
  payments?: PaymentRecord[]
  reversal?: ReversalRecord
  funding?: Record<string, unknown> | null
}

export interface FundPage {
  year: string
  quota: QuotaSnapshot
  allocations: Array<VoucherRecord & { fund_link?: string | null }>
  expenditure: {
    confirmed_disbursed: number
    refunded: number
    net_expenditure: number
    difference_total: number
    items: Array<Record<string, unknown>>
    reversed_vouchers: Array<
      ReversalRecord & {
        project?: string
        voucher_no?: string
        原金额不得再计本年实支?: boolean
      }
    >
    pending_reversals: ReversalRecord[]
    rule: string
  }
  rule: string
}

interface ApiEnvelope {
  ok: boolean
  message?: string
  code?: string
  [key: string]: unknown
}

async function call<T extends ApiEnvelope>(path: string, init?: RequestInit): Promise<T> {
  const response = await request(path, init)
  const data = (await response.json().catch(() => ({}))) as T
  if (!response.ok || data.ok === false) {
    throw new Error(data.message || `接口返回 ${response.status}，操作未完成`)
  }
  return data
}

function post<T extends ApiEnvelope>(path: string, body?: unknown): Promise<T> {
  return call<T>(path, { method: 'POST', body: JSON.stringify(body ?? {}) })
}

function put<T extends ApiEnvelope>(path: string, body: unknown): Promise<T> {
  return call<T>(path, { method: 'PUT', body: JSON.stringify(body) })
}

export const fundApi = {
  listYears: () =>
    call<ApiEnvelope & { items: QuotaSnapshot[] }>('/api/fund-control/years'),

  quota: (year: string) =>
    call<ApiEnvelope & QuotaSnapshot>(
      `/api/fund-control/quota?year=${encodeURIComponent(year)}`,
    ),

  setBudget: (year: string, budget: number, remark = '') =>
    put<ApiEnvelope & QuotaSnapshot>('/api/fund-control/quota', { year, budget, remark }),

  listVouchers: (params: { year?: string; status?: string; keyword?: string } = {}) => {
    const query = new URLSearchParams()
    Object.entries(params).forEach(([key, value]) => {
      if (value) query.set(key, value)
    })
    const suffix = query.toString() ? `?${query.toString()}` : ''
    return call<ApiEnvelope & { items: VoucherRecord[]; total: number }>(
      `/api/fund-control/vouchers${suffix}`,
    )
  },

  createVoucher: (payload: {
    project: string
    purpose: string
    year: string
    amount: number
    allocation_no?: string
    voucher_no?: string
    remark?: string
  }) =>
    post<ApiEnvelope & {
      voucher: VoucherRecord
      entry: VoucherRecord
      quota: QuotaSnapshot
      checks?: {
        project_verified: boolean
        endanger_level?: string | null
        recommended_funding?: number | null
        multiplier?: number | null
        priority?: string | null
      }
      message: string
    }>('/api/fund-control/vouchers', payload),

  confirmPayment: (voucherId: number, amount: number, note = '') =>
    post<ApiEnvelope & { voucher: VoucherRecord; quota: QuotaSnapshot; message: string }>(
      `/api/fund-control/vouchers/${voucherId}/payments`,
      { amount, note },
    ),

  beginAttempt: (voucherId: number, amount: number, note = '') =>
    post<ApiEnvelope & { payment: PaymentRecord; voucher: VoucherRecord }>(
      `/api/fund-control/vouchers/${voucherId}/attempts`,
      { amount, note },
    ),

  resume: (voucherId: number, amount?: number) =>
    post<ApiEnvelope & { voucher: VoucherRecord; quota: QuotaSnapshot; message: string }>(
      `/api/fund-control/vouchers/${voucherId}/resume`,
      amount === undefined ? {} : { amount },
    ),

  queryVoucher: (voucherId: number) =>
    call<ApiEnvelope & {
      voucher: VoucherRecord
      confirming_payments: PaymentRecord[]
      failed_payments: PaymentRecord[]
    }>(`/api/fund-control/vouchers/${voucherId}/query`),

  resolvePayment: (paymentId: number, outcome: 'success' | 'failed', note = '') =>
    post<ApiEnvelope & { payment: PaymentRecord; voucher: VoucherRecord }>(
      `/api/fund-control/payments/${paymentId}/resolve`,
      { outcome, note },
    ),

  complete: (voucherId: number) =>
    post<ApiEnvelope & { voucher: VoucherRecord; message: string }>(
      `/api/fund-control/vouchers/${voucherId}/complete`,
    ),

  cancel: (voucherId: number, reason = '') =>
    post<ApiEnvelope & { voucher: VoucherRecord; quota: QuotaSnapshot; message: string }>(
      `/api/fund-control/vouchers/${voucherId}/cancel`,
      { reason },
    ),

  markUnsuccessful: (voucherId: number, reason = '') =>
    post<ApiEnvelope & { voucher: VoucherRecord; quota: QuotaSnapshot; message: string }>(
      `/api/fund-control/vouchers/${voucherId}/unsuccessful`,
      { reason },
    ),

  listReversals: (year?: string, status?: string) => {
    const query = new URLSearchParams()
    if (year) query.set('year', year)
    if (status) query.set('status', status)
    const suffix = query.toString() ? `?${query.toString()}` : ''
    return call<ApiEnvelope & { items: ReversalRecord[]; total: number }>(
      `/api/fund-control/reversals${suffix}`,
    )
  },

  registerReversal: (payload: {
    voucher_id?: number
    allocation_no?: string
    amount?: number
    refund_amount: number
    refund_destination: string
    reason: string
  }) =>
    post<ApiEnvelope & { reversal: ReversalRecord; message: string }>(
      '/api/fund-control/reversals',
      payload,
    ),

  confirmReversal: (reversalId: number) =>
    post<ApiEnvelope & {
      reversal: ReversalRecord
      already_confirmed: boolean
      released: boolean
      quota: QuotaSnapshot
      message: string
    }>(`/api/fund-control/reversals/${reversalId}/confirm`),

  rejectReversal: (reversalId: number, reason = '') =>
    post<ApiEnvelope & { reversal: ReversalRecord; message: string }>(
      `/api/fund-control/reversals/${reversalId}/reject`,
      { reason },
    ),

  fundPage: (year: string) =>
    call<ApiEnvelope & FundPage>(
      `/api/fund-control/annual-fund-page/${encodeURIComponent(year)}`,
    ),

  allocationVouchers: (allocationNo: string) =>
    call<ApiEnvelope & { items: VoucherRecord[]; total: number }>(
      `/api/funding/allocations/${encodeURIComponent(allocationNo)}/vouchers`,
    ),

  seedDemo: () => post<ApiEnvelope & { message: string }>('/api/fund-control/seed-demo'),

  resetDemo: () => post<ApiEnvelope & { message: string }>('/api/fund-control/reset-demo'),
}

export function formatMoney(value: number | null | undefined): string {
  const num = Number(value ?? 0)
  return num.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}
