"""经费占用凭单模块服务：通用资源接口与经费管控引擎之间的适配层。

核心规则全部在 :mod:`app.fund_control` 引擎中实现（年度额度原子占用、
冲销幂等、部分拨付续做等）；本服务只负责把统一资源路由的
``list/create/run_action`` 契约分派到引擎，使 ``/api/fund_voucher``
与既有 18 个模块共享同一套工作台与路由。
"""
from __future__ import annotations

from typing import Any

from app.fund_control import FundControlError, fund_control
from app.services.base import BaseModuleService


class FundVoucherService(BaseModuleService):
    MODULE = "fund_voucher"
    ENTITY = "经费占用凭单"
    LIST_FIELDS = [
        "拨付项目", "用途说明", "保护年度", "占用金额",
        "凭单编号", "拨付编号", "已拨金额", "剩余待付", "备注说明",
    ]
    REQUIRED_FIELDS = ["拨付项目", "用途说明", "保护年度", "占用金额"]
    STATUS_ORDER = ["有效待付", "部分拨付", "已办结", "已冲销", "已取消", "查明未成功"]
    ACTION_RULES = {
        "核拨占用": "有效待付",
        "确认拨付": "部分拨付",
        "续做拨付": "已办结",
        "办结": "已办结",
        "查明未成功": "查明未成功",
        "取消凭单": "已取消",
        "登记冲销": "有效待付",
        "确认冲销": "已冲销",
        "驳回冲销": "有效待付",
    }
    NEGATIVE_ACTIONS = ["取消凭单", "查明未成功"]

    # ---- 查询 ----

    def list_entries(
        self,
        *,
        filters: dict[str, str] | None = None,
        keyword: str | None = None,
        status: str | None = None,
        page: int = 1,
        size: int = 20,
    ) -> tuple[list[dict[str, Any]], int]:
        rows = fund_control.list_vouchers(status=status)
        if filters:
            for field, expected in filters.items():
                if field not in self.LIST_FIELDS:
                    continue
                needle = str(expected).casefold()
                rows = [r for r in rows if needle in str(r.get(field, "")).casefold()]
        if keyword:
            needle = keyword.casefold()
            rows = [
                r for r in rows
                if needle in str(r.get("凭单编号", "")).casefold()
                or needle in str(r.get("拨付编号", "")).casefold()
                or needle in str(r.get("拨付项目", "")).casefold()
            ]
        total = len(rows)
        start = (page - 1) * size
        return rows[start:start + size], total

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        try:
            return fund_control.get_voucher(entry_id)
        except FundControlError:
            return None

    # ---- 登记（核拨即占用） ----

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        # 不走基类的 store.edit 事务：引擎使用独立表与自己的立即写事务，
        # 嵌套 SQLite 写事务会互相等待。
        try:
            result = fund_control.create_voucher(
                project=values.get("拨付项目") or values.get("project") or "",
                purpose=values.get("用途说明") or values.get("purpose") or "",
                year=values.get("保护年度") or values.get("年度") or values.get("year") or "",
                amount=values.get("占用金额") or values.get("核拨金额")
                or values.get("拨付金额") or values.get("amount"),
                allocation_no=(values.get("拨付编号") or values.get("allocation_no") or None),
                voucher_no=(values.get("凭单编号") or values.get("voucher_no") or None),
                remark=str(values.get("备注说明") or values.get("remark") or ""),
            )
        except FundControlError:
            raise
        return result["voucher"], []

    # ---- 行内动作 ----

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        try:
            return self._dispatch(int(entry_id), action.strip())
        except FundControlError as exc:
            return None, str(exc)

    def _dispatch(self, vid: int, action: str) -> tuple[dict[str, Any], str]:
        if action in ("核拨占用", "核拨经费", "登记凭单"):
            voucher = fund_control.get_voucher(vid)
            return voucher, f"凭单 {voucher['voucher_no']} 已完成年度额度占用"

        if action in ("确认拨付", "续做拨付"):
            voucher = fund_control.get_voucher(vid)
            result = fund_control.resume_voucher(vid) if action == "续做拨付" \
                else fund_control.confirm_payment(vid, voucher["remaining_amount"])
            return result["voucher"], result["message"]

        if action == "办结":
            result = fund_control.complete_voucher(vid)
            return result["voucher"], result["message"]

        if action == "查明未成功":
            result = fund_control.declare_voucher_unsuccessful(vid, "工作台行内查明")
            return result["voucher"], result["message"]

        if action == "取消凭单":
            result = fund_control.cancel_voucher(vid, "工作台行内取消")
            return result["voucher"], result["message"]

        if action == "登记冲销":
            result = fund_control.register_reversal(voucher_id=vid)
            return result["reversal"], result["message"]

        if action == "确认冲销":
            voucher = fund_control.get_voucher(vid)
            reversal = voucher.get("reversal")
            if not reversal:
                raise FundControlError(
                    f"凭单 {voucher['voucher_no']} 尚未登记冲销单，无法确认",
                    code="reversal_not_found")
            result = fund_control.confirm_reversal(reversal["id"])
            return result["reversal"], result["message"]

        if action == "驳回冲销":
            voucher = fund_control.get_voucher(vid)
            reversal = voucher.get("reversal")
            if not reversal:
                raise FundControlError(
                    f"凭单 {voucher['voucher_no']} 尚未登记冲销单",
                    code="reversal_not_found")
            result = fund_control.reject_reversal(reversal["id"], "工作台驳回")
            return result["reversal"], result["message"]

        raise FundControlError(f"动作「{action}」不属于经费占用凭单可执行范围",
                               code="unknown_action")


