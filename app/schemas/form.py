from datetime import date, datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, EmailStr, Field, computed_field, field_validator, model_validator

from app.api.services.form_sharing import public_form_url
from app.core.config import get_settings
from app.models.model import FormStatus, QuestionType, ResponseStatus


SCALE_STARTS = (0, 1)
SCALE_ENDS = range(2, 11)


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True, use_enum_values=True)


class QuestionOptionCreate(BaseModel):
    option_id: Optional[str] = None
    label: str = Field(min_length=1, max_length=255)
    value: Optional[str] = Field(default=None, max_length=255)
    position: Optional[int] = Field(default=None, ge=0)


class QuestionOptionRead(ORMModel):
    option_id: str
    label: str
    value: str
    position: int


class QuestionCreate(BaseModel):
    question_type: QuestionType
    title: Optional[str] = Field(default=None, max_length=255)
    content: str = ""
    position: int = Field(default=0, ge=0)
    scale_begin: Optional[int] = None
    scale_end: Optional[int] = None
    scale_begin_label: Optional[str] = Field(default=None, max_length=255)
    scale_end_label: Optional[str] = Field(default=None, max_length=255)
    is_multiple: bool = False
    jump_rules: list[dict[str, str]] = Field(default_factory=list)
    options: list[QuestionOptionCreate] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_question_settings(self):
        if self.question_type == QuestionType.SC:
            if self.scale_begin is None or self.scale_end is None:
                raise ValueError("量表題必須提供 scale_begin 與 scale_end")
            if self.scale_begin not in SCALE_STARTS:
                raise ValueError("量表最低分只能是 0 或 1")
            if self.scale_end not in SCALE_ENDS:
                raise ValueError("量表最高分必須介於 2 到 10")
        else:
            self.scale_begin_label = None
            self.scale_end_label = None
        if self.question_type == QuestionType.CQ and len(self.options) < 1:
            raise ValueError("選擇題至少需要一個選項")
        if self.question_type != QuestionType.CQ:
            self.options = []
            self.is_multiple = False
        return self


class QuestionUpdate(BaseModel):
    question_type: Optional[QuestionType] = None
    title: Optional[str] = Field(default=None, max_length=255)
    content: Optional[str] = None
    position: Optional[int] = Field(default=None, ge=0)
    scale_begin: Optional[int] = None
    scale_end: Optional[int] = None
    scale_begin_label: Optional[str] = Field(default=None, max_length=255)
    scale_end_label: Optional[str] = Field(default=None, max_length=255)
    is_multiple: Optional[bool] = None
    jump_rules: Optional[list[dict[str, str]]] = None
    options: Optional[list[QuestionOptionCreate]] = None


class QuestionRead(ORMModel):
    question_id: str
    page_id: str
    question_type: QuestionType
    title: Optional[str]
    content: str
    is_required: bool
    position: int
    scale_begin: Optional[int]
    scale_end: Optional[int]
    scale_begin_label: Optional[str] = None
    scale_end_label: Optional[str] = None
    is_multiple: bool
    is_temp: bool
    pre_id: Optional[str]
    next_id: Optional[str]
    jump_rules: list[dict[str, str]] = Field(default_factory=list)
    options: list[QuestionOptionRead] = Field(default_factory=list)

    @field_validator("jump_rules", mode="before")
    @classmethod
    def normalize_legacy_jump_rules(cls, value):
        if value is None or value == {}:
            return []
        if isinstance(value, dict):
            return [value]
        return value


class PageCreate(BaseModel):
    project_outcome_id: Optional[str] = None
    is_respondent_info: bool = False
    title: Optional[str] = Field(default=None, max_length=255)
    content: str = ""
    position: int = Field(default=0, ge=0)
    questions: list[QuestionCreate] = Field(default_factory=list)


class PageUpdate(BaseModel):
    project_outcome_id: Optional[str] = None
    is_respondent_info: Optional[bool] = None
    title: Optional[str] = Field(default=None, max_length=255)
    content: Optional[str] = None
    position: Optional[int] = Field(default=None, ge=0)


class PageRead(ORMModel):
    page_id: str
    project_outcome_id: Optional[str]
    is_respondent_info: bool
    title: Optional[str]
    content: str
    position: int
    questions: list[QuestionRead] = Field(default_factory=list)


