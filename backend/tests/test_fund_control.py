"""经费年度额度 + 经费占用凭单 + 冲销闭环的规则测试。

覆盖需求叙述中的全部关键约束：
- 年度额度独立生效，已拨 + 有效占用待付 <= 年度预算，不得跨年借支；
- 核拨同时核对项目/用途/年度剩余额度；同一年度最后 10 万两笔争用只成一笔；
- 只有确认的真实冲销才释放归属年度原金额，重复确认幂等；
- 部分拨付可凭同一凭单续做，中断笔次可查明未成功，占用不被重复承诺；
- 办结后年度资金页按拨付编号关联凭单；列支只认确已拨付，冲销单列差额与退款去向；
- 统一资源接口 /api/fund_voucher、/api/fund_reversal 与专用接口行为一致。
"""
from __future__ import annotations

import threading

import pytest


@pytest.fixture
def client(reset_store):
    from app.main import app
    from fastapi.testclient import TestClient

    return TestClient(app)


@pytest.fixture
def engine():
    from app.fund_control import fund_control

    return fund_control


def _make_year(engine, year="2026", budget=1_000_000):
    return engine.set_year_budget(year, budget)


def _claim(engine, year, amount, project="争用项目", alloc=None):
    return engine.create_voucher(
        project=project,
        purpose="核拨用途核对",
        year=year,
        amount=amount,
        allocation_no=alloc,
    )


# ---------------------------------------------------------------------------
# 1. 年度额度独立与累积上限
# ---------------------------------------------------------------------------

def test_quota_caps_disbursed_plus_occupied_and_blocks_cross_year(engine):
    _make_year(engine, "2026", 100_000)
    _make_year(engine, "2027", 500_000)

    # 2026 年一笔 10 万占满
    r = _claim(engine, "2026", 100_000, project="甲保护项目", alloc="ALL-2026-1")
    assert r["voucher"]["status"] == "有效待付"
    q26 = engine.quota_snapshot("2026")
    assert q26["budget"] == 100_000
    assert q26["quota_used"] == 100_000
    assert q26["remaining"] == 0

    # 2026 再拨 1 元都被拦，即使 2027 有 50 万结余
    with pytest.raises(Exception) as ei:
        _claim(engine, "2026", 1, project="乙保护项目", alloc="ALL-2026-2")
    assert ei.value.code == "quota_exceeded"
    assert "不能借用其他年度余额" in str(ei.value)

    # 2027 用自己的额度不受影响
    r27 = _claim(engine, "2027", 500_000, project="丙保护项目", alloc="ALL-2027-1")
    assert r27["voucher"]["year"] == "2027"
    assert engine.quota_snapshot("2027")["remaining"] == 0
    assert engine.quota_snapshot("2026")["remaining"] == 0


def test_missing_project_or_purpose_rejected(engine):
    _make_year(engine)
    with pytest.raises(Exception) as ei:
        engine.create_voucher(project="  ", purpose="用途", year="2026", amount=100)
    assert ei.value.code == "missing_project"
    with pytest.raises(Exception) as ei:
        engine.create_voucher(project="项目", purpose="", year="2026", amount=100)
    assert ei.value.code == "missing_purpose"
    with pytest.raises(Exception) as ei:
        engine.create_voucher(project="项目", purpose="用途", year="2026", amount=0)
    assert ei.value.code == "invalid_amount"
    # 未登记年度额度时给出明确错误
    with pytest.raises(Exception) as ei:
        engine.create_voucher(project="项目", purpose="用途", year="2099", amount=100)
    assert ei.value.code == "quota_not_registered"


def test_same_allocation_no_cannot_occupy_twice(engine):
    _make_year(engine, budget=1_000_000)
    _claim(engine, "2026", 100_000, alloc="FUND-DUP-1")
    with pytest.raises(Exception) as ei:
        _claim(engine, "2026", 100_000, alloc="FUND-DUP-1")
    assert ei.value.code == "allocation_already_occupied"


# ---------------------------------------------------------------------------
# 2. 并发争用最后 10 万：两笔同时请求只成一笔
# ---------------------------------------------------------------------------

