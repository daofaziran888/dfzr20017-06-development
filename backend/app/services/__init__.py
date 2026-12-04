"""领域服务注册表：通用资源路由按模块 key 分派到独立业务服务。"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.heritage_item import HeritageItemService
from app.services.inheritor import InheritorService
from app.services.skill_record import SkillRecordService
from app.services.workshop import WorkshopService
from app.services.training import TrainingService
from app.services.exhibition import ExhibitionService
from app.services.survey import SurveyService
from app.services.endangerment import EndangermentService
from app.services.funding import FundingService
from app.services.audit import AuditService
from app.services.documentation import DocumentationService
from app.services.restoration import RestorationService
from app.services.product_dev import ProductDevService
from app.services.festival import FestivalService
from app.services.digital_archive import DigitalArchiveService
from app.services.cooperation import CooperationService
from app.services.rights import RightsService
from app.services.annual_report import AnnualReportService
from app.services.fund_voucher import FundVoucherService, FundReversalService
from app.services.fund_quota import FundQuotaService

SERVICES: dict[str, BaseModuleService] = {
    "heritage_item": HeritageItemService(),
    "inheritor": InheritorService(),
    "skill_record": SkillRecordService(),
    "workshop": WorkshopService(),
    "training": TrainingService(),
    "exhibition": ExhibitionService(),
    "survey": SurveyService(),
    "endangerment": EndangermentService(),
    "funding": FundingService(),
    "audit": AuditService(),
    "documentation": DocumentationService(),
    "restoration": RestorationService(),
    "product_dev": ProductDevService(),
    "festival": FestivalService(),
    "digital_archive": DigitalArchiveService(),
    "cooperation": CooperationService(),
    "rights": RightsService(),
    "annual_report": AnnualReportService(),
}

# 经费管控新增对象（经费占用凭单 / 拨付冲销单）走专用引擎，同时通过统一资源路由
# 暴露；不计入既有 18 个标准模块注册表，避免影响模块计数契约。
_FUND_VOUCHER_SERVICE = FundVoucherService()
_FUND_REVERSAL_SERVICE = FundReversalService()
_FUND_QUOTA_SERVICE = FundQuotaService()
EXTENDED_SERVICES: dict[str, BaseModuleService] = {
    "fund_voucher": _FUND_VOUCHER_SERVICE,
    "funding_voucher": _FUND_VOUCHER_SERVICE,
    "fund-voucher": _FUND_VOUCHER_SERVICE,
    "fund_occupancy": _FUND_VOUCHER_SERVICE,
    "occupancy_voucher": _FUND_VOUCHER_SERVICE,
    "fund_occupation_voucher": _FUND_VOUCHER_SERVICE,
    "fund_reversal": _FUND_REVERSAL_SERVICE,
    "funding_reversal": _FUND_REVERSAL_SERVICE,
    "fund-reversal": _FUND_REVERSAL_SERVICE,
    "reversal": _FUND_REVERSAL_SERVICE,
    "fund_quota": _FUND_QUOTA_SERVICE,
    "fund-quota": _FUND_QUOTA_SERVICE,
    "annual_quota": _FUND_QUOTA_SERVICE,
}


def service_for(module: str) -> BaseModuleService | None:
    return SERVICES.get(module) or EXTENDED_SERVICES.get(module)
