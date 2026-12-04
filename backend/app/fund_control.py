"""年度保护额度与经费占用凭单控制引擎。

需求规则（与财务核拨管控要求逐条对应）：

1. 年度保护额度按保护年度独立生效：每个年度有独立预算，核拨口径为
   「已拨金额 + 仍占用待付金额」合计不得超过该年度预算，不能借用其他年度余额。
2. 新增「经费占用凭单」：核拨时同时核对拨付项目、用途和该年度剩余额度；
   额度检查与凭单落账在同一个 ``BEGIN IMMEDIATE`` 写事务内完成，
   进程内再加串行锁，两笔拨付同时争用同一剩余额度时只有一笔能占用成功。
3. 只有真实冲销（确认）才释放其归属年度的原金额；重复确认同一冲销幂等，
   不会再次释放。额度占用直接由凭单状态派生，结构上不存在重复释放。
4. 部分拨付按笔确认，确认中断后可凭同一凭单续做，或查明该笔未成功；
   有效待付凭单的金额在额度口径中始终被独占，不会同时被另一拨付承诺。
5. 经费办结后，年度报告资金页可经经费接口按「拨付编号」关联经费占用凭单。
6. 列支只收对应年度确已拨付的款；已冲销凭单单列差额与退款去向，
   不再把原金额当作本年实支。

存储复用 :mod:`app.store` 的 SQLite 数据库（与各业务模块同一个文件），
但经费管控使用独立表，保证一次操作跨「额度/凭单/拨付笔次/冲销」多实体的原子性。
"""
from __future__ import annotations

import math
import sqlite3
import threading
from datetime import datetime
from typing import Any

from app.store import store

# ---- 状态与口径常量 ----

YEAR_QUOTA_TABLE = "fc_year_quota"
VOUCHER_TABLE = "fc_voucher"
PAYMENT_TABLE = "fc_payment"
REVERSAL_TABLE = "fc_reversal"

# 凭单状态
VOUCHER_PENDING = "有效待付"        # 已占用、尚未拨付
VOUCHER_PARTIAL = "部分拨付"        # 已有确认拨付、尚有待付
VOUCHER_DONE = "已办结"             # 占用金额全部拨付完成
VOUCHER_REVERSED = "已冲销"         # 冲销已确认，原额度释放
VOUCHER_CANCELLED = "已取消"        # 核拨取消（未拨款），占用释放
VOUCHER_FAILED = "查明未成功"       # 整笔拨付查明未成功，占用释放

# 仍计入年度额度占用的状态（已拨 + 占用待付的合计口径）
ACTIVE_VOUCHER_STATUSES = (VOUCHER_PENDING, VOUCHER_PARTIAL, VOUCHER_DONE)
# 仍可登记/确认拨付的状态：办结、冲销、取消、查明未成功后都不能再拨付
PAYABLE_VOUCHER_STATUSES = (VOUCHER_PENDING, VOUCHER_PARTIAL)
# 额度已释放、不再占用预算的状态
RELEASED_VOUCHER_STATUSES = (VOUCHER_REVERSED, VOUCHER_CANCELLED, VOUCHER_FAILED)

PAYMENT_CONFIRMING = "确认中"
PAYMENT_PAID = "已拨付"
PAYMENT_FAILED = "未成功"

REVERSAL_PENDING = "待确认"
REVERSAL_CONFIRMED = "已确认"
REVERSAL_REJECTED = "已驳回"

_EPS = 0.005  # 金额按分（两位小数）比较的容差