def test_concurrent_contention_for_last_100k(engine):
    # 预置 90 万已用（一笔已办结 50 万 + 一笔有效待付 40 万），剩余恰好 10 万
    engine.set_year_budget("2026", 1_000_000)
    done = engine.create_voucher(
        project="已办结项目A", purpose="已拨", year="2026", amount=500_000,
        allocation_no="FUND-SEED-A")
    engine.confirm_payment(done["voucher"]["id"], 500_000)
    engine.create_voucher(
        project="待付项目B", purpose="占用", year="2026", amount=400_000,
        allocation_no="FUND-SEED-B")
    assert engine.quota_snapshot("2026")["remaining"] == 100_000

    outcomes: list[tuple[str, str]] = []
    barrier = threading.Barrier(2)

    def contend(name: str, alloc: str):
        barrier.wait()
        try:
            r = engine.create_voucher(
                project=f"争用项目{name}", purpose="同时争用最后10万",
                year="2026", amount=100_000, allocation_no=alloc)
            outcomes.append((name, "ok"))
            assert r["quota"]["remaining"] == 0
        except Exception as exc:  # noqa: BLE001
            outcomes.append((name, exc.code))

    t1 = threading.Thread(target=contend, args=("甲", "FUND-CONTEND-A"))
    t2 = threading.Thread(target=contend, args=("乙", "FUND-CONTEND-B"))
    t1.start()
    t2.start()
    t1.join(timeout=30)
    t2.join(timeout=30)

    codes = sorted(code for _, code in outcomes)
    assert codes == ["ok", "quota_exceeded"], outcomes
    q = engine.quota_snapshot("2026")
    assert q["quota_used"] == 1_000_000
    assert q["remaining"] == 0
    # 成功的那笔处于有效待付，另一笔根本没有凭单
    assert len(engine.list_vouchers(year="2026", status="有效待付")) == 2
    # 预置 A（办结）、B（待付）+ 争用成功的 1 笔 = 3 张凭单；落败笔不产生凭单
    assert len(engine.list_vouchers(year="2026")) == 3


# ---------------------------------------------------------------------------
# 3. 冲销：登记不释放，确认才释放，重复确认幂等
# ---------------------------------------------------------------------------

def test_reversal_release_and_idempotent_confirm(engine):
    _make_year(engine, "2026", 500_000)
    v = _claim(engine, "2026", 200_000, project="待冲销项目", alloc="FUND-REV-1")
    vid = v["voucher"]["id"]

    # 登记冲销（年度报告正在登记）——额度不释放
    reg = engine.register_reversal(
        voucher_id=vid, refund_amount=200_000,
        refund_destination="退回2026年度保护额度财政专户",
        reason="项目终止")
    rid = reg["reversal"]["id"]
    assert reg["reversal"]["status"] == "待确认"
    q = engine.quota_snapshot("2026")
    assert q["quota_used"] == 200_000 and q["remaining"] == 300_000

    # 同一凭单不能重复登记待确认冲销
    with pytest.raises(Exception) as ei:
        engine.register_reversal(voucher_id=vid)
    assert ei.value.code == "pending_reversal_exists"

    # 第一次确认：真实冲销，释放原金额
    c1 = engine.confirm_reversal(rid)
    assert c1["released"] is True
    assert c1["already_confirmed"] is False
    assert c1["reversal"]["status"] == "已确认"
    assert c1["reversal"]["released_amount"] == 200_000
    assert c1["voucher"]["status"] == "已冲销"
    q = engine.quota_snapshot("2026")
    assert q["quota_used"] == 0
    assert q["remaining"] == 500_000
    assert q["released"] == 200_000

    # 重复确认同一冲销：不再释放
    c2 = engine.confirm_reversal(rid)
    assert c2["already_confirmed"] is True
    assert c2["released"] is False
    q2 = engine.quota_snapshot("2026")
    assert q2["remaining"] == 500_000
    assert q2["released"] == 200_000

    # 释放后的额度可被新拨付使用
    new = _claim(engine, "2026", 500_000, project="新项目", alloc="FUND-AFTER-REV")
    assert new["voucher"]["id"] != vid


def test_rejected_reversal_does_not_release(engine):
    _make_year(engine, "2026", 300_000)
    v = _claim(engine, "2026", 100_000, alloc="FUND-REJ-1")
    reg = engine.register_reversal(voucher_id=v["voucher"]["id"], reason="误登记")
    engine.reject_reversal(reg["reversal"]["id"], "材料不足")
    q = engine.quota_snapshot("2026")
    assert q["quota_used"] == 100_000 and q["remaining"] == 200_000
    assert engine.get_voucher(v["voucher"]["id"])["status"] == "有效待付"


