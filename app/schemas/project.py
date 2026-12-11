from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.model import FormStatus, GroupRole
from app.schemas.financial_proxy import ExchangeRateMonth, ProxyCurrency


DEFAULT_PROJECT_NAME = "未命名的專案"


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True, use_enum_values=True)


class OutcomeInput(BaseModel):
    outcome_id: Optional[str] = None
    name: str = Field(min_length=1, max_length=255)


class CostInput(BaseModel):
    cost_id: Optional[str] = None
    name: str = Field(min_length=1, max_length=255)
    price: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=2)
    currency: ProxyCurrency = "TWD"
    exchange_rate_month: ExchangeRateMonth | None = None
    quantity: int = Field(default=1, ge=1)
    funding_source: str = Field(default="", max_length=255)


class StakeholderInput(BaseModel):
    stakeholder_id: Optional[str] = None
    name: str = Field(min_length=1, max_length=255)
    # 關係、類型：選「其他」時存自訂文字
    relation: str = Field(default="", max_length=100)
    stakeholder_type: str = Field(default="", max_length=100)
    notes: str = ""
    pre_form_id: Optional[str] = None
    post_form_id: Optional[str] = None
    # 這位利害關係人的成果與成本；不帶就不動，帶空陣列會全部刪除
    outcomes: Optional[list[OutcomeInput]] = None
    costs: Optional[list[CostInput]] = None

    @model_validator(mode="after")
    def check_forms(self) -> "StakeholderInput":
        if self.pre_form_id and self.pre_form_id == self.post_form_id:
            raise ValueError("前測與後測不可使用同一份表單")
        return self


TempFileId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]


class StakeholderUpdateInput(StakeholderInput):
    # 要保留的已儲存訪綱，沒列到的會刪除；不帶就不動
    interview_file_ids: Optional[list[str]] = None
    # 這次要正式存入的暫存訪綱
    temp_file_ids: list[TempFileId] = Field(default_factory=list)


class OutcomeRead(ORMModel):
    outcome_id: str
    stakeholder_id: Optional[str]
    name: str
    position: int


class CostRead(ORMModel):
    cost_id: str
    stakeholder_id: Optional[str]
    name: str
    price: Decimal
    currency: ProxyCurrency
    exchange_rate_month: ExchangeRateMonth | None
    exchange_rate: Decimal | None
    quantity: int
    funding_source: str
    position: int
    create_time: Optional[datetime]
    update_time: Optional[datetime]


class ProjectCostsRead(BaseModel):
    project_id: str
    costs: list[CostRead]
    total_cost: Decimal


class InterviewFileRead(ORMModel):
    file_id: str
    stakeholder_id: str
    original_name: str
    content_type: str
    size_bytes: int
    create_time: Optional[datetime]


class TempInterviewFileRead(BaseModel):
    temp_file_id: str
    original_name: str
    content_type: str
    size_bytes: int


class LinkedFormRead(ORMModel):
    form_id: str
    stakeholder_id: Optional[str]
    title: Optional[str]
    status: FormStatus


class StakeholderRead(ORMModel):
    stakeholder_id: str
    name: str
    relation: str
    stakeholder_type: str
    notes: str
    position: int
    pre_form_id: Optional[str]
    post_form_id: Optional[str]
    pre_form: Optional[LinkedFormRead]
    post_form: Optional[LinkedFormRead]
    interview_files: list[InterviewFileRead] = Field(default_factory=list)


class ProjectCreate(BaseModel):
    group_id: Optional[str] = None  # 不帶就是個人專案
    name: str = Field(max_length=255)
    organization: str = Field(default="", max_length=255)
    description: str = ""
    begin: datetime
    end: datetime
    status: Literal["draft", "published"] = "draft"
    # 成果與成本放在各利害關係人底下
    stakeholders: list[StakeholderInput] = Field(default_factory=list)

    # 新增專案一定要有名稱
    @field_validator("name")
    @classmethod
    def require_name(cls, value: str) -> str:
        name = value.strip()
        if not name:
            raise ValueError("請輸入專案名稱")
        return name

    @model_validator(mode="after")
    def check_period(self) -> "ProjectCreate":
        if self.end < self.begin:
            raise ValueError("結束時間不可早於開始時間")
        return self


class ProjectUpdate(BaseModel):
    name: Optional[str] = Field(default=None, max_length=255)
    organization: Optional[str] = Field(default=None, max_length=255)
    description: Optional[str] = None
    begin: Optional[datetime] = None
    end: Optional[datetime] = None
    status: Optional[Literal["draft", "published"]] = None
    # 成果與成本放在各利害關係人底下
    stakeholders: Optional[list[StakeholderUpdateInput]] = None

    # 明確送 null 仍交給 router 擋，只把空白名稱換成預設值
    @field_validator("name")
    @classmethod
    def default_name(cls, value: Optional[str]) -> Optional[str]:
        return None if value is None else value.strip() or DEFAULT_PROJECT_NAME