class FundControlError(Exception):
    """经费管控业务规则错误；``code`` 供接口层区分，``details`` 携带上下文。"""

    def __init__(self, message: str, *, code: str = "rule_violation",
                 details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _money(value: Any, field: str = "金额") -> float:
    """把入参规范化为两位小数的非负金额。"""
    if value is None or value == "":
        raise FundControlError(f"{field}不能为空", code="invalid_amount")
    if isinstance(value, bool):
        raise FundControlError(f"{field}不能是布尔值", code="invalid_amount")
    try:
        amount = float(value)
    except (TypeError, ValueError):
        raise FundControlError(f"{field}不是合法金额：{value!r}", code="invalid_amount") from None
    if not math.isfinite(amount):
        raise FundControlError(f"{field}不是合法金额：{value!r}", code="invalid_amount")
    if amount < 0:
        raise FundControlError(f"{field}不能为负数：{amount}", code="invalid_amount")
    return round(amount + 0.0, 2)


def _year_text(year: Any) -> str:
    text = str(year or "").strip()
    if not text:
        raise FundControlError("保护年度不能为空", code="missing_year")
    if text.endswith("年度"):
        text = text[:-2]
    return text


SCHEMA_SQL = [
    f"""
    CREATE TABLE IF NOT EXISTS {YEAR_QUOTA_TABLE} (
        year TEXT PRIMARY KEY,
        budget REAL NOT NULL DEFAULT 0,
        remark TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL
    )
    """,
    f"""
    CREATE TABLE IF NOT EXISTS {VOUCHER_TABLE} (
        id INTEGER PRIMARY KEY,
        voucher_no TEXT NOT NULL UNIQUE,
        allocation_no TEXT NOT NULL DEFAULT '',
        funding_id INTEGER,
        project TEXT NOT NULL,
        purpose TEXT NOT NULL DEFAULT '',
        year TEXT NOT NULL,
        occupation_amount REAL NOT NULL,
        paid_amount REAL NOT NULL DEFAULT 0,
        status TEXT NOT NULL,
        reversal_id INTEGER,
        remark TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    f"CREATE INDEX IF NOT EXISTS idx_fc_voucher_year ON {VOUCHER_TABLE}(year)",
    f"""
    CREATE UNIQUE INDEX IF NOT EXISTS ux_fc_voucher_allocation
        ON {VOUCHER_TABLE}(allocation_no) WHERE allocation_no <> ''
    """,
    f"""
    CREATE TABLE IF NOT EXISTS {PAYMENT_TABLE} (
        id INTEGER PRIMARY KEY,
        voucher_id INTEGER NOT NULL,
        payment_no TEXT NOT NULL UNIQUE,
        amount REAL NOT NULL,
        status TEXT NOT NULL,
        note TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    f"CREATE INDEX IF NOT EXISTS idx_fc_payment_voucher ON {PAYMENT_TABLE}(voucher_id)",
    f"""
    CREATE TABLE IF NOT EXISTS {REVERSAL_TABLE} (
        id INTEGER PRIMARY KEY,
        reversal_no TEXT NOT NULL UNIQUE,
        voucher_id INTEGER NOT NULL,
        allocation_no TEXT NOT NULL DEFAULT '',
        year TEXT NOT NULL,
        original_amount REAL NOT NULL,
        reversed_amount REAL NOT NULL,
        refund_amount REAL NOT NULL DEFAULT 0,
        refund_destination TEXT NOT NULL DEFAULT '',
        difference REAL NOT NULL DEFAULT 0,
        reason TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL,
        released_amount REAL NOT NULL DEFAULT 0,
        confirmed_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    f"CREATE INDEX IF NOT EXISTS idx_fc_reversal_year ON {REVERSAL_TABLE}(year)",
]


class FundControlService:
    """经费额度 / 占用凭单 / 拨付笔次 / 冲销的领域引擎。"""

    def __init__(self) -> None:
        # 进程内串行化；跨进程/多连接由 SQLite BEGIN IMMEDIATE 写锁兜底。
        self._lock = threading.RLock()

    # ------------------------------------------------------------------
    # 存储基础
    # ------------------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        conn = store.connect()
        conn.row_factory = sqlite3.Row
        for stmt in SCHEMA_SQL:
            conn.execute(stmt)
        conn.commit()
        return conn

    @staticmethod
    def _next_code(conn: sqlite3.Connection, table: str, column: str, prefix: str,
                   year: str | None = None) -> str:
        """生成业务编号：``前缀-年度-四位序号``（无年度则全局序号）。"""
        if year is not None:
            like = f"{prefix}-{year}-%"
            row = conn.execute(
                f"SELECT {column} AS code FROM {table} WHERE {column} LIKE ? "
                f"ORDER BY id DESC LIMIT 1",
                (like,),
            ).fetchone()
            seq = 1
            if row and row["code"]:
                tail = str(row["code"]).rsplit("-", 1)[-1]
                if tail.isdigit():
                    seq = int(tail) + 1
            return f"{prefix}-{year}-{seq:04d}"
        row = conn.execute(f"SELECT COALESCE(MAX(id), 0) AS m FROM {table}").fetchone()
        return f"{prefix}-{int(row['m']) + 1:04d}"

    # ------------------------------------------------------------------
    # 视图序列化（同时输出英文规范键与平台惯用中文键，方便接口与台账展示）
    # ------------------------------------------------------------------

    @staticmethod
    def _voucher_dict(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        get = row.__getitem__ if isinstance(row, sqlite3.Row) else lambda k: row.get(k)
        occupation = round(float(get("occupation_amount") or 0), 2)
        paid = round(float(get("paid_amount") or 0), 2)
        remaining = round(max(0.0, occupation - paid), 2)
        status = get("status")
        data = {
            "id": get("id"),
            "voucher_no": get("voucher_no"),
            "凭单编号": get("voucher_no"),
            "allocation_no": get("allocation_no") or "",
            "拨付编号": get("allocation_no") or "",
            "funding_id": get("funding_id"),
            "project": get("project"),
            "拨付项目": get("project"),
            "purpose": get("purpose") or "",
            "用途说明": get("purpose") or "",
            "year": str(get("year")),
            "保护年度": str(get("year")),
            "年度": str(get("year")),
            "occupation_amount": occupation,
            "占用金额": occupation,
            "核拨金额": occupation,
            "paid_amount": paid,
            "已拨金额": paid,
            "已拨付金额": paid,
            "remaining_amount": remaining,
            "剩余待付": remaining,
            "status": status,
            "状态": status,
            "reversal_id": get("reversal_id"),
            "remark": get("remark") or "",
            "备注说明": get("remark") or "",
            "created_at": get("created_at"),
            "updated_at": get("updated_at"),
        }
        # 通用工作台按 status 渲染当前状态，pending/abnormal 保持与平台记录同构。
        data["pending"] = status in (VOUCHER_PENDING, VOUCHER_PARTIAL)
        data["abnormal"] = status in (VOUCHER_FAILED, VOUCHER_REVERSED)
        return data

    @staticmethod
    def _payment_dict(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        get = row.__getitem__ if isinstance(row, sqlite3.Row) else lambda k: row.get(k)
        amount = round(float(get("amount") or 0), 2)
        status = get("status")
        return {
            "id": get("id"),
            "payment_no": get("payment_no"),
            "拨付笔次编号": get("payment_no"),
            "voucher_id": get("voucher_id"),
            "amount": amount,
            "拨付金额": amount,
            "status": status,
            "状态": status,
            "note": get("note") or "",
            "备注说明": get("note") or "",
            "created_at": get("created_at"),
            "updated_at": get("updated_at"),
        }

    @staticmethod
    def _reversal_dict(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        get = row.__getitem__ if isinstance(row, sqlite3.Row) else lambda k: row.get(k)
        original = round(float(get("original_amount") or 0), 2)
        reversed_amount = round(float(get("reversed_amount") or 0), 2)
        refund = round(float(get("refund_amount") or 0), 2)
        difference = round(float(get("difference") or 0), 2)
        released = round(float(get("released_amount") or 0), 2)
        status = get("status")
        return {
            "id": get("id"),
            "reversal_no": get("reversal_no"),
            "冲销编号": get("reversal_no"),
            "voucher_id": get("voucher_id"),
            "allocation_no": get("allocation_no") or "",
            "拨付编号": get("allocation_no") or "",
            "year": str(get("year")),
            "归属年度": str(get("year")),
            "保护年度": str(get("year")),
            "original_amount": original,
            "原金额": original,
            "reversed_amount": reversed_amount,
            "冲销金额": reversed_amount,
            "refund_amount": refund,
            "退款金额": refund,
            "refund_destination": get("refund_destination") or "",
            "退款去向": get("refund_destination") or "",
            "difference": difference,
            "差额": difference,
            "reason": get("reason") or "",
            "冲销原因": get("reason") or "",
            "status": status,
            "状态": status,
            "released_amount": released,
            "释放金额": released,
            "confirmed_at": get("confirmed_at"),
            "确认时间": get("confirmed_at"),
            "created_at": get("created_at"),
            "updated_at": get("updated_at"),
        }

    # ------------------------------------------------------------------
    # 年度额度
    # ------------------------------------------------------------------

    def set_year_budget(self, year: Any, budget: Any, remark: str = "") -> dict[str, Any]:
        """登记/调整某保护年度的预算额度（按年度独立，不影响其他年度）。"""
        y = _year_text(year)
        amount = _money(budget, "年度预算")
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    f"""
                    INSERT INTO {YEAR_QUOTA_TABLE}(year, budget, remark, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(year) DO UPDATE SET
                        budget=excluded.budget,
                        remark=excluded.remark,
                        updated_at=excluded.updated_at
                    """,
                    (y, amount, (remark or "").strip(), _now()),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
        return self.quota_snapshot(y)

    def _usage_from_rows(self, year: str,
                         vouchers: list[sqlite3.Row]) -> dict[str, float | int]:
        active = [r for r in vouchers if r["status"] in ACTIVE_VOUCHER_STATUSES]
        disbursed = round(sum(float(r["paid_amount"] or 0) for r in active), 2)
        occupied_pending = round(
            sum(max(0.0, float(r["occupation_amount"] or 0) - float(r["paid_amount"] or 0))
                for r in active),
            2,
        )
        quota_used = round(disbursed + occupied_pending, 2)
        return {
            "voucher_count": len(vouchers),
            "active_voucher_count": len(active),
            "disbursed": disbursed,
            "occupied_pending": occupied_pending,
            "quota_used": quota_used,
        }

    def quota_snapshot(self, year: Any) -> dict[str, Any]:
        """某年度额度的完整占用快照。"""
        y = _year_text(year)
        conn = self._connect()
        try:
            quota_row = conn.execute(
                f"SELECT * FROM {YEAR_QUOTA_TABLE} WHERE year=?", (y,)
            ).fetchone()
            voucher_rows = conn.execute(
                f"SELECT * FROM {VOUCHER_TABLE} WHERE year=? ORDER BY id", (y,)
            ).fetchall()
            reversal_rows = conn.execute(
                f"SELECT * FROM {REVERSAL_TABLE} WHERE year=? AND status=?",
                (y, REVERSAL_CONFIRMED),
            ).fetchall()
        finally:
            conn.close()

        budget = round(float(quota_row["budget"] or 0), 2) if quota_row else 0.0
        usage = self._usage_from_rows(y, list(voucher_rows))
        released = round(sum(float(r["released_amount"] or r["original_amount"] or 0)
                             for r in reversal_rows), 2)
        remaining = round(budget - float(usage["quota_used"]), 2)
        pending_reversal_count = self._count_pending_reversals(y)
        snapshot = {
            "year": y,
            "保护年度": y,
            "registered": quota_row is not None,
            "budget": budget,
            "年度预算": budget,
            "remark": quota_row["remark"] if quota_row else "",
            **usage,
            "已拨金额": usage["disbursed"],
            "disbursed_amount": usage["disbursed"],
            "占用待付": usage["occupied_pending"],
            "occupied_pending_amount": usage["occupied_pending"],
            "quota_used": usage["quota_used"],
            "额度已用合计": usage["quota_used"],
            "remaining": remaining,
            "剩余额度": remaining,
            "remaining_amount": remaining,
            "released": released,
            "已释放冲销额度": released,
            "pending_reversal_count": pending_reversal_count,
            "待确认冲销数": pending_reversal_count,
            "year_isolated": True,
            "cross_year_borrowing_allowed": False,
        }
        return snapshot

    def _count_pending_reversals(self, year: str) -> int:
        conn = self._connect()
        try:
            row = conn.execute(
                f"SELECT COUNT(*) AS c FROM {REVERSAL_TABLE} WHERE year=? AND status=?",
                (year, REVERSAL_PENDING),
            ).fetchone()
            return int(row["c"])
        finally:
            conn.close()

    def list_year_quotas(self) -> list[dict[str, Any]]:
        """列出所有登记过的年度额度快照（不含跨年度调剂）。"""
        conn = self._connect()
        try:
            years = [r["year"] for r in conn.execute(
                f"SELECT year FROM {YEAR_QUOTA_TABLE} ORDER BY year"
            ).fetchall()]
            voucher_years = [r["year"] for r in conn.execute(
                f"SELECT DISTINCT year FROM {VOUCHER_TABLE} ORDER BY year"
            ).fetchall()]
        finally:
            conn.close()
        result = []
        for y in sorted(set(years) | set(voucher_years)):
            snap = self.quota_snapshot(y)
            result.append(snap)
        return result

    # ------------------------------------------------------------------
    # 项目核对（复用濒危等级建议金额；核对结果随凭单返回，不阻断结构化登记）
    # ------------------------------------------------------------------

    def check_project(self, project: str) -> dict[str, Any]:
        """核对拨付项目：是否存在已确认项目，及其濒危等级与建议金额。"""
        name = (project or "").strip()
        result: dict[str, Any] = {
            "project": name,
            "project_verified": False,
            "endanger_level": None,
            "recommended_funding": None,
            "multiplier": None,
            "source": None,
        }
        if not name:
            return result
        try:
            from app.business import calculate_funding_priority
            priority = calculate_funding_priority(name)
        except Exception:
            priority = None
        confirmed_names = {
            str(r.get("项目名称", ""))
            for r in store.rows("heritage_item") if r.get("status") == "已确认"
        }
        result["project_verified"] = name in confirmed_names
        if priority:
            result["endanger_level"] = priority.get("endanger_level")
            result["recommended_funding"] = priority.get("recommended_funding")
            result["multiplier"] = priority.get("multiplier")
            result["priority"] = priority.get("priority")
        return result

    # ------------------------------------------------------------------
    # 经费占用凭单
    # ------------------------------------------------------------------

    def _find_voucher_conn(self, conn: sqlite3.Connection, *,
                           voucher_id: Any = None, allocation_no: str | None = None,
                           voucher_no: str | None = None) -> sqlite3.Row | None:
        if voucher_id is not None and str(voucher_id).strip() != "":
            key = str(voucher_id).strip()
            if key.isdigit():
                row = conn.execute(
                    f"SELECT * FROM {VOUCHER_TABLE} WHERE id=?", (int(key),)
                ).fetchone()
                if row:
                    return row
            row = conn.execute(
                f"SELECT * FROM {VOUCHER_TABLE} WHERE voucher_no=? OR allocation_no=?",
                (key, key),
            ).fetchone()
            if row:
                return row
        if voucher_no:
            row = conn.execute(
                f"SELECT * FROM {VOUCHER_TABLE} WHERE voucher_no=?", (voucher_no,)
            ).fetchone()
            if row:
                return row
        if allocation_no:
            row = conn.execute(
                f"SELECT * FROM {VOUCHER_TABLE} WHERE allocation_no=?", (allocation_no,)
            ).fetchone()
            if row:
                return row
            # 兼容经费模块登记编号 / 数字 id 作为拨付编号
            funding = self._find_funding_row(allocation_no)
            if funding is not None:
                fid = funding.get("id")
                if fid is not None:
                    row = conn.execute(
                        f"SELECT * FROM {VOUCHER_TABLE} WHERE funding_id=?", (fid,)
                    ).fetchone()
                    if row:
                        return row
        return None

    @staticmethod
    def _find_funding_row(allocation_no: str) -> dict[str, Any] | None:
        """在专项经费模块中按登记编号/拨付编号/id 找拨付记录。"""
        key = str(allocation_no or "").strip()
        if not key:
            return None
        rows = store.rows("funding")
        for r in rows:
            if str(r.get("登记编号", "")) == key or str(r.get("拨付编号", "")) == key:
                return r
        if key.isdigit():
            for r in rows:
                if int(r.get("id", -1)) == int(key):
                    return r
        return None

    def create_voucher(self, *, project: Any, purpose: Any, year: Any, amount: Any,
                       allocation_no: str | None = None, voucher_no: str | None = None,
                       funding_id: int | None = None, remark: str = "",
                       sync_funding: bool = True,
                       client_token: str | None = None) -> dict[str, Any]:
        """核拨并新增经费占用凭单：核对项目/用途/年度剩余额度后原子占用。

        额度不足时抛出 :class:`FundControlError`（code=quota_exceeded），
        不产生凭单、不占用额度。
        """
        project_name = str(project or "").strip()
        purpose_text = str(purpose or "").strip()
        y = _year_text(year)
        occupation = _money(amount, "核拨金额")
        if not project_name:
            raise FundControlError("核拨核对未通过：拨付项目不能为空", code="missing_project")
        if not purpose_text:
            raise FundControlError("核拨核对未通过：用途说明不能为空", code="missing_purpose")
        if occupation <= 0:
            raise FundControlError("核拨金额必须大于0", code="invalid_amount")

        checks = self.check_project(project_name)

        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")

                quota_row = conn.execute(
                    f"SELECT * FROM {YEAR_QUOTA_TABLE} WHERE year=?", (y,)
                ).fetchone()
                if quota_row is None:
                    raise FundControlError(
                        f"保护年度 {y} 尚未登记年度保护额度（年度预算），"
                        f"请先登记该年度额度；额度按保护年度独立生效",
                        code="quota_not_registered",
                        details={"year": y},
                    )
                budget = round(float(quota_row["budget"] or 0), 2)

                # 并发争用下的累积占用口径（本事务已持立即写锁，读到的是最新已提交数据）
                voucher_rows = conn.execute(
                    f"SELECT * FROM {VOUCHER_TABLE} WHERE year=?", (y,)
                ).fetchall()
                usage = self._usage_from_rows(y, list(voucher_rows))
                used = float(usage["quota_used"])
                remaining = round(budget - used, 2)
                if occupation > remaining + _EPS:
                    raise FundControlError(
                        f"年度{y}保护额度不足，已拦住本次累积超支："
                        f"年度预算 {budget:.2f} 元，已拨与有效占用待付合计 {used:.2f} 元，"
                        f"剩余额度 {remaining:.2f} 元，本次核拨 {occupation:.2f} 元，"
                        f"超出 {round(occupation - remaining, 2):.2f} 元。"
                        f"额度按保护年度独立生效，不能借用其他年度余额。",
                        code="quota_exceeded",
                        details={
                            "year": y, "budget": budget, "used": used,
                            "remaining": remaining, "requested": occupation,
                            "shortfall": round(occupation - remaining, 2),
                        },
                    )

                alloc_no = (allocation_no or "").strip()
                if not alloc_no:
                    alloc_no = self._next_code(conn, VOUCHER_TABLE, "allocation_no", "FUND", y)
                # 同一拨付编号不得重复占用（一笔拨付对应一张有效凭单）
                dup = conn.execute(
                    f"SELECT id, voucher_no, status FROM {VOUCHER_TABLE} "
                    f"WHERE allocation_no=?", (alloc_no,)
                ).fetchone()
                if dup is not None:
                    raise FundControlError(
                        f"拨付编号「{alloc_no}」已关联占用凭单 {dup['voucher_no']}"
                        f"（状态：{dup['status']}）；该笔金额已处于额度占用中，"
                        f"不能再承诺给别的拨付。",
                        code="allocation_already_occupied",
                        details={"allocation_no": alloc_no,
                                "voucher_id": dup["id"], "voucher_no": dup["voucher_no"]},
                    )

                vno = (voucher_no or "").strip() or self._next_code(
                    conn, VOUCHER_TABLE, "voucher_no", "ZYPD", y
                )
                if conn.execute(
                    f"SELECT 1 FROM {VOUCHER_TABLE} WHERE voucher_no=?", (vno,)
                ).fetchone():
                    raise FundControlError(f"凭单编号 {vno} 已存在", code="duplicate_voucher_no")

                note_parts = []
                if checks["project_verified"]:
                    level = checks.get("endanger_level")
                    rec = checks.get("recommended_funding")
                    if level and level != "未评估":
                        note_parts.append(
                            f"项目核对通过；濒危等级「{level}」建议金额"
                            f"{rec:.0f}元（仅作核拨建议，额度以年度预算为准）"
                        )
                    else:
                        note_parts.append("拨付项目核对通过（已确认项目）")
                else:
                    note_parts.append(
                        f"提醒：拨付项目「{project_name}」未在已确认非遗项目中找到，"
                        f"请补做项目核对"
                    )
                if remark:
                    note_parts.append(remark.strip())
                note = "；".join(note_parts)

                now = _now()
                cur = conn.execute(
                    f"""
                    INSERT INTO {VOUCHER_TABLE} (
                        voucher_no, allocation_no, funding_id, project, purpose, year,
                        occupation_amount, paid_amount, status, reversal_id, remark,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, NULL, ?, ?, ?)
                    """,
                    (vno, alloc_no, funding_id, project_name, purpose_text, y,
                     occupation, VOUCHER_PENDING, note, now, now),
                )
                vid = int(cur.lastrowid)
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

        voucher = self.get_voucher(vid)
        funding_info = None
        if sync_funding:
            funding_info = self._sync_funding_record(voucher)
            if funding_info and funding_info.get("id"):
                self._attach_funding_id(vid, int(funding_info["id"]))
                voucher = self.get_voucher(vid)

        quota = self.quota_snapshot(y)
        return {
            "voucher": voucher,
            "entry": voucher,
            "quota": quota,
            "checks": checks,
            "funding": funding_info,
            "message": f"经费占用凭单 {voucher['voucher_no']} 已核拨占用 "
                       f"{occupation:.2f} 元（拨付编号 {voucher['allocation_no']}），"
                       f"{y}年度剩余额度 {quota['remaining']:.2f} 元",
        }

    def _attach_funding_id(self, voucher_id: int, funding_id: int) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    f"UPDATE {VOUCHER_TABLE} SET funding_id=?, updated_at=? WHERE id=?",
                    (funding_id, _now(), voucher_id),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _sync_funding_record(self, voucher: dict[str, Any]) -> dict[str, Any] | None:
        """把凭单对应的拨付同步到专项经费模块（按拨付编号关联，供经费接口联查）。"""
        try:
            from app.services.funding import FundingService

            alloc_no = voucher["allocation_no"]
            existing = self._find_funding_row(alloc_no)
            if existing is not None:
                return existing
            fsvc = FundingService()
            entry, _missing = fsvc.create_entry({
                "拨款项目": voucher["project"],
                "拨付金额": voucher["occupation_amount"],
                "用途说明": voucher["purpose"],
                "拨付日期": datetime.now().date().isoformat(),
                "登记编号": alloc_no,
                "负责人": "财务核拨岗",
                "生效版本": "v1",
                "备注说明": f"由经费占用凭单 {voucher['voucher_no']} 核拨生成；"
                            f"保护年度{voucher['year']}；年度额度内占用",
            })
            if entry is not None:
                fsvc.run_action(int(entry["id"]), "核拨经费")
                return store.find("funding", int(entry["id"])) or entry
        except Exception:
            # 经费模块同步失败不应回滚已成立的额度凭单；凭单仍可按编号关联。
            return None
        return None

    def get_voucher(self, key: Any) -> dict[str, Any]:
        conn = self._connect()
        try:
            row = self._find_voucher_conn(conn, voucher_id=key)
            if row is None:
                raise FundControlError(f"经费占用凭单不存在：{key}", code="voucher_not_found")
            voucher = self._voucher_dict(row)
            payments = conn.execute(
                f"SELECT * FROM {PAYMENT_TABLE} WHERE voucher_id=? ORDER BY id",
                (row["id"],),
            ).fetchall()
            voucher["payments"] = [self._payment_dict(p) for p in payments]
            voucher["拨付笔次"] = voucher["payments"]
            if row["reversal_id"]:
                rev = conn.execute(
                    f"SELECT * FROM {REVERSAL_TABLE} WHERE id=?", (row["reversal_id"],)
                ).fetchone()
                if rev:
                    voucher["reversal"] = self._reversal_dict(rev)
            return voucher
        finally:
            conn.close()

    def list_vouchers(self, *, year: str | None = None, status: str | None = None,
                       keyword: str | None = None) -> list[dict[str, Any]]:
        sql = f"SELECT * FROM {VOUCHER_TABLE} WHERE 1=1"
        params: list[Any] = []
        if year:
            sql += " AND year=?"
            params.append(_year_text(year))
        if status:
            sql += " AND status=?"
            params.append(status)
        if keyword:
            like = f"%{str(keyword).strip()}%"
            sql += (" AND (voucher_no LIKE ? OR allocation_no LIKE ? OR project LIKE ? "
                    "OR purpose LIKE ? OR remark LIKE ?)")
            params.extend([like, like, like, like, like])
        sql += " ORDER BY id"
        conn = self._connect()
        try:
            rows = conn.execute(sql, params).fetchall()
            return [self._voucher_dict(r) for r in rows]
        finally:
            conn.close()

    def vouchers_for_allocation(self, allocation_no: str) -> list[dict[str, Any]]:
        """经费接口：按拨付编号关联经费占用凭单（含拨付笔次与冲销信息）。"""
        key = str(allocation_no or "").strip()
        if not key:
            raise FundControlError("拨付编号不能为空", code="missing_allocation_no")
        conn = self._connect()
        try:
            row = self._find_voucher_conn(conn, allocation_no=key)
            if row is None:
                return []
            voucher = self._voucher_dict(row)
            payments = conn.execute(
                f"SELECT * FROM {PAYMENT_TABLE} WHERE voucher_id=? ORDER BY id",
                (row["id"],),
            ).fetchall()
            voucher["payments"] = [self._payment_dict(p) for p in payments]
            voucher["拨付笔次"] = voucher["payments"]
            rev_row = None
            if row["reversal_id"]:
                rev_row = conn.execute(
                    f"SELECT * FROM {REVERSAL_TABLE} WHERE id=?", (row["reversal_id"],)
                ).fetchone()
            if rev_row is None:
                rev_row = conn.execute(
                    f"SELECT * FROM {REVERSAL_TABLE} WHERE voucher_id=? "
                    f"ORDER BY id DESC LIMIT 1", (row["id"],)
                ).fetchone()
            if rev_row:
                voucher["reversal"] = self._reversal_dict(rev_row)
            funding = self._find_funding_row(key)
            if funding is None and row["funding_id"]:
                funding = store.find("funding", int(row["funding_id"]))
            voucher["funding"] = funding
            return [voucher]
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # 部分拨付 / 续做 / 查明
    # ------------------------------------------------------------------

    def confirm_payment(self, voucher_key: Any, amount: Any, *,
                        payment_no: str | None = None, note: str = "") -> dict[str, Any]:
        """确认一笔（部分）拨付；可对同一凭单多次调用，即中断后续做。

        ``payment_no`` 相同的重复提交按幂等处理，不重复增加已拨金额。
        """
        pay_amount = _money(amount, "拨付金额")
        if pay_amount <= 0:
            raise FundControlError("拨付金额必须大于0", code="invalid_amount")
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                voucher_row = self._find_voucher_conn(conn, voucher_id=voucher_key)
                if voucher_row is None:
                    raise FundControlError(f"经费占用凭单不存在：{voucher_key}",
                                           code="voucher_not_found")
                if voucher_row["status"] not in PAYABLE_VOUCHER_STATUSES:
                    raise FundControlError(
                        f"凭单 {voucher_row['voucher_no']} 当前状态为"
                        f"「{voucher_row['status']}」，不能再确认拨付",
                        code="voucher_not_active",
                        details={"status": voucher_row["status"]},
                    )

                if payment_no:
                    old = conn.execute(
                        f"SELECT * FROM {PAYMENT_TABLE} WHERE payment_no=?",
                        (payment_no,),
                    ).fetchone()
                    if old is not None:
                        conn.commit()
                        return {
                            "idempotent": True,
                            "payment": self._payment_dict(old),
                            "voucher": self.get_voucher(voucher_row["id"]),
                            "quota": self.quota_snapshot(voucher_row["year"]),
                            "message": f"拨付笔次 {payment_no} 已确认过，重复提交不再重复入账",
                        }

                occupation = round(float(voucher_row["occupation_amount"] or 0), 2)
                paid = round(float(voucher_row["paid_amount"] or 0), 2)
                remaining = round(occupation - paid, 2)
                if pay_amount > remaining + _EPS:
                    raise FundControlError(
                        f"本次确认拨付 {pay_amount:.2f} 元，超过凭单 {voucher_row['voucher_no']} "
                        f"剩余待付 {remaining:.2f} 元；请按实际部分拨付金额确认或续做补齐",
                        code="payment_exceeds_remaining",
                        details={"remaining": remaining, "requested": pay_amount},
                    )

                pno = (payment_no or "").strip()
                if not pno:
                    seq_row = conn.execute(
                        f"SELECT COALESCE(MAX(id), 0) AS m FROM {PAYMENT_TABLE} "
                        f"WHERE voucher_id=?", (voucher_row["id"],)
                    ).fetchone()
                    pno = f"BF-{voucher_row['voucher_no']}-{int(seq_row['m']) + 1:03d}"
                now = _now()
                cur = conn.execute(
                    f"""
                    INSERT INTO {PAYMENT_TABLE}
                        (voucher_id, payment_no, amount, status, note, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (voucher_row["id"], pno, pay_amount, PAYMENT_PAID,
                     (note or "").strip(), now, now),
                )
                payment_id = int(cur.lastrowid)
                new_paid = round(paid + pay_amount, 2)
                new_status = VOUCHER_DONE if new_paid >= occupation - _EPS else VOUCHER_PARTIAL
                conn.execute(
                    f"UPDATE {VOUCHER_TABLE} SET paid_amount=?, status=?, updated_at=? "
                    f"WHERE id=?",
                    (new_paid, new_status, now, voucher_row["id"]),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

        voucher = self.get_voucher(voucher_key)
        payment = next((p for p in voucher["payments"] if p["id"] == payment_id), None)
        quota = self.quota_snapshot(voucher["year"])
        if voucher["status"] == VOUCHER_DONE:
            msg = (f"凭单 {voucher['voucher_no']} 已足额拨付并办结，"
                   f"累计已拨 {voucher['paid_amount']:.2f} 元")
        else:
            msg = (f"凭单 {voucher['voucher_no']} 确认部分拨付 {pay_amount:.2f} 元，"
                   f"累计已拨 {voucher['paid_amount']:.2f} 元，"
                   f"剩余待付 {voucher['remaining_amount']:.2f} 元，可凭同一凭单续做")
        return {"idempotent": False, "payment": payment, "entry": voucher,
                "voucher": voucher, "quota": quota, "message": msg}

    def begin_payment(self, voucher_key: Any, amount: Any, *,
                      payment_no: str | None = None, note: str = "") -> dict[str, Any]:
        """登记一笔「确认中」的拨付尝试（用于模拟确认中断、待查明的场景）。"""
        attempt = _money(amount, "拨付尝试金额")
        if attempt <= 0:
            raise FundControlError("拨付金额必须大于0", code="invalid_amount")
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                voucher_row = self._find_voucher_conn(conn, voucher_id=voucher_key)
                if voucher_row is None:
                    raise FundControlError(f"经费占用凭单不存在：{voucher_key}",
                                           code="voucher_not_found")
                if voucher_row["status"] not in PAYABLE_VOUCHER_STATUSES:
                    raise FundControlError(
                        f"凭单状态为「{voucher_row['status']}」，不能登记拨付尝试",
                        code="voucher_not_active")
                remaining = round(
                    float(voucher_row["occupation_amount"] or 0)
                    - float(voucher_row["paid_amount"] or 0), 2)
                if attempt > remaining + _EPS:
                    raise FundControlError(
                        f"拨付尝试金额 {attempt:.2f} 超过剩余待付 {remaining:.2f}",
                        code="payment_exceeds_remaining")
                pno = (payment_no or "").strip()
                if not pno:
                    seq_row = conn.execute(
                        f"SELECT COALESCE(MAX(id),0) AS m FROM {PAYMENT_TABLE} "
                        f"WHERE voucher_id=?", (voucher_row["id"],)
                    ).fetchone()
                    pno = f"BF-{voucher_row['voucher_no']}-{int(seq_row['m']) + 1:03d}"
                if conn.execute(
                    f"SELECT 1 FROM {PAYMENT_TABLE} WHERE payment_no=?", (pno,)
                ).fetchone():
                    raise FundControlError(f"拨付笔次编号 {pno} 已存在",
                                            code="duplicate_payment_no")
                now = _now()
                cur = conn.execute(
                    f"""
                    INSERT INTO {PAYMENT_TABLE}
                        (voucher_id, payment_no, amount, status, note, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (voucher_row["id"], pno, attempt, PAYMENT_CONFIRMING,
                     (note or "确认中断，待查明").strip(), now, now),
                )
                conn.commit()
                pid = int(cur.lastrowid)
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
        return {"payment": self._get_payment(pid), "voucher": self.get_voucher(voucher_key),
                "message": f"已登记确认中的拨付笔次 {pno}，可续做确认或查明未成功"}

    def _get_payment(self, payment_id: Any) -> dict[str, Any]:
        conn = self._connect()
        try:
            row = conn.execute(
                f"SELECT * FROM {PAYMENT_TABLE} WHERE id=? OR payment_no=?",
                (payment_id, str(payment_id)),
            ).fetchone()
            if row is None:
                raise FundControlError(f"拨付笔次不存在：{payment_id}",
                                       code="payment_not_found")
            return self._payment_dict(row)
        finally:
            conn.close()

    def resolve_payment(self, payment_id: Any, outcome: str, *,
                        note: str = "") -> dict[str, Any]:
        """查明中断笔次的结果：``success`` 确认拨付入账；``failed`` 查明未成功。"""
        outcome_map = {
            "success": PAYMENT_PAID, "paid": PAYMENT_PAID, "confirmed": PAYMENT_PAID,
            "已拨付": PAYMENT_PAID, "确认": PAYMENT_PAID, "续做": PAYMENT_PAID,
            "failed": PAYMENT_FAILED, "unsuccessful": PAYMENT_FAILED,
            "未成功": PAYMENT_FAILED, "查明未成功": PAYMENT_FAILED,
        }
        raw_outcome = str(outcome or "").strip()
        normalized = outcome_map.get(raw_outcome) or outcome_map.get(raw_outcome.lower())
        if normalized is None:
            raise FundControlError(
                f"查明结果不合法：{outcome!r}（应为 success/failed 或 已拨付/未成功）",
                code="invalid_outcome")
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                pay_row = conn.execute(
                    f"SELECT * FROM {PAYMENT_TABLE} WHERE id=? OR payment_no=?",
                    (payment_id, str(payment_id)),
                ).fetchone()
                if pay_row is None:
                    raise FundControlError(f"拨付笔次不存在：{payment_id}",
                                           code="payment_not_found")
                if pay_row["status"] != PAYMENT_CONFIRMING:
                    conn.commit()
                    return {
                        "idempotent": True,
                        "payment": self._payment_dict(pay_row),
                        "voucher": self.get_voucher(pay_row["voucher_id"]),
                        "message": f"拨付笔次 {pay_row['payment_no']} 已查明为"
                                   f"「{pay_row['status']}」，重复查明不再处理",
                    }
                now = _now()
                if normalized == PAYMENT_PAID:
                    vrow = conn.execute(
                        f"SELECT * FROM {VOUCHER_TABLE} WHERE id=?",
                        (pay_row["voucher_id"],),
                    ).fetchone()
                    occupation = round(float(vrow["occupation_amount"] or 0), 2)
                    paid = round(float(vrow["paid_amount"] or 0), 2)
                    amount = round(float(pay_row["amount"] or 0), 2)
                    if paid + amount > occupation + _EPS:
                        raise FundControlError(
                            f"中断笔次 {pay_row['payment_no']} 金额 {amount:.2f} 入账后"
                            f"将超过凭单占用 {occupation:.2f}",
                            code="payment_exceeds_remaining")
                    new_paid = round(paid + amount, 2)
                    new_status = VOUCHER_DONE if new_paid >= occupation - _EPS else VOUCHER_PARTIAL
                    conn.execute(
                        f"UPDATE {PAYMENT_TABLE} SET status=?, note=?, updated_at=? WHERE id=?",
                        (PAYMENT_PAID, (note or pay_row["note"]).strip(), now, pay_row["id"]),
                    )
                    conn.execute(
                        f"UPDATE {VOUCHER_TABLE} SET paid_amount=?, status=?, updated_at=? "
                        f"WHERE id=?",
                        (new_paid, new_status, now, vrow["id"]),
                    )
                else:
                    conn.execute(
                        f"UPDATE {PAYMENT_TABLE} SET status=?, note=?, updated_at=? WHERE id=?",
                        (PAYMENT_FAILED,
                         (note or "查明该笔拨付未成功，不计入已拨").strip(),
                         now, pay_row["id"]),
                    )
                conn.commit()
                pid = int(pay_row["id"])
                vid = int(pay_row["voucher_id"])
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
        payment = self._get_payment(pid)
        voucher = self.get_voucher(vid)
        return {
            "idempotent": False,
            "payment": payment,
            "entry": voucher,
            "voucher": voucher,
            "quota": self.quota_snapshot(voucher["year"]),
            "message": (f"拨付笔次 {payment['payment_no']} 查明为「{PAYMENT_PAID}」，"
                        f"已按同一凭单续做入账" if normalized == PAYMENT_PAID
                        else f"拨付笔次 {payment['payment_no']} 查明未成功，"
                             f"该金额不计入已拨，凭单仍可续做或另行处理"),
        }

    def resume_voucher(self, voucher_key: Any, amount: Any = None, *,
                       note: str = "中断后续做") -> dict[str, Any]:
        """凭同一凭单续做拨付：不传金额时补齐剩余待付。"""
        voucher = self.get_voucher(voucher_key)
        if amount is None or str(amount).strip() == "":
            amount = voucher["remaining_amount"]
        return self.confirm_payment(voucher_key, amount, note=note)

    def query_payment_status(self, voucher_key: Any) -> dict[str, Any]:
        """查明凭单下各拨付笔次的确认状态（中断后查明）。"""
        voucher = self.get_voucher(voucher_key)
        confirming = [p for p in voucher["payments"] if p["status"] == PAYMENT_CONFIRMING]
        failed = [p for p in voucher["payments"] if p["status"] == PAYMENT_FAILED]
        return {
            "voucher": voucher,
            "entry": voucher,
            "confirming_payments": confirming,
            "failed_payments": failed,
            "message": (f"凭单 {voucher['voucher_no']} 有 {len(confirming)} 笔确认中、"
                        f"{len(failed)} 笔未成功拨付；可续做确认或标记未成功"),
        }

    def complete_voucher(self, voucher_key: Any) -> dict[str, Any]:
        """经费办结：足额拨付后的凭单置为已办结，供年度报告资金页关联。"""
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = self._find_voucher_conn(conn, voucher_id=voucher_key)
                if row is None:
                    raise FundControlError(f"经费占用凭单不存在：{voucher_key}",
                                           code="voucher_not_found")
                if row["status"] == VOUCHER_DONE:
                    conn.commit()
                    return {"idempotent": True, "voucher": self.get_voucher(row["id"]),
                            "message": f"凭单 {row['voucher_no']} 已办结，重复办结不再变更"}
                if row["status"] not in ACTIVE_VOUCHER_STATUSES:
                    raise FundControlError(
                        f"凭单状态为「{row['status']}」，不能办结",
                        code="voucher_not_active")
                occupation = round(float(row["occupation_amount"] or 0), 2)
                paid = round(float(row["paid_amount"] or 0), 2)
                if paid < occupation - _EPS:
                    raise FundControlError(
                        f"凭单 {row['voucher_no']} 尚有 {round(occupation - paid, 2):.2f} 元"
                        f"未拨付，不能办结；请续做拨付，或取消/冲销该凭单",
                        code="not_fully_paid")
                conn.execute(
                    f"UPDATE {VOUCHER_TABLE} SET status=?, updated_at=? WHERE id=?",
                    (VOUCHER_DONE, _now(), row["id"]),
                )
                conn.commit()
                vid = int(row["id"])
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
        voucher = self.get_voucher(vid)
        return {"idempotent": False, "entry": voucher, "voucher": voucher,
                "message": f"经费凭单 {voucher['voucher_no']} 已办结，"
                           f"年度报告资金页可按拨付编号 {voucher['allocation_no']} 关联"}

    def cancel_voucher(self, voucher_key: Any, reason: str = "") -> dict[str, Any]:
        """取消尚未拨款的凭单并释放其年度占用。"""
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = self._find_voucher_conn(conn, voucher_id=voucher_key)
                if row is None:
                    raise FundControlError(f"经费占用凭单不存在：{voucher_key}",
                                           code="voucher_not_found")
                if row["status"] in RELEASED_VOUCHER_STATUSES:
                    raise FundControlError(
                        f"凭单已是「{row['status']}」终态，不能取消",
                        code="voucher_terminal")
                if float(row["paid_amount"] or 0) > _EPS:
                    raise FundControlError(
                        f"凭单 {row['voucher_no']} 已有确认拨付，不能取消；"
                        f"请通过冲销流程处理已拨款项",
                        code="has_payments_use_reversal")
                note = (row["remark"] or "")
                if reason.strip():
                    note = f"{note}；取消原因：{reason.strip()}".strip("；")
                conn.execute(
                    f"UPDATE {VOUCHER_TABLE} SET status=?, remark=?, updated_at=? WHERE id=?",
                    (VOUCHER_CANCELLED, note, _now(), row["id"]),
                )
                conn.commit()
                vid = int(row["id"])
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
        voucher = self.get_voucher(vid)
        return {"entry": voucher, "voucher": voucher,
                "quota": self.quota_snapshot(voucher["year"]),
                "message": f"凭单 {voucher['voucher_no']} 已取消，占用额度已释放回"
                           f"{voucher['year']}年度"}

    def declare_voucher_unsuccessful(self, voucher_key: Any, reason: str = "") -> dict[str, Any]:
        """整笔拨付查明未成功（无任何确认已拨时），关闭凭单并释放占用。"""
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = self._find_voucher_conn(conn, voucher_id=voucher_key)
                if row is None:
                    raise FundControlError(f"经费占用凭单不存在：{voucher_key}",
                                           code="voucher_not_found")
                if row["status"] in RELEASED_VOUCHER_STATUSES:
                    raise FundControlError(
                        f"凭单已是「{row['status']}」终态", code="voucher_terminal")
                if float(row["paid_amount"] or 0) > _EPS:
                    raise FundControlError(
                        f"凭单 {row['voucher_no']} 已有确认拨付 "
                        f"{row['paid_amount']} 元；中断笔次请按笔查明（未成功笔次不计已拨）",
                        code="has_payments_use_payment_resolve")
                now = _now()
                conn.execute(
                    f"UPDATE {PAYMENT_TABLE} SET status=?, updated_at=? "
                    f"WHERE voucher_id=? AND status=?",
                    (PAYMENT_FAILED, now, row["id"], PAYMENT_CONFIRMING),
                )
                note = (row["remark"] or "")
                note = f"{note}；查明未成功：{reason.strip() or '拨付确认中断且核查未成功'}".strip("；")
                conn.execute(
                    f"UPDATE {VOUCHER_TABLE} SET status=?, remark=?, updated_at=? WHERE id=?",
                    (VOUCHER_FAILED, note, now, row["id"]),
                )
                conn.commit()
                vid = int(row["id"])
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
        voucher = self.get_voucher(vid)
        return {"entry": voucher, "voucher": voucher,
                "quota": self.quota_snapshot(voucher["year"]),
                "message": f"凭单 {voucher['voucher_no']} 已查明拨付未成功，"
                           f"有效占用已释放，该金额可由年度内其他拨付核拨使用"}

    # ------------------------------------------------------------------
    # 冲销（登记 → 确认释放，幂等）
    # ------------------------------------------------------------------

    def register_reversal(self, *, voucher_id: Any = None, allocation_no: str | None = None,
                          voucher_no: str | None = None, amount: Any = None,
                          refund_amount: Any = 0, refund_destination: str = "",
                          reason: str = "", reversal_no: str | None = None) -> dict[str, Any]:
        """登记一笔拨付冲销（年度报告资金页发起）。登记本身不释放额度。"""
        refund = _money(refund_amount, "退款金额")
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                voucher_row = self._find_voucher_conn(
                    conn, voucher_id=voucher_id, allocation_no=allocation_no,
                    voucher_no=voucher_no)
                if voucher_row is None:
                    raise FundControlError(
                        "未找到要冲销的经费占用凭单（请提供 voucher_id / voucher_no / 拨付编号）",
                        code="voucher_not_found")
                if voucher_row["status"] == VOUCHER_REVERSED:
                    raise FundControlError(
                        f"凭单 {voucher_row['voucher_no']} 的冲销已确认，不能重复登记",
                        code="already_reversed")
                if voucher_row["status"] in (VOUCHER_CANCELLED, VOUCHER_FAILED):
                    raise FundControlError(
                        f"凭单 {voucher_row['voucher_no']} 已是「{voucher_row['status']}」，"
                        f"无需冲销", code="voucher_terminal")
                pending = conn.execute(
                    f"SELECT id, reversal_no FROM {REVERSAL_TABLE} "
                    f"WHERE voucher_id=? AND status=?",
                    (voucher_row["id"], REVERSAL_PENDING),
                ).fetchone()
                if pending is not None:
                    raise FundControlError(
                        f"凭单 {voucher_row['voucher_no']} 已有待确认冲销单 "
                        f"{pending['reversal_no']}，请先确认或驳回，不能重复登记",
                        code="pending_reversal_exists",
                        details={"reversal_id": pending["id"],
                                 "reversal_no": pending["reversal_no"]})

                original = round(float(voucher_row["occupation_amount"] or 0), 2)
                reversed_amount = _money(amount, "冲销金额") if amount is not None and amount != "" \
                    else original
                if abs(reversed_amount - original) > _EPS:
                    raise FundControlError(
                        f"冲销金额 {reversed_amount:.2f} 与凭单原占用金额 {original:.2f} "
                        f"不一致；本管控按全额冲销释放归属年度原金额，请核对后登记",
                        code="partial_reversal_unsupported",
                        details={"original": original, "requested": reversed_amount})
                if refund > original + _EPS:
                    raise FundControlError(
                        f"退款金额 {refund:.2f} 不能超过原金额 {original:.2f}",
                        code="refund_exceeds_original")
                destination = (refund_destination or "").strip() or \
                    "退回该保护年度额度财政账户"
                difference = round(original - refund, 2)
                rno = (reversal_no or "").strip() or self._next_code(
                    conn, REVERSAL_TABLE, "reversal_no", "CX", voucher_row["year"])
                if conn.execute(
                    f"SELECT 1 FROM {REVERSAL_TABLE} WHERE reversal_no=?", (rno,)
                ).fetchone():
                    raise FundControlError(f"冲销编号 {rno} 已存在",
                                           code="duplicate_reversal_no")
                now = _now()
                cur = conn.execute(
                    f"""
                    INSERT INTO {REVERSAL_TABLE} (
                        reversal_no, voucher_id, allocation_no, year, original_amount,
                        reversed_amount, refund_amount, refund_destination, difference,
                        reason, status, released_amount, confirmed_at, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?, ?)
                    """,
                    (rno, voucher_row["id"], voucher_row["allocation_no"],
                     voucher_row["year"], original, reversed_amount, refund,
                     destination, difference, (reason or "").strip(),
                     REVERSAL_PENDING, now, now),
                )
                rid = int(cur.lastrowid)
                conn.execute(
                    f"UPDATE {VOUCHER_TABLE} SET reversal_id=?, updated_at=? WHERE id=?",
                    (rid, now, voucher_row["id"]),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
        reversal = self.get_reversal(rid)
        return {"reversal": reversal, "entry": reversal,
                "voucher": self.get_voucher(
                    reversal["voucher_id"]) if reversal else None,
                "message": f"冲销单 {reversal['reversal_no']} 已登记（待确认）："
                           f"归属{reversal['year']}年度原金额 {reversal['original_amount']:.2f} 元；"
                           f"确认后才释放该年度额度"}

    def get_reversal(self, reversal_id: Any) -> dict[str, Any]:
        conn = self._connect()
        try:
            row = conn.execute(
                f"SELECT * FROM {REVERSAL_TABLE} WHERE id=? OR reversal_no=?",
                (reversal_id, str(reversal_id)),
            ).fetchone()
            if row is None:
                raise FundControlError(f"冲销单不存在：{reversal_id}",
                                       code="reversal_not_found")
            return self._reversal_dict(row)
        finally:
            conn.close()

    def list_reversals(self, *, year: str | None = None,
                       status: str | None = None) -> list[dict[str, Any]]:
        sql = f"SELECT * FROM {REVERSAL_TABLE} WHERE 1=1"
        params: list[Any] = []
        if year:
            sql += " AND year=?"
            params.append(_year_text(year))
        if status:
            sql += " AND status=?"
            params.append(status)
        sql += " ORDER BY id"
        conn = self._connect()
        try:
            return [self._reversal_dict(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def confirm_reversal(self, reversal_id: Any) -> dict[str, Any]:
        """确认真实冲销：释放归属年度原金额。重复确认幂等，不再释放。"""
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                rev = conn.execute(
                    f"SELECT * FROM {REVERSAL_TABLE} WHERE id=? OR reversal_no=?",
                    (reversal_id, str(reversal_id)),
                ).fetchone()
                if rev is None:
                    raise FundControlError(f"冲销单不存在：{reversal_id}",
                                           code="reversal_not_found")
                if rev["status"] == REVERSAL_CONFIRMED:
                    # 幂等：不做任何再次释放的写入
                    conn.commit()
                    reversal = self._reversal_dict(rev)
                    return {
                        "already_confirmed": True,
                        "released": False,
                        "reversal": reversal,
                        "entry": reversal,
                        "quota": self.quota_snapshot(rev["year"]),
                        "message": f"冲销单 {rev['reversal_no']} 已确认过，"
                                   f"原金额 {float(rev['original_amount']):.2f} 元仅释放一次，"
                                   f"重复确认不再释放额度",
                    }
                if rev["status"] == REVERSAL_REJECTED:
                    raise FundControlError(
                        f"冲销单 {rev['reversal_no']} 已驳回，不能确认释放",
                        code="reversal_rejected")

                voucher = conn.execute(
                    f"SELECT * FROM {VOUCHER_TABLE} WHERE id=?", (rev["voucher_id"],)
                ).fetchone()
                now = _now()
                conn.execute(
                    f"""
                    UPDATE {REVERSAL_TABLE}
                    SET status=?, released_amount=original_amount, confirmed_at=?, updated_at=?
                    WHERE id=?
                    """,
                    (REVERSAL_CONFIRMED, now, now, rev["id"]),
                )
                if voucher is not None:
                    conn.execute(
                        f"UPDATE {VOUCHER_TABLE} SET status=?, updated_at=? WHERE id=?",
                        (VOUCHER_REVERSED, now, voucher["id"]),
                    )
                conn.commit()
                rid = int(rev["id"])
                year = rev["year"]
                rno = rev["reversal_no"]
                original = float(rev["original_amount"] or 0)
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
        reversal = self.get_reversal(rid)
        return {
            "already_confirmed": False,
            "released": True,
            "reversal": reversal,
            "entry": reversal,
            "voucher": self.get_voucher(reversal["voucher_id"]),
            "quota": self.quota_snapshot(year),
            "message": f"冲销单 {rno} 已确认真实冲销，释放{year}年度原金额 "
                       f"{original:.2f} 元；退款 {reversal['refund_amount']:.2f} 元，"
                       f"差额 {reversal['difference']:.2f} 元，"
                       f"退款去向：{reversal['refund_destination']}",
        }

    def reject_reversal(self, reversal_id: Any, reason: str = "") -> dict[str, Any]:
        """驳回冲销登记：不释放额度，凭单继续有效。"""
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                rev = conn.execute(
                    f"SELECT * FROM {REVERSAL_TABLE} WHERE id=? OR reversal_no=?",
                    (reversal_id, str(reversal_id)),
                ).fetchone()
                if rev is None:
                    raise FundControlError(f"冲销单不存在：{reversal_id}",
                                           code="reversal_not_found")
                if rev["status"] != REVERSAL_PENDING:
                    conn.commit()
                    return {"idempotent": True, "reversal": self._reversal_dict(rev),
                            "message": f"冲销单 {rev['reversal_no']} 已是「{rev['status']}」"}
                note = (rev["reason"] or "")
                if reason.strip():
                    note = f"{note}；驳回原因：{reason.strip()}".strip("；")
                conn.execute(
                    f"UPDATE {REVERSAL_TABLE} SET status=?, reason=?, updated_at=? WHERE id=?",
                    (REVERSAL_REJECTED, note, _now(), rev["id"]),
                )
                conn.commit()
                rid = int(rev["id"])
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
        reversal = self.get_reversal(rid)
        return {"reversal": reversal, "entry": reversal,
                "quota": self.quota_snapshot(reversal["year"]),
                "message": f"冲销单 {reversal['reversal_no']} 已驳回，未释放任何额度"}

    # ------------------------------------------------------------------
    # 年度报告资金页 / 列支
    # ------------------------------------------------------------------

    def expenditure_ledger(self, year: Any) -> dict[str, Any]:
        """列支台账：只收对应年度确已拨付的款；冲销凭单单列差额与退款去向。"""
        y = _year_text(year)
        vouchers = self.list_vouchers(year=y)
        reversals = self.list_reversals(year=y)
        confirmed_reversals = [r for r in reversals if r["status"] == REVERSAL_CONFIRMED]
        pending_reversals = [r for r in reversals if r["status"] == REVERSAL_PENDING]

        items: list[dict[str, Any]] = []
        confirmed_disbursed = 0.0
        refunded = 0.0
        net_expenditure = 0.0
        for v in vouchers:
            rev = next((r for r in confirmed_reversals
                        if r["voucher_id"] == v["id"]), None)
            paid = float(v["paid_amount"])
            refund = float(rev["refund_amount"]) if rev else 0.0
            net = round(max(0.0, paid - refund), 2) if rev else paid
            confirmed_disbursed = round(confirmed_disbursed + paid, 2)
            refunded = round(refunded + refund, 2)
            net_expenditure = round(net_expenditure + net, 2)
            items.append({
                "voucher_id": v["id"],
                "voucher_no": v["voucher_no"],
                "凭单编号": v["凭单编号"],
                "allocation_no": v["allocation_no"],
                "拨付编号": v["拨付编号"],
                "project": v["project"],
                "拨付项目": v["project"],
                "status": v["status"],
                "原占用金额": v["occupation_amount"],
                "确已拨付": paid,
                "refund_amount": refund,
                "退款金额": refund,
                "net_expenditure": net,
                "净列支": net,
                "reversed": rev is not None,
                "reversal": rev,
            })

        reversed_items = []
        for r in confirmed_reversals:
            v = next((v for v in vouchers if v["id"] == r["voucher_id"]), None)
            reversed_items.append({
                **r,
                "project": v["project"] if v else "",
                "拨付项目": v["project"] if v else "",
                "voucher_no": v["voucher_no"] if v else "",
                "原金额不得再计本年实支": True,
            })

        return {
            "year": y,
            "保护年度": y,
            "confirmed_disbursed": confirmed_disbursed,
            "列支基数_确已拨付合计": confirmed_disbursed,
            "refunded": refunded,
            "已退款项合计": refunded,
            "net_expenditure": net_expenditure,
            "本年实支_净列支": net_expenditure,
            "difference_total": round(sum(r["difference"] for r in confirmed_reversals), 2),
            "差额合计": round(sum(r["difference"] for r in confirmed_reversals), 2),
            "items": items,
            "reversed_vouchers": reversed_items,
            "已冲销凭单": reversed_items,
            "pending_reversals": pending_reversals,
            "待确认冲销": pending_reversals,
            "rule": "列支只统计本保护年度确已拨付金额；已冲销凭单按冲销单单列差额与退款去向，"
                    "原占用金额不再计入本年实支",
        }

    def annual_fund_page(self, year: Any) -> dict[str, Any]:
        """年度报告「资金页」：额度总览 + 按拨付编号关联的凭单 + 列支与冲销明细。"""
        y = _year_text(year)
        quota = self.quota_snapshot(y)
        ledger = self.expenditure_ledger(y)
        allocations = []
        for v in self.list_vouchers(year=y):
            linked = self.vouchers_for_allocation(v["allocation_no"]) if v["allocation_no"] else []
            enriched = linked[0] if linked else v
            allocations.append({
                **enriched,
                "fund_link": f"/api/funding/allocations/{v['allocation_no']}/vouchers"
                             if v["allocation_no"] else None,
            })
        return {
            "year": y,
            "报告年度": y,
            "quota": quota,
            "额度总览": quota,
            "allocations": allocations,
            "拨付凭单关联": allocations,
            "expenditure": ledger,
            "列支台账": ledger,
            "reversed_vouchers": ledger["reversed_vouchers"],
            "已冲销凭单明细": ledger["reversed_vouchers"],
            "pending_reversals": ledger["pending_reversals"],
            "rule": "资金页通过经费接口按拨付编号关联经费占用凭单；"
                    "额度按保护年度独立生效，已拨与有效占用待付合计不超过年度预算",
        }

    # ------------------------------------------------------------------
    # 演示场景（与需求叙述同构：2026 年度剩 10 万，两笔 10 万争用，
    # 另有一笔拨付的冲销正在年度报告中登记待确认）
    # ------------------------------------------------------------------

    def seed_demo_scenario(self) -> dict[str, Any]:
        """幂等写入需求叙述中的标准演示场景，并同步经费/年报台账。"""
        y = "2026"
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                exists = conn.execute(
                    f"SELECT 1 FROM {VOUCHER_TABLE} WHERE voucher_no='ZYPD-2026-0001'"
                ).fetchone()
                if exists is None:
                    now = "2026-01-15 09:00:00"
                    conn.execute(
                        f"INSERT INTO {YEAR_QUOTA_TABLE}(year, budget, remark, updated_at) "
                        f"VALUES (?, 1000000, '2026年度濒危保护专项额度（演示场景）', ?) "
                        f"ON CONFLICT(year) DO UPDATE SET budget=excluded.budget",
                        (y, now),
                    )
                    # V1：50 万已办结（皮影戏，严重濒危建议 50 万）
                    conn.execute(
                        f"""INSERT INTO {VOUCHER_TABLE}
                        (voucher_no, allocation_no, funding_id, project, purpose, year,
                         occupation_amount, paid_amount, status, reversal_id, remark,
                         created_at, updated_at)
                        VALUES ('ZYPD-2026-0001','FUND-2026-001',NULL,'皮影戏',
                         '皮影戏传承人抢救性记录、剧目复排与演出扶持', ?,
                         500000, 500000, ?, NULL,
                         '项目核对通过；濒危等级「严重濒危」建议金额500000元', ?, ?)""",
                        (y, VOUCHER_DONE, now, now),
                    )
                    v1 = int(conn.execute(
                        f"SELECT id FROM {VOUCHER_TABLE} WHERE voucher_no='ZYPD-2026-0001'"
                    ).fetchone()["id"])
                    conn.execute(
                        f"""INSERT INTO {PAYMENT_TABLE}
                        (voucher_id, payment_no, amount, status, note, created_at, updated_at)
                        VALUES (?, 'BF-ZYPD-2026-0001-001', 500000, '已拨付',
                         '首期全额核拨', ?, ?)""",
                        (v1, now, now),
                    )
                    # V2：30 万有效待付（苏绣，濒危建议 30 万）
                    conn.execute(
                        f"""INSERT INTO {VOUCHER_TABLE}
                        (voucher_no, allocation_no, funding_id, project, purpose, year,
                         occupation_amount, paid_amount, status, reversal_id, remark,
                         created_at, updated_at)
                        VALUES ('ZYPD-2026-0002','FUND-2026-002',NULL,'苏绣',
                         '苏绣传习所年度运转、学徒补贴与材料采购', ?,
                         300000, 0, ?, NULL,
                         '项目核对通过；濒危等级「濒危」建议金额300000元', ?, ?)""",
                        (y, VOUCHER_PENDING, now, now),
                    )
                    # V3：10 万已办结，冲销正在年度报告登记（待确认）
                    conn.execute(
                        f"""INSERT INTO {VOUCHER_TABLE}
                        (voucher_no, allocation_no, funding_id, project, purpose, year,
                         occupation_amount, paid_amount, status, reversal_id, remark,
                         created_at, updated_at)
                        VALUES ('ZYPD-2026-0003','FUND-2026-003',NULL,'剪纸',
                         '濒危剪纸纹样抢救采集与建档', ?,
                         100000, 100000, ?, NULL,
                         '项目核对通过；冲销登记中，待年度报告确认', ?, ?)""",
                        (y, VOUCHER_DONE, now, now),
                    )
                    v3 = int(conn.execute(
                        f"SELECT id FROM {VOUCHER_TABLE} WHERE voucher_no='ZYPD-2026-0003'"
                    ).fetchone()["id"])
                    conn.execute(
                        f"""INSERT INTO {PAYMENT_TABLE}
                        (voucher_id, payment_no, amount, status, note, created_at, updated_at)
                        VALUES (?, 'BF-ZYPD-2026-0003-001', 100000, '已拨付',
                         '采集经费全额拨付', ?, ?)""",
                        (v3, now, now),
                    )
                    conn.execute(
                        f"""INSERT INTO {REVERSAL_TABLE}
                        (reversal_no, voucher_id, allocation_no, year, original_amount,
                         reversed_amount, refund_amount, refund_destination, difference,
                         reason, status, released_amount, confirmed_at, created_at, updated_at)
                        VALUES ('CX-2026-0001', ?, 'FUND-2026-003', ?, 100000,
                         100000, 80000, '退回2026年度保护额度财政专户；差额2万元待追回',
                         20000, '剪纸纹样采集项目验收未通过，年度报告登记拨付冲销',
                         '待确认', 0, NULL, ?, ?)""",
                        (v3, y, now, now),
                    )
                    rid = int(conn.execute(
                        f"SELECT id FROM {REVERSAL_TABLE} WHERE reversal_no='CX-2026-0001'"
                    ).fetchone()["id"])
                    conn.execute(
                        f"UPDATE {VOUCHER_TABLE} SET reversal_id=? WHERE voucher_no='ZYPD-2026-0003'",
                        (rid,),
                    )
                    conn.commit()
                    seeded = True
                else:
                    conn.commit()
                    seeded = False
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

        # 同步平台既有模块台账（幂等 upsert），让专项经费/年报页面与凭单按编号互通
        self._seed_module_records()
        return {
            "seeded": seeded,
            "year": y,
            "quota": self.quota_snapshot(y),
            "voucher_count": len(self.list_vouchers(year=y)),
            "reversal_count": len(self.list_reversals(year=y)),
            "message": "演示场景就绪：2026年度预算100万，已拨与占用合计90万，剩余10万；"
                       "CX-2026-0001 冲销待确认",
        }

    def _seed_module_records(self) -> None:
        """把演示项目/评估/拨付/年报写入既有模块 JSON 台账（按业务编号幂等）。"""
        def upsert(module: str, match_field: str, match_value: str,
                   row: dict[str, Any]) -> None:
            with store.edit(module):
                rows = store.rows(module)
                target = next((r for r in rows if r.get(match_field) == match_value), None)
                if target is None:
                    max_id = max((int(r.get("id", 0)) for r in rows), default=0)
                    new_id = max(900, max_id + 1)
                    record = {"id": new_id, "status": "已确认", "pending": False,
                              "abnormal": False}
                    record.update(row)
                    rows.append(record)
                else:
                    target.update(row)

        upsert("heritage_item", "登记编号", "HERI-DEMO-001", {
            "项目名称": "皮影戏", "所属类别": "传统戏剧", "申报地区": "陕西省",
            "保护单位": "华县皮影保护中心", "登记编号": "HERI-DEMO-001",
            "负责人": "陈工", "生效版本": "v1",
            "备注说明": "演示场景项目（严重濒危）",
        })
        upsert("heritage_item", "登记编号", "HERI-DEMO-002", {
            "项目名称": "苏绣", "所属类别": "传统美术", "申报地区": "江苏省",
            "保护单位": "苏州刺绣研究所", "登记编号": "HERI-DEMO-002",
            "负责人": "李工", "生效版本": "v1",
            "备注说明": "演示场景项目（濒危）",
        })
        upsert("heritage_item", "登记编号", "HERI-DEMO-003", {
            "项目名称": "剪纸", "所属类别": "传统美术", "申报地区": "河北省",
            "保护单位": "蔚县剪纸保护单位", "登记编号": "HERI-DEMO-003",
            "负责人": "王工", "生效版本": "v1",
            "备注说明": "演示场景项目",
        })
        upsert("endangerment", "登记编号", "ENDA-DEMO-001", {
            "评估项目": "皮影戏", "濒危等级": "严重濒危", "评估依据": "熟练艺人不足10人",
            "评估日期": "2025-11-20", "登记编号": "ENDA-DEMO-001",
            "负责人": "评估专家组", "生效版本": "v1",
            "备注说明": "经费建议倍率5.0x，建议金额500000元",
        })
        upsert("endangerment", "登记编号", "ENDA-DEMO-002", {
            "评估项目": "苏绣", "濒危等级": "濒危", "评估依据": "年轻传承人稀缺",
            "评估日期": "2025-11-21", "登记编号": "ENDA-DEMO-002",
            "负责人": "评估专家组", "生效版本": "v1",
            "备注说明": "经费建议倍率3.0x，建议金额300000元",
        })
        for code, project, amount, purpose, date in [
            ("FUND-2026-001", "皮影戏", 500000, "皮影戏传承人抢救性记录、剧目复排与演出扶持",
             "2026-01-15"),
            ("FUND-2026-002", "苏绣", 300000, "苏绣传习所年度运转、学徒补贴与材料采购",
             "2026-02-10"),
            ("FUND-2026-003", "剪纸", 100000, "濒危剪纸纹样抢救采集与建档",
             "2026-03-05"),
        ]:
            upsert("funding", "登记编号", code, {
                "拨款项目": project, "拨付金额": amount, "用途说明": purpose,
                "拨付日期": date, "登记编号": code, "负责人": "财务核拨岗",
                "生效版本": "v1",
                "备注说明": f"与经费占用凭单 {('ZYPD-2026-001' if code.endswith('001') else 'ZYPD-2026-002' if code.endswith('002') else 'ZYPD-2026-003')} 按拨付编号关联",
            })
        upsert("annual_report", "登记编号", "ANNU-2026-DEMO", {
            "报告年度": "2026", "完成事项": "完成皮影戏、苏绣、剪纸三项保护经费核拨与占用登记；"
                                         "年度资金页已按拨付编号关联经费占用凭单",
            "资金使用": "2026年度保护额度预算100万元；已拨与有效占用合计90万元，剩余10万元；"
                       "CX-2026-0001（FUND-2026-003 剪纸10万元）冲销正在登记，"
                       "退款8万元去向：退回2026年度保护额度财政专户，差额2万元待追回",
            "下年计划": "按保护年度独立编列额度，强化凭单占用与冲销释放闭环",
            "登记编号": "ANNU-2026-DEMO", "负责人": "年度报告编制组", "生效版本": "草稿",
            "备注说明": "演示场景年报（资金页对接 /api/fund-control/annual-fund-page/2026）",
        })

    def reset_demo_scenario(self) -> dict[str, Any]:
        """清空经费管控表并重建演示场景（供演示/测试重置）。"""
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(f"DELETE FROM {PAYMENT_TABLE}")
                conn.execute(f"DELETE FROM {REVERSAL_TABLE}")
                conn.execute(f"DELETE FROM {VOUCHER_TABLE}")
                conn.execute(f"DELETE FROM {YEAR_QUOTA_TABLE}")
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
        return self.seed_demo_scenario()


# 进程级单例
fund_control = FundControlService()

# ---- 模块级便捷函数（便于测试/外部直接导入） ----

def set_year_budget(year: Any, budget: Any, remark: str = "") -> dict[str, Any]:
    return fund_control.set_year_budget(year, budget, remark)


def quota_snapshot(year: Any) -> dict[str, Any]:
    return fund_control.quota_snapshot(year)


def create_voucher(**kwargs: Any) -> dict[str, Any]:
    return fund_control.create_voucher(**kwargs)


def confirm_reversal(reversal_id: Any) -> dict[str, Any]:
    return fund_control.confirm_reversal(reversal_id)


def annual_fund_page(year: Any) -> dict[str, Any]:
    return fund_control.annual_fund_page(year)