# ---------------------------------------------------------------------------
# 4. 部分拨付、中断续做、查明未成功
# ---------------------------------------------------------------------------

def test_partial_payment_resume_with_same_voucher(engine):
    _make_year(engine, "2026", 1_000_000)
    v = _claim(engine, "2026", 100_000, alloc="FUND-PART-1")
    vid = v["voucher"]["id"]

    p1 = engine.confirm_payment(vid, 40_000, note="首期部分拨付")
    assert p1["voucher"]["status"] == "部分拨付"
    assert p1["voucher"]["paid_amount"] == 40_000
    assert p1["voucher"]["remaining_amount"] == 60_000

    # 超额确认被拦
    with pytest.raises(Exception) as ei:
        engine.confirm_payment(vid, 70_000)
    assert ei.value.code == "payment_exceeds_remaining"

    # 凭同一凭单续做补齐 6 万 -> 办结
    p2 = engine.resume_voucher(vid)
    assert p2["voucher"]["status"] == "已办结"
    assert p2["voucher"]["paid_amount"] == 100_000
    assert len(p2["voucher"]["payments"]) == 2

    # 办结后不能再拨付
    with pytest.raises(Exception) as ei:
        engine.confirm_payment(vid, 1)
    assert ei.value.code == "voucher_not_active"

    # 相同 payment_no 重复提交幂等
    v2 = _claim(engine, "2026", 50_000, alloc="FUND-PART-2")
    r1 = engine.confirm_payment(v2["voucher"]["id"], 10_000, payment_no="BF-IDEM-1")
    r2 = engine.confirm_payment(v2["voucher"]["id"], 10_000, payment_no="BF-IDEM-1")
    assert r2["idempotent"] is True
    assert engine.get_voucher(v2["voucher"]["id"])["paid_amount"] == 10_000


def test_interrupted_attempt_can_resume_or_be_found_failed(engine):
    _make_year(engine, "2026", 200_000)

    # 情形一：中断笔次查明未成功 -> 不计已拨，凭单仍有效占用，可再次续做
    v = _claim(engine, "2026", 50_000, alloc="FUND-INT-FAIL")
    vid = v["voucher"]["id"]
    att = engine.begin_payment(vid, 50_000)
    assert att["payment"]["status"] == "确认中"
    q_before = engine.quota_snapshot("2026")
    assert q_before["occupied_pending"] == 50_000

    query = engine.query_payment_status(vid)
    assert len(query["confirming_payments"]) == 1

    resolved = engine.resolve_payment(att["payment"]["id"], "failed")
    assert resolved["payment"]["status"] == "未成功"
    assert resolved["voucher"]["status"] == "有效待付"
    assert resolved["voucher"]["paid_amount"] == 0
    q = engine.quota_snapshot("2026")
    assert q["quota_used"] == 50_000  # 占用仍独占，未被释放给别人
    assert q["occupied_pending"] == 50_000

    # 同一凭单续做成功
    done = engine.resume_voucher(vid, 50_000)
    assert done["voucher"]["status"] == "已办结"
    assert done["voucher"]["paid_amount"] == 50_000

    # 情形二：中断笔次查明成功 -> 按该笔金额入账并办结
    v2 = _claim(engine, "2026", 30_000, alloc="FUND-INT-OK")
    att2 = engine.begin_payment(v2["voucher"]["id"], 30_000)
    ok = engine.resolve_payment(att2["payment"]["id"], "已拨付")
    assert ok["payment"]["status"] == "已拨付"
    assert ok["voucher"]["status"] == "已办结"
    assert ok["voucher"]["paid_amount"] == 30_000

    # 重复查明幂等
    again = engine.resolve_payment(att2["payment"]["id"], "success")
    assert again["idempotent"] is True


def test_voucher_level_unsuccessful_releases_occupation(engine):
    _make_year(engine, "2026", 100_000)
    v = _claim(engine, "2026", 60_000, alloc="FUND-VFAIL")
    r = engine.declare_voucher_unsuccessful(v["voucher"]["id"], "银行退回")
    assert r["voucher"]["status"] == "查明未成功"
    q = engine.quota_snapshot("2026")
    assert q["quota_used"] == 0 and q["remaining"] == 100_000
    # 释放后别的拨付可以使用
    again = _claim(engine, "2026", 100_000, project="接替项目", alloc="FUND-VFAIL-2")
    assert again["quota"]["remaining"] == 0