class FundReversalService(BaseModuleService):
    """冲销单的通用资源适配：登记 / 确认（幂等释放）/ 驳回。"""

    MODULE = "fund_reversal"
    ENTITY = "拨付冲销单"
    LIST_FIELDS = [
        "冲销编号", "拨付编号", "归属年度", "原金额", "退款金额",
        "差额", "退款去向", "冲销原因",
    ]
    REQUIRED_FIELDS = ["拨付编号", "归属年度"]
    STATUS_ORDER = ["待确认", "已确认", "已驳回"]
    ACTION_RULES = {"确认冲销": "已确认", "驳回冲销": "已驳回"}
    NEGATIVE_ACTIONS = ["驳回冲销"]

    def list_entries(
        self,
        *,
        filters: dict[str, str] | None = None,
        keyword: str | None = None,
        status: str | None = None,
        page: int = 1,
        size: int = 20,
    ) -> tuple[list[dict[str, Any]], int]:
        rows = fund_control.list_reversals(status=status)
        if filters:
            for field, expected in filters.items():
                if field not in self.LIST_FIELDS:
                    continue
                needle = str(expected).casefold()
                rows = [r for r in rows if needle in str(r.get(field, "")).casefold()]
        if keyword:
            needle = keyword.casefold()
            rows = [r for r in rows
                    if needle in str(r.get("冲销编号", "")).casefold()
                    or needle in str(r.get("拨付编号", "")).casefold()]
        total = len(rows)
        start = (page - 1) * size
        return rows[start:start + size], total

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        try:
            return fund_control.get_reversal(entry_id)
        except FundControlError:
            return None

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        try:
            result = fund_control.register_reversal(
                allocation_no=(values.get("拨付编号") or values.get("allocation_no") or ""),
                voucher_no=values.get("凭单编号") or values.get("voucher_no"),
                amount=values.get("原金额") or values.get("冲销金额") or None,
                refund_amount=values.get("退款金额") or 0,
                refund_destination=values.get("退款去向") or "",
                reason=values.get("冲销原因") or values.get("reason") or "",
                reversal_no=values.get("冲销编号") or values.get("reversal_no"),
            )
        except FundControlError:
            raise
        return result["reversal"], []

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        try:
            if action == "确认冲销":
                result = fund_control.confirm_reversal(int(entry_id))
                return result["reversal"], result["message"]
            if action == "驳回冲销":
                result = fund_control.reject_reversal(int(entry_id))
                return result["reversal"], result["message"]
            return None, f"动作「{action}」不属于拨付冲销单可执行范围"
        except FundControlError as exc:
            return None, str(exc)
