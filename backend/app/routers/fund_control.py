"""经费管控接口：年度额度、经费占用凭单、部分拨付、冲销与年度资金页。

统一遵循平台契约：业务规则拒绝返回 HTTP 200 + ``{"ok": false, "message": ...}``，
成功返回 ``{"ok": true, "message": ...}`` 并附带实体与额度快照。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query

from app.fund_control import FundControlError, fund_control

router = APIRouter(prefix="/api/fund-control", tags=["经费占用凭单与年度额度"])
# 经费接口侧的按拨付编号关联路由（路径与通用资源路由不同深度，不会冲突）
funding_link_router = APIRouter(tags=["经费接口-凭单关联"])
# 专项经费命名空间下的额度/凭单别名接口（与既有 /api/funding 通用模块路由按段数区分）
funding_api_router = APIRouter(tags=["专项经费接口-额度与凭单"])


def _fail(exc: FundControlError) -> dict[str, Any]:
    return {"ok": False, "message": str(exc), "code": exc.code, **(exc.details or {})}


def _voucher_payload(body: dict[str, Any]) -> dict[str, Any]:
    keys = {
        "project", "purpose", "year", "amount", "allocation_no", "voucher_no",
        "funding_id", "remark", "sync_funding", "client_token",
    }
    return {k: body[k] for k in keys if k in body}


# ------------------------------------------------------------------
# 年度额度
# ------------------------------------------------------------------

@router.get("/years")
def list_years() -> dict[str, Any]:
    items = fund_control.list_year_quotas()
    return {"ok": True, "items": items, "total": len(items)}


@router.get("/quota")
def get_quota(year: str = Query(..., description="保护年度，如 2026")) -> dict[str, Any]:
    try:
        snapshot = fund_control.quota_snapshot(year)
    except FundControlError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "message": f"{snapshot['year']}年度额度快照", **snapshot}


def _set_quota(body: dict[str, Any]) -> dict[str, Any]:
    try:
        snapshot = fund_control.set_year_budget(
            body.get("year"), body.get("budget"), body.get("remark", "") or ""
        )
    except FundControlError as exc:
        return _fail(exc)
    return {"ok": True, "message": f"{snapshot['year']}年度保护额度已登记为 "
                                   f"{snapshot['budget']:.2f} 元", **snapshot}


@router.put("/quota")
def put_quota(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return _set_quota(body)


@router.post("/quota")
def post_quota(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return _set_quota(body)


# ------------------------------------------------------------------
# 经费占用凭单
# ------------------------------------------------------------------

@router.get("/vouchers")
def list_vouchers(
    year: str | None = Query(default=None),
    status: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
) -> dict[str, Any]:
    items = fund_control.list_vouchers(year=year, status=status, keyword=keyword)
    return {"ok": True, "items": items, "total": len(items)}


@router.post("/vouchers")
def create_voucher(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """核拨并新增经费占用凭单：同时核对拨付项目、用途与年度剩余额度。"""
    try:
        result = fund_control.create_voucher(**_voucher_payload(body))
    except FundControlError as exc:
        return _fail(exc)
    return {"ok": True, **result}


@router.get("/vouchers/{voucher_key}")
def get_voucher(voucher_key: str) -> dict[str, Any]:
    try:
        voucher = fund_control.get_voucher(voucher_key)
    except FundControlError as exc:
        if exc.code == "voucher_not_found":
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "entry": voucher, "voucher": voucher,
            "message": f"凭单 {voucher['voucher_no']}"}


@router.post("/vouchers/{voucher_key}/payments")
def confirm_payment(voucher_key: str, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """确认一笔部分拨付（同一凭单可多次调用续做）。"""
    try:
        result = fund_control.confirm_payment(
            voucher_key, body.get("amount"),
            payment_no=body.get("payment_no"), note=body.get("note", "") or "",
        )
    except FundControlError as exc:
        return _fail(exc)
    return {"ok": True, **result}


@router.post("/vouchers/{voucher_key}/attempts")
def begin_payment(voucher_key: str, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """登记一笔确认中的拨付尝试（模拟确认中断，等待查明）。"""
    try:
        result = fund_control.begin_payment(
            voucher_key, body.get("amount"),
            payment_no=body.get("payment_no"), note=body.get("note", "") or "",
        )
    except FundControlError as exc:
        return _fail(exc)
    return {"ok": True, **result}


@router.post("/vouchers/{voucher_key}/resume")
def resume_voucher(voucher_key: str, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """凭同一凭单续做拨付；不传金额时补齐剩余待付。"""
    try:
        result = fund_control.resume_voucher(
            voucher_key, body.get("amount"), note=body.get("note", "中断后续做") or "中断后续做")
    except FundControlError as exc:
        return _fail(exc)
    return {"ok": True, **result}


@router.get("/vouchers/{voucher_key}/query")
def query_voucher(voucher_key: str) -> dict[str, Any]:
    """查明凭单下中断/失败拨付笔次的状态。"""
    try:
        result = fund_control.query_payment_status(voucher_key)
    except FundControlError as exc:
        raise HTTPException(status_code=404 if exc.code == "voucher_not_found" else 400,
                            detail=str(exc)) from exc
    return {"ok": True, **result}


@router.post("/vouchers/{voucher_key}/complete")
def complete_voucher(voucher_key: str) -> dict[str, Any]:
    try:
        result = fund_control.complete_voucher(voucher_key)
    except FundControlError as exc:
        return _fail(exc)
    return {"ok": True, **result}


@router.post("/vouchers/{voucher_key}/cancel")
def cancel_voucher(voucher_key: str, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        result = fund_control.cancel_voucher(voucher_key, body.get("reason", "") or "")
    except FundControlError as exc:
        return _fail(exc)
    return {"ok": True, **result}


@router.post("/vouchers/{voucher_key}/unsuccessful")
def voucher_unsuccessful(voucher_key: str, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """整笔拨付查明未成功：关闭凭单并释放年度占用。"""
    try:
        result = fund_control.declare_voucher_unsuccessful(
            voucher_key, body.get("reason", "") or "")
    except FundControlError as exc:
        return _fail(exc)
    return {"ok": True, **result}


@router.post("/payments/{payment_id}/resolve")
def resolve_payment(payment_id: str, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """查明中断笔次：outcome=success/已拨付 入账续做；failed/未成功 不计已拨。"""
    try:
        result = fund_control.resolve_payment(
            payment_id, body.get("outcome", ""), note=body.get("note", "") or "")
    except FundControlError as exc:
        return _fail(exc)
    return {"ok": True, **result}


# ------------------------------------------------------------------
# 冲销
# ------------------------------------------------------------------

@router.get("/reversals")
def list_reversals(
    year: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> dict[str, Any]:
    items = fund_control.list_reversals(year=year, status=status)
    return {"ok": True, "items": items, "total": len(items)}


@router.post("/reversals")
def register_reversal(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """登记一笔拨付冲销（年度报告资金页发起）；登记不释放额度。"""
    try:
        result = fund_control.register_reversal(
            voucher_id=body.get("voucher_id"),
            allocation_no=body.get("allocation_no"),
            voucher_no=body.get("voucher_no"),
            amount=body.get("amount"),
            refund_amount=body.get("refund_amount", 0),
            refund_destination=body.get("refund_destination", "") or "",
            reason=body.get("reason", "") or "",
            reversal_no=body.get("reversal_no"),
        )
    except FundControlError as exc:
        return _fail(exc)
    return {"ok": True, **result}


@router.post("/reversals/{reversal_id}/confirm")
def confirm_reversal(reversal_id: str) -> dict[str, Any]:
    """确认真实冲销并释放归属年度原金额；重复确认幂等、不再释放。"""
    try:
        result = fund_control.confirm_reversal(reversal_id)
    except FundControlError as exc:
        return _fail(exc)
    return {"ok": True, **result}


@router.post("/reversals/{reversal_id}/reject")
def reject_reversal(reversal_id: str, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        result = fund_control.reject_reversal(reversal_id, body.get("reason", "") or "")
    except FundControlError as exc:
        return _fail(exc)
    return {"ok": True, **result}


# ------------------------------------------------------------------
# 年度报告资金页 / 列支
# ------------------------------------------------------------------

@router.get("/annual-fund-page/{year}")
def annual_fund_page(year: str) -> dict[str, Any]:
    try:
        page = fund_control.annual_fund_page(year)
    except FundControlError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "message": f"{year}年度报告资金页", **page}


@router.get("/expenditure/{year}")
def expenditure(year: str) -> dict[str, Any]:
    try:
        ledger = fund_control.expenditure_ledger(year)
    except FundControlError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "message": f"{year}年度列支台账", **ledger}


# ------------------------------------------------------------------
# 演示数据
# ------------------------------------------------------------------

@router.post("/seed-demo")
def seed_demo() -> dict[str, Any]:
    return {"ok": True, **fund_control.seed_demo_scenario()}


@router.post("/reset-demo")
def reset_demo() -> dict[str, Any]:
    return {"ok": True, **fund_control.reset_demo_scenario()}


# ------------------------------------------------------------------
# 经费接口：按拨付编号关联经费占用凭单（供年度报告资金页调用）
# ------------------------------------------------------------------

@funding_link_router.get("/api/funding/allocations/{allocation_no}/vouchers")
def funding_allocation_vouchers(allocation_no: str) -> dict[str, Any]:
    items = fund_control.vouchers_for_allocation(allocation_no)
    return {
        "ok": True,
        "allocation_no": allocation_no,
        "拨付编号": allocation_no,
        "items": items,
        "total": len(items),
        "message": f"拨付编号 {allocation_no} 关联 {len(items)} 张经费占用凭单",
    }


# ------------------------------------------------------------------
# 专项经费命名空间别名：/api/funding/quota、/api/funding/vouchers
# ------------------------------------------------------------------

@funding_api_router.get("/api/funding/quota/{year}")
def funding_quota(year: str) -> dict[str, Any]:
    try:
        snapshot = fund_control.quota_snapshot(year)
    except FundControlError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "message": f"{snapshot['year']}年度额度快照", **snapshot}


@funding_api_router.put("/api/funding/quota")
def funding_put_quota(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return _set_quota(body)


@funding_api_router.post("/api/funding/quota")
def funding_post_quota(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return _set_quota(body)


@funding_api_router.get("/api/funding/vouchers")
def funding_list_vouchers(
    year: str | None = Query(default=None),
    status: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
) -> dict[str, Any]:
    items = fund_control.list_vouchers(year=year, status=status, keyword=keyword)
    return {"ok": True, "items": items, "total": len(items)}


@funding_api_router.post("/api/funding/vouchers")
def funding_create_voucher(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        result = fund_control.create_voucher(**_voucher_payload(body))
    except FundControlError as exc:
        return _fail(exc)
    return {"ok": True, **result}


@funding_api_router.get("/api/funding/vouchers/{voucher_key}")
def funding_get_voucher(voucher_key: str) -> dict[str, Any]:
    try:
        voucher = fund_control.get_voucher(voucher_key)
    except FundControlError as exc:
        if exc.code == "voucher_not_found":
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "entry": voucher, "voucher": voucher}


@funding_api_router.post("/api/funding/vouchers/{voucher_key}/actions")
def funding_voucher_action(
    voucher_key: str, body: dict[str, Any] = Body(default_factory=dict)
) -> dict[str, Any]:
    """经费接口风格的凭单动作分派（与 /api/fund_voucher/{id}/actions 同引擎）。"""
    from app.services.fund_voucher import FundVoucherService

    action = str(body.get("action", "")).strip()
    try:
        vid = int(voucher_key)
    except ValueError:
        vid = int(fund_control.get_voucher(voucher_key)["id"])
    entry, message = FundVoucherService().run_action(vid, action)
    return {"ok": entry is not None, "message": message, "entry": entry}