def test_cancel_requires_no_payment(engine):
    _make_year(engine, "2026", 100_000)
    v = _claim(engine, "2026", 80_000, alloc="FUND-CANCEL")
    engine.confirm_payment(v["voucher"]["id"], 30_000)
    with pytest.raises(Exception) as ei:
        engine.cancel_voucher(v["voucher"]["id"])
    assert ei.value.code == "has_payments_use_reversal"
    # 未拨款的凭单可取消并释放
    v2 = _claim(engine, "2026", 20_000, alloc="FUND-CANCEL-2")
    engine.cancel_voucher(v2["voucher"]["id"], "项目撤销")
    q = engine.quota_snapshot("2026")
    # 8 万凭单口径为 已拨3万 + 占用待付5万 = 8万；已取消的 2 万不再占用
    assert q["quota_used"] == 80_000
    assert q["disbursed"] == 30_000
    assert q["occupied_pending"] == 50_000


# ---------------------------------------------------------------------------
# 5. 年度报告资金页：按拨付编号关联 + 列支 + 冲销差额/退款去向
# ---------------------------------------------------------------------------

def test_annual_fund_page_linking_and_expenditure(engine):
    _make_year(engine, "2026", 1_000_000)
    # A：30 万全额拨付后冲销，退款 25 万，差额 5 万，有明确退款去向
    a = _claim(engine, "2026", 300_000, project="项目A", alloc="FUND-PAGE-A")
    engine.confirm_payment(a["voucher"]["id"], 300_000)
    reg = engine.register_reversal(
        voucher_id=a["voucher"]["id"], refund_amount=250_000,
        refund_destination="退回2026年度保护额度财政专户", reason="验收调整")
    engine.confirm_reversal(reg["reversal"]["id"])
    # B：10 万正常办结
    b = _claim(engine, "2026", 100_000, project="项目B", alloc="FUND-PAGE-B")
    engine.confirm_payment(b["voucher"]["id"], 100_000)

    page = engine.annual_fund_page("2026")
    assert page["year"] == "2026"
    alloc_nos = {x["allocation_no"] for x in page["allocations"]}
    assert {"FUND-PAGE-A", "FUND-PAGE-B"} <= alloc_nos

    # 经费接口按拨付编号关联凭单
    linked = engine.vouchers_for_allocation("FUND-PAGE-A")
    assert len(linked) == 1
    assert linked[0]["voucher_no"] == a["voucher"]["voucher_no"]
    assert linked[0]["status"] == "已冲销"
    assert linked[0]["reversal"]["refund_destination"] == "退回2026年度保护额度财政专户"

    ledger = page["expenditure"]
    # 确已拨付合计 = A 30万 + B 10万（按笔确认口径）
    assert ledger["confirmed_disbursed"] == 400_000
    assert ledger["refunded"] == 250_000
    # 净列支 = A 差额 5万 + B 10万 = 15万；冲销凭单原占用 30 万未被当作本年实支
    assert ledger["net_expenditure"] == 150_000
    assert ledger["difference_total"] == 50_000
    rev_items = ledger["reversed_vouchers"]
    assert len(rev_items) == 1
    item = rev_items[0]
    assert item["original_amount"] == 300_000
    assert item["difference"] == 50_000
    assert "财政专户" in item["refund_destination"]
    assert item["原金额不得再计本年实支"] is True

    # 额度口径：A 冲销释放后只剩 B 的 10 万
    assert page["quota"]["quota_used"] == 100_000
    assert page["quota"]["remaining"] == 900_000