class ProjectRead(ORMModel):
    project_id: str
    owner_id: Optional[str]
    group_id: Optional[str]
    created_by: str
    my_role: Optional[GroupRole] = None
    # 是否為專案成員；從共用資料庫檢視別人的已發布專案時是 False
    is_member: bool = True
    # 作者姓名；目前只有共用資料庫的列表會帶
    creator_name: Optional[str] = None
    name: str
    organization: str
    description: str
    actual_input_cost: Decimal
    begin: datetime
    end: datetime
    status: str
    closed_at: Optional[datetime] = None
    # 送審時間；有值且還沒 published_at 表示審核中
    review_requested_at: Optional[datetime] = None
    published_at: Optional[datetime] = None
    # 群組專案草稿：只有建立者看得到
    is_draft: bool = False
    forms: list[LinkedFormRead] = Field(default_factory=list)
    stakeholders: list[StakeholderRead] = Field(default_factory=list)
    outcomes: list[OutcomeRead] = Field(default_factory=list)
    costs: list[CostRead] = Field(default_factory=list)
    interview_files: list[InterviewFileRead] = Field(default_factory=list)
    create_time: Optional[datetime]
    update_time: Optional[datetime]


class AdminProjectListItem(BaseModel):
    """管理員所有專案列表的一列；只帶列表用得到的欄位"""
    project_id: str
    owner_id: Optional[str]
    group_id: Optional[str]
    name: str
    organization: str
    begin: datetime
    end: datetime
    status: str
    closed_at: Optional[datetime] = None
    review_requested_at: Optional[datetime] = None
    published_at: Optional[datetime] = None
    creator_name: Optional[str] = None
    group_title: Optional[str] = None


class OrganizationOption(BaseModel):
    value: str
    count: int


class AdminProjectPage(BaseModel):
    items: list[AdminProjectListItem]
    total: int
    page: int
    page_size: int
    # {"all": n, "personal": n, "group": n}
    scope_counts: dict[str, int]
    # 目前 scope 底下各狀態的數量：{"all": n, "not_started": n, ...}
    phase_counts: dict[str, int]
    # 所屬單位下拉選單，專案數多的排前面
    organizations: list[OrganizationOption]


class OutcomeValuationInput(BaseModel):
    outcome_id: str
    financial_proxy_id: Optional[str] = None
    exchange_rate_month: ExchangeRateMonth | None = None
    deadweight_rate: Decimal = Field(default=Decimal("0"), ge=0, le=1, max_digits=5, decimal_places=4)
    attribution_rate: Decimal = Field(default=Decimal("0"), ge=0, le=1, max_digits=5, decimal_places=4)
    displacement_rate: Decimal = Field(default=Decimal("0"), ge=0, le=1, max_digits=5, decimal_places=4)
    duration_years: int = Field(default=1, ge=1, le=20)
    dropoff_rate: Decimal = Field(default=Decimal("0"), ge=0, le=1, max_digits=5, decimal_places=4)


class StakeholderSROIUpdate(BaseModel):
    outcomes: list[OutcomeValuationInput] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_unique_outcomes(self) -> "StakeholderSROIUpdate":
        outcome_ids = [item.outcome_id for item in self.outcomes]
        if len(outcome_ids) != len(set(outcome_ids)):
            raise ValueError("同一位利害關係人的成果不可重複")
        return self


class OutcomeValuationRead(BaseModel):
    outcome_id: str
    outcome_name: str
    position: int
    quantity: Decimal
    financial_proxy_id: Optional[str]
    financial_proxy_name: Optional[str]
    financial_proxy_note: Optional[str]
    financial_proxy_value: Decimal | None
    financial_proxy_amount: Decimal | None
    financial_proxy_currency: str | None
    exchange_rate_month: ExchangeRateMonth | None
    exchange_rate: Decimal | None
    exchange_rate_date: date | None
    deadweight_rate: Decimal
    attribution_rate: Decimal
    displacement_rate: Decimal
    duration_years: int
    dropoff_rate: Decimal
    is_included: bool
    scale_score: Optional[float]
    scale_answer_count: int
    scale_passing_question_count: int
    suggested_eligible: Optional[bool]
    calculated_value: Decimal | None


class StakeholderSROIRead(BaseModel):
    project_id: str
    project_name: str
    stakeholder_id: str
    stakeholder_name: str
    stakeholder_role: str
    position: int
    input_cost: Decimal
    discount_rate: Decimal = Decimal("0")  # Older clients still read this field.
    outcomes: list[OutcomeValuationRead]
    total_social_value: Decimal | None
    sroi_ratio: Optional[Decimal]


class ProjectSROIRead(BaseModel):
    input_cost: Decimal
    total_social_value: Decimal | None
    sroi_ratio: Decimal | None
    included_outcome_count: int
    missing_proxy_count: int
    missing_exchange_rate_count: int


class ProjectReviewDecision(BaseModel):
    approved: bool
