# 非遗文化传承保护平台

非遗传承人、保护单位和专家协作管理非遗项目申报、传承人认定、技艺记录、文化活动组织和濒危等级评估，确保每项非遗技艺得到系统性记录与活态传承。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 非遗项目 | `heritage_item` | 项目档案 | 项目名称、所属类别、申报地区 |
| 传承人名录 | `inheritor` | 传承人 | 姓名、代表技艺、传承谱系 |
| 技艺实录 | `skill_record` | 记录影像 | 关联项目、记录日期、记录形式 |
| 传习所 | `workshop` | 传习场所 | 场所名称、依托单位、学员容量 |
| 授徒记录 | `training` | 授徒台账 | 师傅姓名、徒弟姓名、传授技艺 |
| 展演活动 | `exhibition` | 活动方案 | 活动名称、展演形式、举办时间 |
| 田野调查 | `survey` | 调查报告 | 调查地点、调查对象、发现内容 |
| 濒危评估 | `endangerment` | 评估档案 | 评估项目、濒危等级、评估依据 |
| 专项经费 | `funding` | 经费拨付 | 拨款项目、拨付金额、用途说明 |
| 专家评审 | `audit` | 评审意见 | 评审项目、评审专家、评审结论 |
| 文献档案 | `documentation` | 文献条目 | 文献标题、文献类型、索引编号 |
| 修复保护 | `restoration` | 修复记录 | 修复对象、病害描述、修复方案 |
| 文创开发 | `product_dev` | 产品档案 | 产品名称、融入技艺、设计稿号 |
| 民俗节庆 | `festival` | 节庆安排 | 节庆名称、举办地点、时间安排 |
| 数字档案 | `digital_archive` | 数字化 | 源文件、格式转换、分辨率 |
| 合作交流 | `cooperation` | 合作协议 | 合作方、合作内容、签署日期 |
| 知识产权 | `rights` | 产权登记 | 权利类型、登记号、权利人 |
| 年度报告 | `annual_report` | 年报档案 | 报告年度、完成事项、资金使用 |

## 经费年度额度管控（占用凭单 + 冲销闭环）

在「专项经费」按濒危等级给出建议金额的基础上，新增按**保护年度独立生效**的额度硬控制：
核拨时新增「经费占用凭单」，同时核对拨付项目、用途说明与该年度剩余额度；
`已拨金额 + 仍占用待付金额` 合计不得超过该年度预算，不能借用其他年度余额。

- 领域引擎：`backend/app/fund_control.py`（SQLite 独立表 `fc_year_quota / fc_voucher / fc_payment / fc_reversal`，
  检查与落账在 `BEGIN IMMEDIATE` 事务内完成，进程内另有串行锁，并发争用同一剩余额度只成一笔）。
- 路由：`backend/app/routers/fund_control.py`；通用资源适配：`backend/app/services/fund_voucher.py`
  （`/api/fund_voucher`、`/api/fund_reversal` 与统一工作台/CSV 路由共用）。
- 前端控制台：`frontend/src/views/FundControlView.vue`（导航「经费额度管控」，路径 `/fund-control`）；
  年度报告工作台内嵌 `frontend/src/components/AnnualFundPanel.vue` 资金页。
- 规则要点：
  - 冲销单先登记（`待确认`，不释放额度），确认真实冲销后才把凭单置为 `已冲销` 并释放**归属年度原金额**；
    重复确认同一冲销幂等，不会再次释放。
  - 部分拨付按笔确认，可凭同一凭单多次 `续做`；确认中断的笔次可登记为 `确认中` 并查明为
    `已拨付`（入账续做）或 `未成功`（不计已拨，占用仍独占）。
  - 同一拨付编号只能关联一张占用凭单，有效待付金额不会同时被另一拨付承诺。
  - 年度报告资金页通过 `GET /api/funding/allocations/{拨付编号}/vouchers` 按拨付编号关联凭单；
    列支只统计对应年度确已拨付金额，已冲销凭单在资金页单列`差额`与`退款去向`，原金额不再计入本年实支。
- 主要接口（业务拒绝统一返回 HTTP 200 + `{ok:false,message,code}`）：

```text
GET  /api/fund-control/years                 年度额度列表
GET  /api/fund-control/quota?year=2026      年度额度快照（预算/已拨/占用待付/剩余/已释放）
PUT  /api/fund-control/quota                 登记/调整年度预算 {year,budget,remark}
GET  /api/fund-control/vouchers              凭单台账（year/status/keyword）
POST /api/fund-control/vouchers              核拨并占用 {project,purpose,year,amount,allocation_no?}
POST /api/fund-control/vouchers/{id}/payments   确认部分拨付 {amount,note?}
POST /api/fund-control/vouchers/{id}/attempts    登记确认中断笔次
POST /api/fund-control/vouchers/{id}/resume      凭同一凭单续做（不传金额补齐剩余）
GET  /api/fund-control/vouchers/{id}/query       查明拨付笔次
POST /api/fund-control/payments/{pid}/resolve    查明结果 {outcome: success|failed}
POST /api/fund-control/vouchers/{id}/complete|cancel|unsuccessful
GET  /api/fund-control/reversals             冲销单列表
POST /api/fund-control/reversals              登记冲销 {voucher_id|allocation_no,refund_amount,refund_destination,reason}
POST /api/fund-control/reversals/{id}/confirm 确认冲销（幂等释放）
POST /api/fund-control/reversals/{id}/reject   驳回（不释放）
GET  /api/fund-control/annual-fund-page/{year} 年度报告资金页（凭单关联+列支+冲销明细）
GET  /api/fund-control/expenditure/{year}     列支台账
GET  /api/funding/allocations/{allocation_no}/vouchers  经费接口按拨付编号关联凭单
POST /api/fund-control/seed-demo|reset-demo   标准演示场景（2026 剩 10 万、两笔争用、CX-2026-0001 待确认）
```

- 测试：`backend/tests/test_fund_control.py`（16 条，覆盖年度隔离、并发争用、冲销幂等、
  部分拨付/中断查明、资金页列支与 HTTP/通用资源接口）。服务启动时会幂等写入与需求叙述同构的演示场景。

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