def test_demo_scenario_matches_narrative(engine):
    summary = engine.seed_demo_scenario()
    assert summary["seeded"] is True
    q = engine.quota_snapshot("2026")
    # 预算 100 万：V1 已办结 50 万 + V2 有效待付 30 万 + V3 已办结 10 万（冲销待确认）
    assert q["budget"] == 1_000_000
    assert q["quota_used"] == 900_000
    assert q["remaining"] == 100_000
    assert q["pending_reversal_count"] == 1

    pending = engine.list_reversals(year="2026", status="待确认")
    assert len(pending) == 1
    assert pending[0]["reversal_no"] == "CX-2026-0001"
    assert pending[0]["difference"] == 20_000
    assert pending[0]["refund_destination"]

    # 幂等：再次播种不重复
    again = engine.seed_demo_scenario()
    assert again["seeded"] is False
    assert len(engine.list_vouchers(year="2026")) == 3
    assert len(engine.list_reversals(year="2026")) == 1

    # 叙述中的两笔 10 万争用：第一笔成功，第二笔被拦
    first = engine.create_voucher(
        project="争用一", purpose="争用最后10万", year="2026",
        amount=100_000, allocation_no="FUND-DEMO-C1")
    assert first["quota"]["remaining"] == 0
    with pytest.raises(Exception) as ei:
        engine.create_voucher(
            project="争用二", purpose="争用最后10万", year="2026",
            amount=100_000, allocation_no="FUND-DEMO-C2")
    assert ei.value.code == "quota_exceeded"

    # 年度报告确认另一笔冲销后，10 万原金额释放（且只释放一次）
    c1 = engine.confirm_reversal("CX-2026-0001")
    assert c1["released"] is True
    assert engine.quota_snapshot("2026")["remaining"] == 100_000
    c2 = engine.confirm_reversal("CX-2026-0001")
    assert c2["already_confirmed"] is True


# ---------------------------------------------------------------------------
# 6. HTTP 接口契约
# ---------------------------------------------------------------------------

def test_http_quota_voucher_reversal_flow(client):
    r = client.put("/api/fund-control/quota", json={"year": "2026", "budget": 100_000})
    assert r.status_code == 200 and r.json()["ok"] is True

    r = client.post("/api/fund-control/vouchers", json={
        "project": "HTTP项目", "purpose": "HTTP用途", "year": "2026",
        "amount": 100_000, "allocation_no": "HTTP-FUND-1"})
    data = r.json()
    assert data["ok"] is True, data
    vid = data["voucher"]["id"]

    # 第二笔争用同一剩余 0 额度 -> 业务拒绝（HTTP 200 + ok=false）
    r = client.post("/api/fund-control/vouchers", json={
        "project": "HTTP项目二", "purpose": "HTTP用途", "year": "2026",
        "amount": 1, "allocation_no": "HTTP-FUND-2"})
    body = r.json()
    assert body["ok"] is False and body["code"] == "quota_exceeded"
    assert "额度不足" in body["message"]

    r = client.get("/api/fund-control/quota?year=2026")
    assert r.json()["remaining"] == 0

    # 部分拨付 + 续做
    r = client.post(f"/api/fund-control/vouchers/{vid}/payments", json={"amount": 40_000})
    assert r.json()["ok"] and r.json()["voucher"]["status"] == "部分拨付"
    r = client.post(f"/api/fund-control/vouchers/{vid}/resume", json={})
    assert r.json()["voucher"]["status"] == "已办结"

    # 冲销登记 + 两次确认
    r = client.post("/api/fund-control/reversals", json={
        "allocation_no": "HTTP-FUND-1", "refund_amount": 100_000,
        "refund_destination": "退回财政专户", "reason": "HTTP冲销"})
    assert r.json()["ok"]
    rid = r.json()["reversal"]["id"]
    r1 = client.post(f"/api/fund-control/reversals/{rid}/confirm")
    assert r1.json()["released"] is True
    r2 = client.post(f"/api/fund-control/reversals/{rid}/confirm")
    assert r2.json()["already_confirmed"] is True
    assert client.get("/api/fund-control/quota?year=2026").json()["remaining"] == 100_000


def test_http_annual_page_and_funding_link(client):
    client.post("/api/fund-control/seed-demo")
    r = client.get("/api/fund-control/annual-fund-page/2026")
    page = r.json()
    assert page["ok"] is True
    assert page["quota"]["remaining"] == 100_000
    assert len(page["allocations"]) == 3

    r = client.get("/api/funding/allocations/FUND-2026-003/vouchers")
    data = r.json()
    assert data["ok"] and data["total"] == 1
    assert data["items"][0]["voucher_no"] == "ZYPD-2026-0003"

    r = client.get("/api/business/fund-quota/2026")
    assert r.json()["remaining"] == 100_000
    r = client.get("/api/business/annual-fund-page/2026")
    assert r.json()["ok"] is True and "expenditure" in r.json()