class FormCreate(BaseModel):
    project_id: str
    title: str = Field(min_length=1, max_length=255)
    content: str = ""
    status: FormStatus = FormStatus.DRAFT
    shuffle_outcome_questions: bool = True
    pages: list[PageCreate] = Field(default_factory=lambda: [PageCreate()])


class FormUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=255)
    content: Optional[str] = None
    status: Optional[FormStatus] = None
    shuffle_outcome_questions: Optional[bool] = None


class PageStructure(BaseModel):
    page_id: str
    question_ids: list[str] = Field(default_factory=list)


class FormStructureSave(BaseModel):
    pages: list[PageStructure] = Field(min_length=1)


class ConsentUpdate(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    organization_name: str = Field(min_length=1, max_length=255)
    content: str = Field(min_length=1)
    secondary_use_description: str = ""
    withdrawal_method: str = ""
    contact_name: str = Field(default="", max_length=255)
    contact_email: str = Field(default="", max_length=255)
    contact_phone: str = Field(default="", max_length=100)
    secondary_use_enabled: bool = True


class ConsentRead(ORMModel):
    consent_id: str
    version: int
    is_published: bool
    title: str
    organization_name: str
    content: str
    secondary_use_description: str
    withdrawal_method: str
    contact_name: str
    contact_email: str
    contact_phone: str
    secondary_use_enabled: bool
    published_at: Optional[datetime]


class FormRead(ORMModel):
    form_id: str
    project_id: Optional[str]
    public_token: Optional[str]
    author_id: str
    title: Optional[str]
    content: Optional[str]
    status: FormStatus
    shuffle_outcome_questions: bool
    outcome_sync_index: int
    create_time: Optional[datetime]
    update_time: Optional[datetime]
    pages: list[PageRead] = Field(default_factory=list)
    consent: Optional[ConsentRead] = Field(default=None, validation_alias="draft_consent")

    @computed_field
    @property
    def public_url(self) -> str | None:
        if self.status == FormStatus.PUBLISHED.value and self.public_token:
            return public_form_url(self.public_token)
        return None

    @computed_field
    @property
    def qr_code_url(self) -> str | None:
        if self.status == FormStatus.PUBLISHED.value and self.public_token:
            prefix = get_settings().api_v1_prefix.rstrip("/")
            return f"{prefix}/form/public/{self.public_token}/qr-code"
        return None


class PublicFormRead(ORMModel):
    public_token: str
    title: Optional[str]
    content: Optional[str]
    shuffle_outcome_questions: bool
    pages: list[PageRead] = Field(default_factory=list)
    consent: ConsentRead = Field(validation_alias="published_consent")


class AnswerInput(BaseModel):
    question_id: str
    text_value: Optional[str] = None
    number_value: Optional[int] = None
    date_value: Optional[date] = None
    option_ids: list[str] = Field(default_factory=list)


class ConsentSubmission(BaseModel):
    consent_id: str
    participant_agreed: bool
    secondary_use_agreed: bool = False


class FormResponseCreate(BaseModel):
    respondent_email: EmailStr
    consent: ConsentSubmission
    answers: list[AnswerInput] = Field(default_factory=list)


class RespondentEmailCheck(BaseModel):
    respondent_email: EmailStr


class RespondentEmailAvailability(BaseModel):
    can_submit: bool


class AnswerRead(ORMModel):
    answer_id: str
    question_id: str
    content: Optional[str]
    number_value: Optional[int]
    date_value: Optional[date]
    option_ids: list[str] = Field(default_factory=list)


class ConsentRecordRead(ORMModel):
    consent_record_id: str
    consent_id: str
    participant_agreed: bool
    secondary_use_agreed: bool
    consented_at: datetime


class FormResponseRead(ORMModel):
    response_id: str
    form_id: str
    respondent_email: Optional[str]
    status: ResponseStatus
    is_duplicate_legacy: bool
    started_at: datetime
    submitted_at: Optional[datetime]
    answers: list[AnswerRead] = Field(default_factory=list)
    consent: Optional[ConsentRecordRead] = Field(default=None, validation_alias="consent_record")
