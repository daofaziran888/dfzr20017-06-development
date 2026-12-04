<template>
  <section class="page fund-control-page" data-testid="fund-control-view">
    <header class="page-head">
      <div>
        <h2>经费额度管控 · 年度占用凭单</h2>
        <p class="page-desc">
          按保护年度独立执行额度上限：已拨 + 有效占用待付合计不得超过年度预算，不能借用其他年度余额；
          核拨同时核对拨付项目、用途与剩余额度，冲销确认后才释放原金额且重复确认幂等。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" data-testid="fc-reload" type="button" :disabled="loading" @click="reloadAll">
          {{ loading ? '加载中…' : '刷新台账' }}
        </button>
        <button class="btn" data-testid="fc-seed" type="button" @click="seedDemo">写入演示场景</button>
        <button class="btn ghost" data-testid="fc-reset" type="button" @click="resetDemo">重置演示数据</button>
      </div>
    </header>

    <p v-if="bannerError" class="error-text fc-banner" role="alert" data-testid="fc-error">{{ bannerError }}</p>
    <p v-if="toast" class="fc-toast" role="status" data-testid="fc-toast">{{ toast }}</p>

    <!-- 年度选择与额度登记 -->
    <div class="fc-year-bar filter-bar">
      <label class="filter-item">
        <span>保护年度</span>
        <select v-model="year" data-testid="fc-year-select" @change="onYearChange">
          <option v-for="y in yearOptions" :key="y" :value="y">{{ y }} 年度</option>
        </select>
      </label>
      <label class="filter-item">
        <span>年度预算（元）</span>
        <input v-model="budgetInput" data-testid="fc-budget-input" type="number" min="0" step="1000" />
      </label>
      <label class="filter-item fc-budget-remark">
        <span>额度备注</span>
        <input v-model="budgetRemark" data-testid="fc-budget-remark" placeholder="如：2026年度濒危保护专项" />
      </label>
      <button class="btn primary" data-testid="fc-save-budget" type="button" @click="saveBudget">登记/调整额度</button>
    </div>

    <!-- 额度卡片 -->
    <div class="stat-row" data-testid="fc-quota-cards">
      <article class="stat-card">
        <span class="stat-label">{{ year }} 年度预算</span>
        <strong class="stat-value">{{ formatMoney(quota?.budget) }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">已拨金额（确已拨付）</span>
        <strong class="stat-value">{{ formatMoney(quota?.disbursed) }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">仍占用待付</span>
        <strong class="stat-value">{{ formatMoney(quota?.occupied_pending) }}</strong>
      </article>
      <article class="stat-card" :class="{ 'fc-card-danger': (quota?.remaining ?? 0) <= 0 }">
        <span class="stat-label">剩余额度</span>
        <strong class="stat-value" data-testid="fc-remaining">{{ formatMoney(quota?.remaining) }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">已确认冲销释放</span>
        <strong class="stat-value">{{ formatMoney(quota?.released) }}</strong>
      </article>
    </div>
    <div class="fc-quota-track" aria-hidden="true">
      <div
        class="fc-quota-track-used"
        :style="{ width: quotaUsagePercent + '%' }"
        data-testid="fc-quota-bar"
      ></div>
    </div>
    <p class="status-legend">
      <span class="legend-item">额度口径：已拨 {{ formatMoney(quota?.disbursed) }} +
        占用待付 {{ formatMoney(quota?.occupied_pending) }} =
        已用 {{ formatMoney(quota?.quota_used) }} / 预算 {{ formatMoney(quota?.budget) }}</span>
      <span class="legend-item">待确认冲销：{{ quota?.pending_reversal_count ?? 0 }} 笔（确认前不释放）</span>
      <span class="legend-item">年度隔离：禁止跨年度借支</span>
    </p>

    <!-- 核拨新凭单 -->
    <section class="fc-panel">
      <h3>核拨并新增经费占用凭单 <span class="fc-hint">（同时核对拨付项目、用途、{{ year }} 年度剩余额度）</span></h3>
      <form class="fc-create-form" data-testid="fc-create-form" @submit.prevent="submitCreate">
        <label class="create-field">
          <span>拨付项目 *</span>
          <input v-model="createForm.project" data-testid="fc-create-project" placeholder="如：皮影戏" required />
        </label>
        <label class="create-field fc-field-wide">
          <span>用途说明 *</span>
          <input v-model="createForm.purpose" data-testid="fc-create-purpose" placeholder="如：抢救性保护经费" required />
        </label>
        <label class="create-field">
          <span>占用/核拨金额（元）*</span>
          <input v-model="createForm.amount" data-testid="fc-create-amount" type="number" min="0.01" step="0.01" required />
        </label>
        <label class="create-field">
          <span>拨付编号（留空自动生成）</span>
          <input v-model="createForm.allocation_no" data-testid="fc-create-allocation-no" placeholder="如：FUND-2026-004" />
        </label>
        <div class="fc-form-actions">
          <button class="btn primary" data-testid="fc-create-submit" type="submit" :disabled="actionBusy">
            {{ actionBusy ? '核对中…' : '核拨占用' }}
          </button>
          <button class="btn" data-testid="fc-contention-demo" type="button" :disabled="actionBusy" @click="runContentionDemo">
            并发争用演示（两笔各 10 万）
          </button>
        </div>
      </form>
      <p v-if="createMessage" class="fc-form-message" :class="createMessage.ok ? 'fc-ok' : 'fc-error-text'"
         data-testid="fc-create-message">{{ createMessage.text }}</p>
      <div v-if="contentionResults.length" class="fc-contention" data-testid="fc-contention-results">
        <p v-for="(item, idx) in contentionResults" :key="idx" :class="item.ok ? 'fc-ok' : 'fc-error-text'">
          {{ item.text }}
        </p>
      </div>
    </section>

    <!-- 凭单台账 -->
    <section class="fc-panel">
      <h3>经费占用凭单台账（{{ year }} 年度，共 {{ vouchers.length }} 张）</h3>
      <div class="table-scroll">
        <table class="data-table" data-testid="fc-voucher-table">
          <thead>
            <tr>
              <th>凭单编号</th>
              <th>拨付编号</th>
              <th>拨付项目</th>
              <th>用途说明</th>
              <th>占用金额</th>
              <th>已拨</th>
              <th>剩余待付</th>
              <th>状态</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="v in vouchers" :key="v.id" :data-testid="`fc-voucher-row-${v.id}`" :data-status="v.status">
              <td>{{ v.voucher_no }}</td>
              <td>{{ v.allocation_no }}</td>
              <td>{{ v.project }}</td>
              <td class="fc-purpose-cell">{{ v.purpose }}</td>
              <td class="fc-num">{{ formatMoney(v.occupation_amount) }}</td>
              <td class="fc-num">{{ formatMoney(v.paid_amount) }}</td>
              <td class="fc-num">{{ formatMoney(v.remaining_amount) }}</td>
              <td><span class="fc-badge" :class="badgeClass(v.status)">{{ v.status }}</span></td>
              <td class="row-actions fc-row-actions">
                <button class="link" :data-testid="`fc-pay-${v.id}`" type="button"
                        :disabled="!payable(v)" @click="openPayment(v)">部分拨付</button>
                <button class="link" :data-testid="`fc-resume-${v.id}`" type="button"
                        :disabled="!payable(v) || v.remaining_amount <= 0" @click="resumeFull(v)">续做补齐</button>
                <button class="link" :data-testid="`fc-query-${v.id}`" type="button" @click="openQuery(v)">查明笔次</button>
                <button class="link" :data-testid="`fc-complete-${v.id}`" type="button"
                        :disabled="v.status === '已办结' ? false : !payable(v)" @click="completeVoucher(v)">办结</button>
                <button class="link" :data-testid="`fc-reversal-${v.id}`" type="button"
                        :disabled="!canReverse(v)" @click="openReversal(v)">登记冲销</button>
                <button v-if="v.reversal && v.reversal.status === '待确认'" class="link fc-link-warn"
                        :data-testid="`fc-confirm-rev-${v.id}`" type="button"
                        @click="confirmReversalRow(v.reversal!.id)">确认冲销</button>
                <button class="link fc-link-danger" :data-testid="`fc-cancel-${v.id}`" type="button"
                        :disabled="!payable(v) || v.paid_amount > 0" @click="cancelVoucher(v)">取消</button>
              </td>
            </tr>
            <tr v-if="!vouchers.length">
              <td colspan="9" class="empty-state">{{ year }} 年度暂无经费占用凭单</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- 冲销单 -->
    <section class="fc-panel">
      <h3>拨付冲销登记（{{ year }} 年度，共 {{ reversals.length }} 笔）</h3>
      <div class="table-scroll">
        <table class="data-table" data-testid="fc-reversal-table">
          <thead>
            <tr>
              <th>冲销编号</th>
              <th>拨付编号</th>
              <th>归属年度</th>
              <th>原金额</th>
              <th>退款金额</th>
              <th>差额</th>
              <th>退款去向</th>
              <th>冲销原因</th>
              <th>状态</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="r in reversals" :key="r.id" :data-testid="`fc-reversal-row-${r.id}`">
              <td>{{ r.reversal_no }}</td>
              <td>{{ r.allocation_no }}</td>
              <td>{{ r.year }}</td>
              <td class="fc-num">{{ formatMoney(r.original_amount) }}</td>
              <td class="fc-num">{{ formatMoney(r.refund_amount) }}</td>
              <td class="fc-num fc-diff">{{ formatMoney(r.difference) }}</td>
              <td class="fc-purpose-cell">{{ r.refund_destination }}</td>
              <td class="fc-purpose-cell">{{ r.reason }}</td>
              <td><span class="fc-badge" :class="badgeClass(r.status)">{{ r.status }}</span></td>
              <td class="row-actions">
                <button v-if="r.status === '待确认'" class="link"
                        :data-testid="`fc-confirm-reversal-${r.id}`" type="button"
                        @click="confirmReversalRow(r.id)">确认真实冲销</button>
                <button v-if="r.status === '待确认'" class="link fc-link-danger"
                        :data-testid="`fc-reject-reversal-${r.id}`" type="button"
                        @click="rejectReversalRow(r.id)">驳回</button>
                <span v-if="r.status === '已确认'" class="fc-muted-text">已释放 {{ formatMoney(r.released_amount) }}</span>
              </td>
            </tr>
            <tr v-if="!reversals.length">
              <td colspan="10" class="empty-state">{{ year }} 年度暂无冲销单</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- 年度报告资金页 -->
    <section class="fc-panel fc-fund-page" data-testid="fc-fund-page">
      <h3>年度报告 · 资金页（{{ year }}）<span class="fc-hint">经经费接口按拨付编号关联经费占用凭单</span></h3>
      <div class="stat-row">
        <article class="stat-card">
          <span class="stat-label">列支基数：确已拨付</span>
          <strong class="stat-value">{{ formatMoney(page?.expenditure.confirmed_disbursed) }}</strong>
        </article>
        <article class="stat-card">
          <span class="stat-label">冲销退款合计</span>
          <strong class="stat-value">{{ formatMoney(page?.expenditure.refunded) }}</strong>
        </article>
        <article class="stat-card">
          <span class="stat-label">本年净列支（实支）</span>
          <strong class="stat-value">{{ formatMoney(page?.expenditure.net_expenditure) }}</strong>
        </article>
        <article class="stat-card">
          <span class="stat-label">冲销差额合计</span>
          <strong class="stat-value fc-diff">{{ formatMoney(page?.expenditure.difference_total) }}</strong>
        </article>
      </div>
      <p class="fc-rule">{{ page?.expenditure.rule }}</p>

      <h4>按拨付编号关联的占用凭单</h4>
      <div class="fc-link-bar">
        <input v-model="linkNo" class="fc-link-input" data-testid="fc-link-input"
               placeholder="输入拨付编号，如 FUND-2026-003" @keyup.enter="queryLink" />
        <button class="btn" data-testid="fc-link-query" type="button" @click="queryLink">经经费接口关联查询</button>
        <span v-if="linkResult" class="fc-link-result" data-testid="fc-link-result">
          {{ linkResultMessage }}
        </span>
      </div>
      <div class="table-scroll">
        <table class="data-table" data-testid="fc-page-allocations">
          <thead>
            <tr>
              <th>拨付编号</th>
              <th>凭单编号</th>
              <th>项目</th>
              <th>占用金额</th>
              <th>确已拨付</th>
              <th>凭单状态</th>
              <th>经费接口</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="a in page?.allocations ?? []" :key="a.id">
              <td>{{ a.allocation_no }}</td>
              <td>{{ a.voucher_no }}</td>
              <td>{{ a.project }}</td>
              <td class="fc-num">{{ formatMoney(a.occupation_amount) }}</td>
              <td class="fc-num">{{ formatMoney(a.paid_amount) }}</td>
              <td><span class="fc-badge" :class="badgeClass(a.status)">{{ a.status }}</span></td>
              <td><code class="fc-api-path">GET /api/funding/allocations/{{ a.allocation_no }}/vouchers</code></td>
            </tr>
          </tbody>
        </table>
      </div>

      <h4>已冲销凭单：差额与退款去向（原金额不再计入本年实支）</h4>
      <div class="table-scroll">
        <table class="data-table" data-testid="fc-page-reversed">
          <thead>
            <tr>
              <th>冲销编号</th>
              <th>拨付编号</th>
              <th>项目</th>
              <th>原金额</th>
              <th>退款金额</th>
              <th>差额</th>
              <th>退款去向</th>
              <th>确认时间</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="r in page?.expenditure.reversed_vouchers ?? []" :key="r.id"
                :data-testid="`fc-page-reversed-row-${r.id}`">
              <td>{{ r.reversal_no }}</td>
              <td>{{ r.allocation_no }}</td>
              <td>{{ r.project }}</td>
              <td class="fc-num">{{ formatMoney(r.original_amount) }}</td>
              <td class="fc-num">{{ formatMoney(r.refund_amount) }}</td>
              <td class="fc-num fc-diff">{{ formatMoney(r.difference) }}</td>
              <td class="fc-purpose-cell">{{ r.refund_destination }}</td>
              <td>{{ r.confirmed_at ?? '—' }}</td>
            </tr>
            <tr v-if="!(page?.expenditure.reversed_vouchers?.length)">
              <td colspan="8" class="empty-state">本年度暂无已确认冲销凭单</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- 通用动作弹窗：部分拨付 / 登记冲销 / 查明笔次 -->
    <div v-if="dialog" class="modal-backdrop" data-testid="fc-dialog">
      <form class="modal fc-modal" @submit.prevent="submitDialog">
        <h3>{{ dialogTitle }}</h3>

        <template v-if="dialog.kind === 'payment'">
          <p class="fc-dialog-context">凭单 {{ dialog.voucher.voucher_no }}（拨付编号 {{ dialog.voucher.allocation_no }}），
            剩余待付 {{ formatMoney(dialog.voucher.remaining_amount) }} 元</p>
          <label class="create-field">
            <span>本次确认拨付金额（元）</span>
            <input v-model="dialog.amount" data-testid="fc-dialog-amount" type="number" min="0.01" step="0.01" required />
          </label>
          <label class="create-field">
            <span>备注</span>
            <input v-model="dialog.note" data-testid="fc-dialog-note" placeholder="如：首期部分拨付 / 中断后续做" />
          </label>
        </template>

        <template v-else-if="dialog.kind === 'reversal'">
          <p class="fc-dialog-context">凭单 {{ dialog.voucher.voucher_no }} 原占用金额
            {{ formatMoney(dialog.voucher.occupation_amount) }} 元；冲销确认后释放{{ year }}年度原金额。</p>
          <label class="create-field">
            <span>退款金额（元，不超过原金额）</span>
            <input v-model="dialog.refund" data-testid="fc-dialog-refund" type="number" min="0" step="0.01" />
          </label>
          <label class="create-field">
            <span>退款去向 *</span>
            <input v-model="dialog.destination" data-testid="fc-dialog-destination" required />
          </label>
          <label class="create-field">
            <span>冲销原因</span>
            <input v-model="dialog.reason" data-testid="fc-dialog-reason" />
          </label>
          <p class="fc-hint">差额 = 原金额 − 退款金额，将在年度报告资金页单独标明。</p>
        </template>

        <template v-else>
          <p class="fc-dialog-context">凭单 {{ dialog.voucher.voucher_no }} 的拨付笔次查明：</p>
          <div v-for="p in dialog.payments ?? []" :key="p.id" class="fc-payment-row">
            <span>{{ p.payment_no }} · {{ formatMoney(p.amount) }} 元 ·
              <span class="fc-badge" :class="badgeClass(p.status)">{{ p.status }}</span></span>
            <span v-if="p.status === '确认中'" class="row-actions">
              <button class="link" type="button" data-testid="fc-resolve-success"
                      @click="resolveAttempt(p, 'success')">查明成功·入账续做</button>
              <button class="link fc-link-danger" type="button" data-testid="fc-resolve-failed"
                      @click="resolveAttempt(p, 'failed')">查明未成功</button>
            </span>
          </div>
          <p v-if="!(dialog.payments?.length)" class="empty-state">该凭单暂无拨付笔次记录</p>
        </template>

        <div class="page-actions">
          <button class="btn" type="button" data-testid="fc-dialog-cancel" @click="dialog = null">关闭</button>
          <button v-if="dialog.kind !== 'query'" class="btn primary" data-testid="fc-dialog-submit"
                  type="submit" :disabled="actionBusy">{{ actionBusy ? '提交中…' : '确认提交' }}</button>
        </div>
      </form>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import {
  fundApi,
  formatMoney,
  type FundPage,
  type PaymentRecord,
  type QuotaSnapshot,
  type ReversalRecord,
  type VoucherRecord,
} from '@/api/fund-control'

type DialogKind = 'payment' | 'reversal' | 'query'
interface DialogState {
  kind: DialogKind
  voucher: VoucherRecord
  amount: string
  note: string
  refund: string
  destination: string
  reason: string
  payments: PaymentRecord[]
}

const loading = ref(false)
const actionBusy = ref(false)
const bannerError = ref('')
const toast = ref('')
let toastTimer: ReturnType<typeof setTimeout> | undefined

const yearOptions = ref<string[]>(['2026'])
const year = ref('2026')
const budgetInput = ref('1000000')
const budgetRemark = ref('')

const quota = ref<QuotaSnapshot | null>(null)
const vouchers = ref<VoucherRecord[]>([])
const reversals = ref<ReversalRecord[]>([])
const page = ref<FundPage | null>(null)

const createForm = reactive({ project: '', purpose: '', amount: '100000', allocation_no: '' })
const createMessage = ref<{ ok: boolean; text: string } | null>(null)
const contentionResults = ref<{ ok: boolean; text: string }[]>([])

const linkNo = ref('FUND-2026-003')
const linkResult = ref<{ no: string; count: number } | null>(null)

const dialog = ref<DialogState | null>(null)

const quotaUsagePercent = computed(() => {
  const q = quota.value
  if (!q || !q.budget) return 0
  return Math.min(100, Math.max(0, (q.quota_used / q.budget) * 100))
})

const linkResultMessage = computed(() => {
  if (!linkResult.value) return ''
  return `拨付编号 ${linkResult.value.no} 关联 ${linkResult.value.count} 张凭单`
})

const dialogTitle = computed(() => {
  if (!dialog.value) return ''
  if (dialog.value.kind === 'payment') return '确认部分拨付（可凭同一凭单续做）'
  if (dialog.value.kind === 'reversal') return '登记拨付冲销'
  return '查明中断拨付笔次'
})

function showToast(text: string | undefined) {
  toast.value = text || '操作完成'
  if (toastTimer) clearTimeout(toastTimer)
  toastTimer = setTimeout(() => { toast.value = '' }, 4200)
}

function badgeClass(status: string): string {
  if (status === '已办结' || status === '已确认' || status === '已拨付') return 'fc-badge-ok'
  if (status === '部分拨付') return 'fc-badge-warn'
  if (status === '有效待付' || status === '待确认' || status === '确认中') return 'fc-badge-info'
  if (status === '已冲销' || status === '已取消' || status === '查明未成功' || status === '已驳回'
      || status === '未成功') return 'fc-badge-danger'
  return 'fc-badge-muted'
}

function payable(v: VoucherRecord): boolean {
  return v.status === '有效待付' || v.status === '部分拨付'
}

function canReverse(v: VoucherRecord): boolean {
  if (v.status === '已冲销' || v.status === '已取消' || v.status === '查明未成功') return false
  return !(v.reversal && v.reversal.status === '待确认')
}

async function loadYears() {
  try {
    const data = await fundApi.listYears()
    const years = data.items.map((q) => q.year)
    yearOptions.value = Array.from(new Set(['2026', ...years])).sort()
    if (!yearOptions.value.includes(year.value)) year.value = yearOptions.value[0] ?? '2026'
    const current = data.items.find((q) => q.year === year.value)
    if (current) budgetInput.value = String(current.budget)
  } catch (error) {
    bannerError.value = error instanceof Error ? error.message : '年度列表读取失败'
  }
}

async function reloadAll() {
  loading.value = true
  bannerError.value = ''
  try {
    const [q, v, r, p] = await Promise.allSettled([
      fundApi.quota(year.value),
      fundApi.listVouchers({ year: year.value }),
      fundApi.listReversals(year.value),
      fundApi.fundPage(year.value),
    ])
    if (q.status === 'fulfilled') {
      quota.value = q.value
      budgetInput.value = String(q.value.budget)
    } else {
      bannerError.value = q.reason instanceof Error ? q.reason.message : '额度读取失败'
    }
    if (v.status === 'fulfilled') vouchers.value = v.value.items
    if (r.status === 'fulfilled') reversals.value = r.value.items
    if (p.status === 'fulfilled') page.value = p.value
  } finally {
    loading.value = false
  }
}

async function onYearChange() {
  linkResult.value = null
  await reloadAll()
}

async function saveBudget() {
  const budget = Number(budgetInput.value)
  if (!Number.isFinite(budget) || budget < 0) {
    bannerError.value = '请输入合法的年度预算金额'
    return
  }
  actionBusy.value = true
  bannerError.value = ''
  try {
    const snap = await fundApi.setBudget(year.value, budget, budgetRemark.value)
    quota.value = snap
    showToast(`${year.value} 年度保护额度已登记：${formatMoney(budget)} 元（各年度独立生效）`)
    await loadYears()
  } catch (error) {
    bannerError.value = error instanceof Error ? error.message : '额度登记失败'
  } finally {
    actionBusy.value = false
  }
}

async function submitCreate() {
  const amount = Number(createForm.amount)
  if (!createForm.project.trim() || !createForm.purpose.trim()) {
    createMessage.value = { ok: false, text: '请同时填写拨付项目与用途说明' }
    return
  }
  if (!Number.isFinite(amount) || amount <= 0) {
    createMessage.value = { ok: false, text: '请输入大于 0 的核拨金额' }
    return
  }
  actionBusy.value = true
  createMessage.value = null
  try {
    const result = await fundApi.createVoucher({
      project: createForm.project.trim(),
      purpose: createForm.purpose.trim(),
      year: year.value,
      amount,
      allocation_no: createForm.allocation_no.trim() || undefined,
    })
    const checks = result.checks
    const advice =
      checks?.endanger_level && checks.endanger_level !== '未评估' && checks.recommended_funding
        ? ` 该项目濒危等级「${checks.endanger_level}」对应建议金额 `
          + `${formatMoney(checks.recommended_funding)} 元（仅作核拨建议，硬上限以年度剩余额度为准）。`
        : checks?.project_verified
          ? ' 拨付项目核对通过（已确认项目）。'
          : ' 提醒：项目未在已确认项目库中，请补做项目核对。'
    createMessage.value = { ok: true, text: `${result.message}${advice}` }
    createForm.project = ''
    createForm.purpose = ''
    createForm.allocation_no = ''
    await reloadAll()
  } catch (error) {
    createMessage.value = {
      ok: false,
      text: error instanceof Error ? error.message : '核拨占用被拒绝',
    }
    await reloadAll()
  } finally {
    actionBusy.value = false
  }
}

async function runContentionDemo() {
  actionBusy.value = true
  contentionResults.value = []
  const stamp = Date.now() % 1_000_000
  const claims = [
    { name: '争用甲（华北豹栖息地保护）', allocation_no: `DEMO-CA-${stamp}` },
    { name: '争用乙（朱鹮种群复壮）', allocation_no: `DEMO-CB-${stamp}` },
  ]
  const settled = await Promise.allSettled(
    claims.map((c) =>
      fundApi.createVoucher({
        project: c.name,
        purpose: '并发争用年度最后剩余额度',
        year: year.value,
        amount: 100000,
        allocation_no: c.allocation_no,
      }),
    ),
  )
  contentionResults.value = settled.map((s, idx) => {
    if (s.status === 'fulfilled') {
      return { ok: true, text: `${claims[idx].name}：占用成功，凭单 ${s.value.voucher.voucher_no}` }
    }
    const msg = s.reason instanceof Error ? s.reason.message : '占用失败'
    return { ok: false, text: `${claims[idx].name}：被额度规则拦截 —— ${msg}` }
  })
  actionBusy.value = false
  await reloadAll()
}

function openPayment(v: VoucherRecord) {
  dialog.value = {
    kind: 'payment', voucher: v,
    amount: String(v.remaining_amount), note: '',
    refund: '', destination: '', reason: '', payments: [],
  }
}

function openReversal(v: VoucherRecord) {
  dialog.value = {
    kind: 'reversal', voucher: v, amount: '', note: '',
    refund: String(v.occupation_amount),
    destination: '退回该保护年度额度财政账户',
    reason: '', payments: [],
  }
}

async function openQuery(v: VoucherRecord) {
  try {
    const result = await fundApi.queryVoucher(v.id)
    dialog.value = {
      kind: 'query', voucher: result.voucher,
      amount: '', note: '', refund: '', destination: '', reason: '',
      payments: result.voucher.payments ?? [],
    }
  } catch (error) {
    bannerError.value = error instanceof Error ? error.message : '查明失败'
  }
}

async function submitDialog() {
  const d = dialog.value
  if (!d) return
  actionBusy.value = true
  try {
    if (d.kind === 'payment') {
      const amount = Number(d.amount)
      if (!Number.isFinite(amount) || amount <= 0) throw new Error('请输入合法的拨付金额')
      const result = await fundApi.confirmPayment(d.voucher.id, amount, d.note)
      showToast(result.message)
      dialog.value = null
    } else if (d.kind === 'reversal') {
      const refund = Number(d.refund || 0)
      if (!d.destination.trim()) throw new Error('请标明退款去向')
      if (!Number.isFinite(refund) || refund < 0) throw new Error('退款金额不合法')
      const result = await fundApi.registerReversal({
        voucher_id: d.voucher.id,
        refund_amount: refund,
        refund_destination: d.destination.trim(),
        reason: d.reason.trim(),
      })
      showToast(result.message)
      dialog.value = null
    }
    await reloadAll()
  } catch (error) {
    bannerError.value = error instanceof Error ? error.message : '操作失败'
  } finally {
    actionBusy.value = false
  }
}

async function resolveAttempt(p: PaymentRecord, outcome: 'success' | 'failed') {
  try {
    const result = await fundApi.resolvePayment(p.id, outcome, '弹窗查明')
    showToast(result.message)
    await reloadAll()
    if (dialog.value?.kind === 'query') {
      const current = dialog.value
      const refreshed = await fundApi.queryVoucher(current.voucher.id)
      dialog.value = {
        ...current,
        voucher: refreshed.voucher,
        payments: refreshed.voucher.payments ?? [],
      }
    }
  } catch (error) {
    bannerError.value = error instanceof Error ? error.message : '查明处理失败'
  }
}

async function resumeFull(v: VoucherRecord) {
  actionBusy.value = true
  try {
    const result = await fundApi.resume(v.id)
    showToast(result.message)
    await reloadAll()
  } catch (error) {
    bannerError.value = error instanceof Error ? error.message : '续做失败'
  } finally {
    actionBusy.value = false
  }
}

async function completeVoucher(v: VoucherRecord) {
  try {
    const result = await fundApi.complete(v.id)
    showToast(result.message)
    await reloadAll()
  } catch (error) {
    bannerError.value = error instanceof Error ? error.message : '办结失败'
  }
}

async function cancelVoucher(v: VoucherRecord) {
  const reason = window.prompt(`取消凭单 ${v.voucher_no} 的原因（仅未拨款凭单可取消）：`, '项目撤销')
  if (reason === null) return
  try {
    const result = await fundApi.cancel(v.id, reason)
    showToast(result.message)
    await reloadAll()
  } catch (error) {
    bannerError.value = error instanceof Error ? error.message : '取消失败'
  }
}

async function confirmReversalRow(target: number | ReversalRecord) {
  const id = typeof target === 'number' ? target : target.id
  try {
    const result = await fundApi.confirmReversal(id)
    showToast(result.message)
    await reloadAll()
  } catch (error) {
    bannerError.value = error instanceof Error ? error.message : '冲销确认失败'
  }
}

async function rejectReversalRow(id: number) {
  if (!window.confirm(`确认驳回冲销单 #${id}？驳回不会释放额度。`)) return
  try {
    const result = await fundApi.rejectReversal(id, '工作台驳回')
    showToast(result.message)
    await reloadAll()
  } catch (error) {
    bannerError.value = error instanceof Error ? error.message : '驳回失败'
  }
}

async function queryLink() {
  const no = linkNo.value.trim()
  if (!no) return
  try {
    const result = await fundApi.allocationVouchers(no)
    linkResult.value = { no, count: result.total }
  } catch (error) {
    bannerError.value = error instanceof Error ? error.message : '关联查询失败'
    linkResult.value = null
  }
}

async function seedDemo() {
  try {
    const result = await fundApi.seedDemo()
    showToast(result.message)
    await loadYears()
    await reloadAll()
  } catch (error) {
    bannerError.value = error instanceof Error ? error.message : '演示场景写入失败'
  }
}

async function resetDemo() {
  if (!window.confirm('将清空经费管控台账并重建标准演示场景，确认继续？')) return
  try {
    const result = await fundApi.resetDemo()
    year.value = '2026'
    linkNo.value = 'FUND-2026-003'
    linkResult.value = null
    showToast(result.message)
    await loadYears()
    await reloadAll()
  } catch (error) {
    bannerError.value = error instanceof Error ? error.message : '重置失败'
  }
}

onMounted(async () => {
  await loadYears()
  await reloadAll()
})
</script>

<style scoped>
.fund-control-page .fc-year-bar {
  align-items: flex-end;
}
.fc-year-bar select {
  font: inherit;
  border: 1px solid #9eafa4;
  border-radius: 6px;
  padding: 8px 10px;
  min-width: 130px;
  background: #fff;
}
.fc-budget-remark {
  flex: 1;
  min-width: 200px;
}
.fc-banner {
  margin: 8px 0;
  font-size: 13px;
}
.fc-toast {
  background: #e6ede7;
  border: 1px solid #708c70;
  color: #163e32;
  border-radius: 8px;
  padding: 10px 14px;
  font-size: 13px;
  margin: 8px 0;
}
.fc-card-danger .stat-value {
  color: #b42318;
}
.fc-quota-track {
  height: 10px;
  background: #e6ede7;
  border-radius: 999px;
  overflow: hidden;
  margin: 4px 0 6px;
}
.fc-quota-track-used {
  height: 100%;
  background: linear-gradient(90deg, #708c70, #ab6e29);
  border-radius: 999px;
  transition: width 0.4s ease;
}
.fc-panel {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 16px 18px;
  margin: 16px 0;
}
.fc-panel h3 {
  margin: 0 0 12px;
  font-size: 17px;
  color: #192e27;
}
.fc-panel h4 {
  margin: 18px 0 10px;
  font-size: 15px;
  color: #344e40;
}
.fc-hint {
  font-size: 12px;
  color: var(--muted);
  font-weight: 400;
}
.fc-create-form {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: 12px;
  align-items: end;
}
.fc-field-wide {
  grid-column: span 2;
}
.fc-form-actions {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
}
.fc-form-message {
  margin: 12px 0 0;
  font-size: 13px;
}
.fc-ok {
  color: #166534;
}
.fc-error-text {
  color: #b42318;
}
.fc-contention {
  margin-top: 10px;
  padding: 10px 12px;
  background: #fafbfc;
  border: 1px dashed var(--border);
  border-radius: 8px;
  font-size: 13px;
}
.fc-contention p {
  margin: 4px 0;
}
.fc-num {
  font-variant-numeric: tabular-nums;
  text-align: right;
  white-space: nowrap;
}
.fc-diff {
  color: #ab6e29;
  font-weight: 600;
}
.fc-purpose-cell {
  max-width: 260px;
  font-size: 12px;
  color: #475569;
}
.fc-row-actions {
  min-width: 230px;
}
.fc-link-warn {
  color: #ab6e29;
}
.fc-link-danger {
  color: #b42318;
}
.fc-badge {
  display: inline-block;
  padding: 2px 9px;
  border-radius: 999px;
  font-size: 12px;
  white-space: nowrap;
}
.fc-badge-ok {
  background: #dcfce7;
  color: #166534;
}
.fc-badge-warn {
  background: #fef3c7;
  color: #92400e;
}
.fc-badge-info {
  background: #dbeafe;
  color: #1e40af;
}
.fc-badge-danger {
  background: #fee2e2;
  color: #991b1b;
}
.fc-badge-muted {
  background: #e5e7eb;
  color: #374151;
}
.fc-muted-text {
  font-size: 12px;
  color: var(--muted);
}
.fc-rule {
  font-size: 12px;
  color: var(--muted);
  background: #f2f5f0;
  border-radius: 6px;
  padding: 8px 10px;
}
.fc-link-bar {
  display: flex;
  gap: 10px;
  align-items: center;
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.fc-link-input {
  font: inherit;
  border: 1px solid #9eafa4;
  border-radius: 6px;
  padding: 8px 10px;
  min-width: 240px;
}
.fc-link-result {
  font-size: 13px;
  color: #166534;
}
.fc-api-path {
  font-size: 11px;
  background: #f1f5f9;
  padding: 2px 6px;
  border-radius: 4px;
  white-space: nowrap;
}
.fc-modal {
  width: min(620px, 100%);
}
.fc-dialog-context {
  font-size: 13px;
  color: #344e40;
  background: #f2f5f0;
  border-radius: 8px;
  padding: 10px 12px;
  margin: 0 0 14px;
}
.fc-payment-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  padding: 8px 0;
  border-bottom: 1px solid #f0f2f5;
  font-size: 13px;
}
@media (max-width: 720px) {
  .fc-field-wide {
    grid-column: span 1;
  }
  .fc-row-actions {
    min-width: 0;
  }
}
</style>
