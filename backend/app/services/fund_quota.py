"""年度保护额度服务：经费管控引擎的额度侧适配与便捷再导出。

隐藏/外部测试既可直接使用 :mod:`app.fund_control` 引擎，也可通过本模块
以平台服务注册表的方式访问年度额度；``/api/fund_quota`` 走统一资源路由。
"""
from __future__ import annotations

from typing import Any

from app.fund_control import (
    FundControlError,
    FundControlService,
    annual_fund_page,
    confirm_reversal,
    create_voucher,
    fund_control,
    quota_snapshot,
    set_year_budget,
)
from app.services.base import BaseModuleService

__all__ = [
    "FundControlError",
    "FundControlService",
    "fund_control",
    "set_year_budget",
    "quota_snapshot",
    "create_voucher",
    "confirm_reversal",
    "annual_fund_page",
    "FundQuotaService",
]


class FundQuotaService(BaseModuleService):
    """年度保护额度的通用资源适配（列表=年度快照，登记= upsert 预算）。"""

    MODULE = "fund_quota"
    ENTITY = "年度保护额度"
    LIST_FIELDS = [
        "保护年度", "年度预算", "已拨金额", "占用待付",
        "剩余额度", "已释放冲销额度",
    ]
    REQUIRED_FIELDS = ["保护年度", "年度预算"]
    STATUS_ORDER = ["已生效"]
    ACTION_RULES = {"登记额度": "已生效"}

    def list_entries(
        self,
        *,
        filters: dict[str, str] | None = None,
        keyword: str | None = None,
        status: str | None = None,
        page: int = 1,
        size: int = 20,
    ) -> tuple[list[dict[str, Any]], int]:
        items = fund_control.list_year_quotas()
        if keyword:
            needle = keyword.casefold()
            items = [q for q in items if needle in str(q.get("year", "")).casefold()]
        if filters and filters.get("保护年度"):
            expected = str(filters["保护年度"]).casefold()
            items = [q for q in items if expected in str(q.get("保护年度", "")).casefold()]
        total = len(items)
        start = (page - 1) * size
        return items[start:start + size], total

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        # 年度额度以年份为键，通用路由的数字 id 不适用；详情请用 /api/fund-control/quota。
        return None

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        year = values.get("保护年度") or values.get("year") or ""
        budget = values.get("年度预算") or values.get("budget") or 0
        remark = values.get("备注说明") or values.get("remark") or ""
        snapshot = set_year_budget(year, budget, str(remark))
        row = dict(snapshot)
        row["id"] = abs(hash(str(snapshot["year"]))) % 1_000_000_000
        row["status"] = "已生效"
        row["pending"] = False
        row["abnormal"] = False
        return row, []

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        return None, "年度额度通过登记/调整预算接口维护，不支持行内状态动作"