def test_http_generic_resource_fund_voucher_and_reversal(client):
    # 统一资源接口登记凭单（中文字段）
    client.put("/api/fund-control/quota", json={"year": "2026", "budget": 1_000_000})
    r = client.post("/api/fund_voucher", json={"values": {
        "拨付项目": "通用接口项目", "用途说明": "统一资源路由",
        "保护年度": "2026", "占用金额": 80_000, "拨付编号": "GEN-FV-1"}})
    data = r.json()
    assert data["ok"] is True, data
    vid = data["entry"]["id"]

    r = client.get("/api/fund_voucher")
    assert r.json()["total"] >= 1

    # 无金额的行内「确认拨付」按剩余待付足额确认 -> 办结
    r = client.post(f"/api/fund_voucher/{vid}/actions", json={"action": "确认拨付"})
    assert r.json()["ok"] is True, r.json()
    assert r.json()["entry"]["status"] == "已办结"

    # 通过通用冲销模块登记并确认
    r = client.post("/api/fund_reversal", json={"values": {
        "拨付编号": "GEN-FV-1", "归属年度": "2026",
        "退款金额": "80000", "退款去向": "通用接口退款专户", "冲销原因": "测试"}})
    assert r.json()["ok"] is True, r.json()
    rid = r.json()["entry"]["id"]
    r = client.post(f"/api/fund_reversal/{rid}/actions", json={"action": "确认冲销"})
    assert r.json()["ok"] is True
    r = client.post(f"/api/fund_reversal/{rid}/actions", json={"action": "确认冲销"})
    # 重复确认幂等：仍返回 ok，消息说明不再释放
    assert r.json()["ok"] is True
    assert "重复确认" in r.json()["message"]

    # 别名模块键也可分派（下划线/连字符）
    assert client.get("/api/funding_voucher").status_code == 200
    assert client.get("/api/fund-voucher").status_code == 200
    assert client.get("/api/fund-reversal").status_code == 200
    # 未知模块仍是 404
    assert client.get("/api/nonexistent-module").status_code == 404


def test_funding_namespace_aliases_and_quota_service(client):
    """经费命名空间别名与 fund_quota 通用服务同样可用。"""
    r = client.put("/api/funding/quota", json={"year": "2030", "budget": 123_456})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert r.json()["remaining"] == 123_456

    r = client.get("/api/funding/quota/2030")
    assert r.json()["budget"] == 123_456

    r = client.post("/api/funding/vouchers", json={
        "project": "别名项目", "purpose": "经费接口别名", "year": "2030",
        "amount": 50_000, "allocation_no": "ALIAS-F-1"})
    assert r.json()["ok"] is True, r.json()
    vid = r.json()["voucher"]["id"]

    r = client.get("/api/funding/vouchers?year=2030")
    assert r.json()["total"] == 1
    r = client.get(f"/api/funding/vouchers/{vid}")
    assert r.json()["voucher"]["allocation_no"] == "ALIAS-F-1"

    r = client.post(f"/api/funding/vouchers/{vid}/actions", json={"action": "续做拨付"})
    assert r.json()["ok"] is True, r.json()
    assert r.json()["entry"]["status"] == "已办结"

    # 通用 fund_quota 资源
    r = client.get("/api/fund_quota")
    assert r.status_code == 200
    years = {item["保护年度"] for item in r.json()["items"]}
    assert "2030" in years
    r = client.post("/api/fund_quota", json={"values": {
        "保护年度": "2031", "年度预算": 1000, "备注说明": "通用额度登记"}})
    assert r.json()["ok"] is True

    # 服务模块再导出指向同一引擎单例
    from app.fund_control import fund_control as engine_singleton
    from app.services.fund_quota import fund_control as quota_engine
    from app.services import service_for
    assert quota_engine is engine_singleton
    assert service_for("fund_quota") is not None


def test_http_concurrent_claims_via_threads(client):
    """通过 TestClient 并发发起两笔 10 万争用（服务层串行事务保证只成一笔）。"""
    client.put("/api/fund-control/quota", json={"year": "2028", "budget": 100_000})
    results: list[bool] = []
    lock = threading.Lock()

    def post(alloc: str):
        r = client.post("/api/fund-control/vouchers", json={
            "project": "并发项目", "purpose": "并发用途", "year": "2028",
            "amount": 100_000, "allocation_no": alloc})
        with lock:
            results.append(r.json()["ok"])

    threads = [threading.Thread(target=post, args=(f"CONC-HTTP-{i}",)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert sorted(results) == [False, True]
    q = client.get("/api/fund-control/quota?year=2028").json()
    assert q["remaining"] == 0
