<template>
  <section class="annual-fund-panel" data-testid="annual-fund-panel">
    <div class="afp-head">
      <h3>年度报告 · 资金页（经费占用凭单关联）</h3>
      <div class="afp-year">
        <input v-model="year" data-testid="afp-year-input" aria-label="报告年度" />
        <button class="btn primary" data-testid="afp-query" type="button" :disabled="loading" @click="load">
          {{ loading ? '读取中…' : '读取资金页' }}
        </button>
      </div>
    </div>

    <p v-if="error" class="error-text" role="alert">{{ error }}</p>
    <p v-else-if="!page && !loading" class="afp-hint">输入报告年度后读取资金页：按拨付编号关联经费占用凭单。</p>

    <template v-if="page">
      <div class="stat-row">
        <article class="stat-card">
          <span class="stat-label">年度预算</span>
          <strong class="stat-value">{{ formatMoney(page.quota.budget) }}</strong>
        </article>
        <article class="stat-card">
          <span class="stat-label">已拨 + 占用待付</span>
          <strong class="stat-value">{{ formatMoney(page.quota.quota_used) }}</strong>
        </article>
        <article class="stat-card">
          <span class="stat-label">剩余额度</span>
          <strong class="stat-value">{{ formatMoney(page.quota.remaining) }}</strong>
        </article>
        <article class="stat-card">
          <span class="stat-label">本年净列支</span>
          <strong class="stat-value">{{ formatMoney(page.expenditure.net_expenditure) }}</strong>
        </article>
        <article class="stat-card">
          <span class="stat-label">冲销差额</span>
          <strong class="stat-value afp-diff">{{ formatMoney(page.expenditure.difference_total) }}</strong>
        </article>
      </div>

      <div class="table-scroll">
        <table class="data-table" data-testid="afp-allocation-table">
          <thead>
            <tr>
              <th>拨付编号</th>
              <th>占用凭单</th>
              <th>拨付项目</th>
              <th>占用金额</th>
              <th>确已拨付</th>
              <th>状态</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="a in page.allocations" :key="a.id" :data-testid="`afp-row-${a.id}`">
              <td>{{ a.allocation_no }}</td>
              <td>{{ a.voucher_no }}</td>
              <td>{{ a.project }}</td>
              <td>{{ formatMoney(a.occupation_amount) }}</td>
              <td>{{ formatMoney(a.paid_amount) }}</td>
              <td>{{ a.status }}</td>
            </tr>
            <tr v-if="!page.allocations.length">
              <td colspan="6" class="empty-state">该年度暂无经费占用凭单</td>
            </tr>
          </tbody>
        </table>
      </div>

      <h4 class="afp-subtitle">已冲销凭单（差额与退款去向单独标明，原金额不计本年实支）</h4>
      <div class="table-scroll">
        <table class="data-table" data-testid="afp-reversed-table">
          <thead>
            <tr>
              <th>冲销编号</th>
              <th>拨付编号</th>
              <th>原金额</th>
              <th>退款金额</th>
              <th>差额</th>
              <th>退款去向</th>
              <th>状态</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="r in page.expenditure.reversed_vouchers" :key="r.id">
              <td>{{ r.reversal_no }}</td>
              <td>{{ r.allocation_no }}</td>
              <td>{{ formatMoney(r.original_amount) }}</td>
              <td>{{ formatMoney(r.refund_amount) }}</td>
              <td class="afp-diff">{{ formatMoney(r.difference) }}</td>
              <td>{{ r.refund_destination }}</td>
              <td>{{ r.status }}</td>
            </tr>
            <tr v-if="!page.expenditure.reversed_vouchers.length">
              <td colspan="7" class="empty-state">暂无已确认冲销凭单</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p class="afp-rule">{{ page.rule }}</p>
    </template>
  </section>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'

import { fundApi, formatMoney, type FundPage } from '@/api/fund-control'

const year = ref('2026')
const page = ref<FundPage | null>(null)
const loading = ref(false)
const error = ref('')

async function load() {
  const y = year.value.trim()
  if (!y) {
    error.value = '请输入报告年度'
    return
  }
  loading.value = true
  error.value = ''
  try {
    page.value = await fundApi.fundPage(y)
  } catch (e) {
    page.value = null
    error.value = e instanceof Error ? e.message : '资金页读取失败'
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.annual-fund-panel {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 16px 18px;
  margin: 16px 0;
}
.afp-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.afp-head h3 {
  margin: 0;
  font-size: 17px;
  color: #192e27;
}
.afp-year {
  display: flex;
  gap: 8px;
  align-items: center;
}
.afp-year input {
  font: inherit;
  border: 1px solid #9eafa4;
  border-radius: 6px;
  padding: 8px 10px;
  width: 120px;
}
.afp-hint {
  color: var(--muted);
  font-size: 13px;
}
.afp-subtitle {
  margin: 18px 0 10px;
  font-size: 15px;
  color: #344e40;
}
.afp-diff {
  color: #ab6e29;
  font-weight: 600;
}
.afp-rule {
  font-size: 12px;
  color: var(--muted);
  background: #f2f5f0;
  border-radius: 6px;
  padding: 8px 10px;
  margin-top: 12px;
}
</style>
