from datetime import datetime, timedelta, timezone
import secrets

from fastapi import APIRouter, Depends, status, Request
from fastapi.responses import Response
from sqlalchemy import and_, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm import selectinload, with_loader_criteria

from app.api.services.form_drafts import new_form_consent
from app.api.services.form_sharing import public_form_url, render_form_qr
from app.core.deps import return_payload
from app.core.exceptions import APIException
from app.core.permissions import (
    accessible_project_filter,
    get_member_project_role,
    require_form_role,
    require_project_role,
)
from app.db.session import get_db
from app.models.model import (
    Answer,
    AnswerChoice,
    ConsentRecord,
    Form,
    FormConsent,
    FormResponse,
    FormStatus,
    GroupRole,
    Page,
    Project,
    ProjectOutcome,
    ProjectStakeholder,
    Question,
    QuestionOption,
    QuestionType,
    ResponseStatus,
)
from app.schemas.form import (
    SCALE_ENDS,
    SCALE_STARTS,
    AnswerRead,
    ConsentRead,
    ConsentRecordRead,
    ConsentUpdate,
    FormCreate,
    FormRead,
    FormResponseCreate,
    FormResponseRead,
    FormStructureSave,
    FormUpdate,
    PageCreate,
    PageRead,
    PageUpdate,
    PublicFormRead,
    QuestionCreate,
    QuestionRead,
    QuestionUpdate,
    RespondentEmailAvailability,
    RespondentEmailCheck,
)

router = APIRouter()


def _user_id(payload: dict) -> str:
    user_id = payload.get("user_id")
    if not user_id:
        raise APIException(401, "10005", "Invalid token payload")
    return str(user_id)


def _get_form(db: Session, form_id: str, user_id: str, min_role: GroupRole = GroupRole.EDITOR) -> Form:
    form = db.query(Form).filter(
        Form.form_id == form_id,
        Form.is_delete.is_(False),
    ).first()
    require_form_role(db, form, user_id, min_role)
    return form


def _get_project(db: Session, project_id: str, user_id: str, min_role: GroupRole) -> Project:
    project = db.query(Project).filter(
        Project.project_id == project_id,
        Project.is_delete.is_(False),
    ).first()
    require_project_role(db, project, user_id, min_role)
    return project


def _validate_project_outcome(
    db: Session,
    outcome_id: str | None,
    user_id: str,
    project_id: str | None = None,
    stakeholder_id: str | None = None,
) -> None:
    if outcome_id is None:
        return
    query = db.query(Project).join(ProjectOutcome).filter(
        ProjectOutcome.outcome_id == outcome_id,
        ProjectOutcome.is_delete.is_(False),
        Project.is_delete.is_(False),
    )
    if project_id is not None:
        query = query.filter(ProjectOutcome.project_id == project_id)
    if stakeholder_id is not None:
        query = query.filter(ProjectOutcome.stakeholder_id == stakeholder_id)
    project = query.first()
    if project is None:
        raise APIException(400, "30003", "Project outcome does not belong to this user")
    require_project_role(db, project, user_id, GroupRole.EDITOR)


def _form_query(db: Session):
    return db.query(Form).options(
        selectinload(Form.pages).selectinload(Page.questions).selectinload(Question.options),
        selectinload(Form.consent_versions),
        selectinload(Form.published_consent),
        with_loader_criteria(Page, Page.is_delete.is_(False)),
        with_loader_criteria(Question, Question.is_delete.is_(False)),
        with_loader_criteria(QuestionOption, QuestionOption.is_delete.is_(False)),
    )


def _public_form_query(db: Session):
    return db.query(Form).options(
        selectinload(Form.pages).selectinload(Page.questions).selectinload(Question.options),
        selectinload(Form.published_consent),
        with_loader_criteria(Page, Page.is_delete.is_(False)),
        with_loader_criteria(
            Question,
            Question.is_delete.is_(False) & Question.is_temp.is_(False),
        ),
        with_loader_criteria(QuestionOption, QuestionOption.is_delete.is_(False)),
    )


def _cleanup_expired_temporary_questions(db: Session) -> int:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    expired_ids = [
        question_id
        for (question_id,) in db.query(Question.question_id).filter(
            Question.is_temp.is_(True),
            Question.create_time < cutoff,
        ).all()
    ]
    if not expired_ids:
        return 0
    # 過期暫存題目直接實體刪除；model 已無 ORM cascade，所以先刪選項再刪題目
    db.query(QuestionOption).filter(
        QuestionOption.question_id.in_(expired_ids),
    ).delete(synchronize_session=False)
    db.query(Question).filter(
        Question.question_id.in_(expired_ids),
    ).delete(synchronize_session=False)
    db.commit()
    return len(expired_ids)


def _add_question(
    form: Form,
    page: Page,
    data: QuestionCreate,
    *,
    is_temp: bool = False,
) -> Question:
    question = Question(
        form=form,
        page=page,
        question_type=data.question_type,
        title=data.title,
        content=data.content,
        is_required=data.question_type != QuestionType.DS,
        position=data.position,
        scale_begin=data.scale_begin,
        scale_end=data.scale_end,
        scale_begin_label=data.scale_begin_label,
        scale_end_label=data.scale_end_label,
        is_multiple=data.is_multiple,
        jump_rules=data.jump_rules,
        is_temp=is_temp,
    )
    for index, option in enumerate(data.options):
        question.options.append(QuestionOption(
            label=option.label,
            value=option.value or option.label,
            position=option.position if option.position is not None else index,
        ))
    return question


def _link_questions(questions: list[Question]) -> None:
    for index, question in enumerate(questions):
        question.pre_id = questions[index - 1].question_id if index > 0 else None
        question.next_id = questions[index + 1].question_id if index + 1 < len(questions) else None


def _ensure_public_token(form: Form) -> None:
    if not form.public_token:
        form.public_token = secrets.token_urlsafe(18)


def _validate_consent_for_publish(consent: FormConsent | None) -> None:
    if consent is None:
        raise APIException(400, "20036", "Informed consent is required before publishing")
    required_fields = {
        "同意書標題": consent.title,
        "主辦單位": consent.organization_name,
        "同意書內容": consent.content,
        "聯絡人": consent.contact_name,
        "聯絡 Email": consent.contact_email,
    }
    missing = [label for label, value in required_fields.items() if not value or not value.strip()]
    if missing:
        raise APIException(400, "20037", f"Informed consent is incomplete: {', '.join(missing)}")


def _publish_consent_snapshot(db: Session, form: Form) -> None:
    draft = form.draft_consent
    _validate_consent_for_publish(draft)
    latest_version = db.query(func.max(FormConsent.version)).filter(
        FormConsent.form_id == form.form_id,
        FormConsent.is_published.is_(True),
    ).scalar() or 0
    snapshot = FormConsent(
        form=form,
        version=latest_version + 1,
        is_published=True,
        title=draft.title,
        organization_name=draft.organization_name,
        content=draft.content,
        secondary_use_description=draft.secondary_use_description,
        withdrawal_method=draft.withdrawal_method,
        contact_name=draft.contact_name,
        contact_email=draft.contact_email,
        contact_phone=draft.contact_phone,
        secondary_use_enabled=draft.secondary_use_enabled,
        published_at=datetime.now(timezone.utc),
    )
    db.add(snapshot)
    db.flush()
    form.published_consent = snapshot


def _validate_form_for_publish(form: Form) -> None:
    if not form.title or not form.title.strip():
        raise APIException(400, "20026", "Form title is required before publishing")
    active_pages = [page for page in form.pages if not page.is_delete]
    if not active_pages:
        raise APIException(400, "20027", "At least one block is required before publishing")
    if not any(page.is_respondent_info for page in active_pages):
        raise APIException(400, "20032", "Respondent information block is required before publishing")
    _validate_consent_for_publish(form.draft_consent)
    for page in active_pages:
        if not page.title or not page.title.strip():
            raise APIException(400, "20028", "Every block needs a title before publishing")
        active_questions = [
            question for question in page.questions
            if not question.is_delete and not question.is_temp
        ]
        if not page.is_respondent_info and not any(question.question_type != QuestionType.DS for question in active_questions):
            raise APIException(400, "20029", f"Block has no answerable question: {page.page_id}")
        for question in active_questions:
            question_text = (question.title or question.content) if question.question_type == QuestionType.DS else question.title
            if not question_text or not question_text.strip():
                raise APIException(400, "20030", f"Question is incomplete: {question.question_id}")
            if question.question_type == QuestionType.CQ:
                active_options = [option for option in question.options if not option.is_delete]
                if not active_options or any(not option.label.strip() for option in active_options):
                    raise APIException(400, "20031", f"Choice options are incomplete: {question.question_id}")


@router.post("", response_model=FormRead, status_code=status.HTTP_201_CREATED)
def create_form(
    data: FormCreate,
    db: Session = Depends(get_db),
    payload: dict = Depends(return_payload),
) -> Form:
    user_id = _user_id(payload)
    _get_project(db, data.project_id, user_id, GroupRole.EDITOR)
    form = Form(
        author_id=user_id,
        project_id=data.project_id,
        title=data.title,
        content=data.content,
        status=data.status,
        shuffle_outcome_questions=data.shuffle_outcome_questions,
    )
    form.consent_versions.append(new_form_consent())
    if data.status == FormStatus.PUBLISHED:
        _ensure_public_token(form)
    if sum(page.is_respondent_info for page in data.pages) > 1:
        raise APIException(400, "20033", "A form can only have one respondent information block")
    for page_data in data.pages:
        if page_data.is_respondent_info and page_data.project_outcome_id is not None:
            raise APIException(400, "20034", "Respondent information block cannot link to a project outcome")
        _validate_project_outcome(db, page_data.project_outcome_id, user_id, data.project_id)
        page = Page(
            project_outcome_id=page_data.project_outcome_id,
            is_respondent_info=page_data.is_respondent_info,
            title=page_data.title,
            content=page_data.content,
            position=page_data.position,
        )
        form.pages.append(page)
        for question_data in page_data.questions:
            _add_question(form, page, question_data)

    db.add(form)
    db.flush()
    if data.status == FormStatus.PUBLISHED:
        _validate_form_for_publish(form)
        _publish_consent_snapshot(db, form)
    ordered_questions = [
        question
        for page in sorted(form.pages, key=lambda item: item.position)
        for question in sorted(page.questions, key=lambda item: item.position)
    ]
    _link_questions(ordered_questions)
    db.commit()
    return _form_query(db).filter(Form.form_id == form.form_id).one()


@router.get("", response_model=list[FormRead])
def list_forms(
    db: Session = Depends(get_db),
    payload: dict = Depends(return_payload),
) -> list[Form]:
    _cleanup_expired_temporary_questions(db)
    user_id = _user_id(payload)
    accessible_project_ids = db.query(Project.project_id).filter(
        accessible_project_filter(db, user_id),
        Project.is_delete.is_(False),
    )
    return _form_query(db).filter(
        or_(
            and_(Form.project_id.is_(None), Form.author_id == user_id),
            Form.project_id.in_(accessible_project_ids),
        ),
        Form.is_delete.is_(False),
    ).order_by(Form.create_time.desc()).all()


@router.get("/{form_id}", response_model=FormRead)
def get_form(
    form_id: str,
    db: Session = Depends(get_db),
    payload: dict = Depends(return_payload),
) -> Form:
    _cleanup_expired_temporary_questions(db)
    _get_form(db, form_id, _user_id(payload), GroupRole.VIEWER)
    return _form_query(db).filter(Form.form_id == form_id).one()


@router.put("/{form_id}/consent", response_model=ConsentRead)
def update_form_consent(
    form_id: str,
    data: ConsentUpdate,
    db: Session = Depends(get_db),
    payload: dict = Depends(return_payload),
) -> FormConsent:
    form = _get_form(db, form_id, _user_id(payload), GroupRole.EDITOR)
    consent = db.query(FormConsent).filter(
        FormConsent.form_id == form_id,
        FormConsent.is_published.is_(False),
        FormConsent.is_delete.is_(False),
    ).first()
    if consent is None:
        consent = new_form_consent()
        form.consent_versions.append(consent)
    for field, value in data.model_dump().items():
        setattr(consent, field, value)
    db.commit()
    db.refresh(consent)
    return consent


@router.post("/{form_id}/sync-project-outcomes", response_model=FormRead)
def sync_project_outcomes(
    form_id: str,
    db: Session = Depends(get_db),
    payload: dict = Depends(return_payload),
) -> Form:
    """只將這份表單同步進度之後新增的專案成果轉成區段。"""
    form = _get_form(db, form_id, _user_id(payload), GroupRole.EDITOR)
    if form.project_id is None:
        raise APIException(400, "20035", "Form is not linked to a project")

    pending_query = db.query(ProjectOutcome).filter(
        ProjectOutcome.project_id == form.project_id,
        ProjectOutcome.sync_index > form.outcome_sync_index,
    )
    if form.stakeholder_id is not None:
        pending_query = pending_query.filter(ProjectOutcome.stakeholder_id == form.stakeholder_id)
    pending_outcomes = pending_query.order_by(ProjectOutcome.sync_index).all()
    if not pending_outcomes:
        return _form_query(db).filter(Form.form_id == form_id).one()

    # 舊表單在導入同步遊標前可能已經有成果區段，這些也不可重複新增。
    linked_outcome_ids = {
        outcome_id
        for (outcome_id,) in db.query(Page.project_outcome_id).filter(
            Page.form_id == form_id,
            Page.project_outcome_id.is_not(None),
        ).all()
    }
    active_pages = db.query(Page).filter(
        Page.form_id == form_id,
        Page.is_delete.is_(False),
    ).all()
    next_position = max((page.position for page in active_pages), default=-1) + 1

    for outcome in pending_outcomes:
        if outcome.is_delete or outcome.outcome_id in linked_outcome_ids:
            continue
        db.add(Page(
            form=form,
            project_outcome_id=outcome.outcome_id,
            is_respondent_info=False,
            title=outcome.name,
            content="",
            position=next_position,
        ))
        linked_outcome_ids.add(outcome.outcome_id)
        next_position += 1

    form.outcome_sync_index = pending_outcomes[-1].sync_index
    db.commit()
    return _form_query(db).filter(Form.form_id == form_id).one()


@router.get("/public/{public_token}", response_model=PublicFormRead)
def get_published_form(public_token: str, db: Session = Depends(get_db)) -> Form:
    form = _public_form_query(db).filter(
        Form.public_token == public_token,
        Form.status == FormStatus.PUBLISHED,
        Form.is_delete.is_(False),
    ).first()
    if form is None:
        raise APIException(404, "20001", "Published form not found")
    if form.published_consent is None:
        raise APIException(409, "20038", "This form must be republished with informed consent")
    return form


@router.get(
    "/public/{public_token}/qr-code",
    response_class=Response,
    responses={200: {"content": {"image/png": {}}}},
)
def get_public_form_qr(public_token: str, db: Session = Depends(get_db)) -> Response:
    form = db.query(Form.published_consent_id).filter(
        Form.public_token == public_token,
        Form.status == FormStatus.PUBLISHED,
        Form.is_delete.is_(False),
    ).first()
    if form is None:
        raise APIException(404, "20001", "Published form not found")
    if form.published_consent_id is None:
        raise APIException(409, "20038", "This form must be republished with informed consent")
    return Response(
        content=render_form_qr(public_form_url(public_token)),
        media_type="image/png",
        headers={"Cache-Control": "no-cache"},
    )


@router.patch("/{form_id}", response_model=FormRead)
def update_form(
    form_id: str,
    data: FormUpdate,
    db: Session = Depends(get_db),
    payload: dict = Depends(return_payload),
) -> Form:
    form = _get_form(db, form_id, _user_id(payload))
    changes = data.model_dump(exclude_unset=True)
    is_publish_request = changes.get("status") == FormStatus.PUBLISHED
    for field, value in changes.items():
        setattr(form, field, value)
    if is_publish_request:
        publishable_form = _form_query(db).filter(Form.form_id == form_id).one()
        _validate_form_for_publish(publishable_form)
        _ensure_public_token(form)
        _publish_consent_snapshot(db, publishable_form)
    db.commit()
    return _form_query(db).filter(Form.form_id == form_id).one()


@router.put("/{form_id}/structure", response_model=FormRead)
def save_form_structure(
    form_id: str,
    data: FormStructureSave,
    db: Session = Depends(get_db),
    payload: dict = Depends(return_payload),
) -> Form:
    """Finalize temporary questions and build the default linked-list order."""
    form = _get_form(db, form_id, _user_id(payload))
    active_pages = db.query(Page).filter(
        Page.form_id == form_id,
        Page.is_delete.is_(False),
    ).all()
    page_map = {page.page_id: page for page in active_pages}
    submitted_page_ids = [item.page_id for item in data.pages]
    if len(set(submitted_page_ids)) != len(submitted_page_ids):
        raise APIException(400, "20020", "Duplicate page in form structure")
    if set(submitted_page_ids) != set(page_map):
        raise APIException(400, "20021", "Form structure must contain every active page")

    active_questions = db.query(Question).filter(
        Question.form_id == form_id,
        Question.is_delete.is_(False),
    ).all()
    question_map = {question.question_id: question for question in active_questions}
    ordered_questions: list[Question] = []
    seen_question_ids: set[str] = set()

    for page_position, page_data in enumerate(data.pages):
        page = page_map[page_data.page_id]
        page.position = page_position
        for question_position, question_id in enumerate(page_data.question_ids):
            if question_id in seen_question_ids:
                raise APIException(400, "20022", "Duplicate question in form structure")
            question = question_map.get(question_id)
            if question is None:
                raise APIException(400, "20023", "Question does not belong to this form")
            seen_question_ids.add(question_id)
            question.page = page
            question.position = question_position
            question.is_temp = False
            ordered_questions.append(question)

    saved_question_ids = {
        question.question_id for question in active_questions if not question.is_temp
    }
    if not saved_question_ids.issubset(seen_question_ids):
        raise APIException(400, "20024", "Saved questions cannot be omitted from form structure")

    _link_questions(ordered_questions)

    db.commit()
    return _form_query(db).filter(Form.form_id == form.form_id).one()


@router.delete("/{form_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_form(
    form_id: str,
    db: Session = Depends(get_db),
    payload: dict = Depends(return_payload),
) -> None:
    form = _get_form(db, form_id, _user_id(payload))
    if form.stakeholder_id is not None and db.query(ProjectStakeholder.stakeholder_id).filter(
        ProjectStakeholder.stakeholder_id == form.stakeholder_id, ProjectStakeholder.is_delete.is_(False)
    ).first():
        raise APIException(409, "20043", "仍在使用的利害關係人專屬表單無法刪除")
    form.is_delete = True
    db.commit()


@router.post("/{form_id}/pages", response_model=PageRead, status_code=status.HTTP_201_CREATED)
def create_page(
    form_id: str,
    data: PageCreate,
    db: Session = Depends(get_db),
    payload: dict = Depends(return_payload),
) -> Page:
    user_id = _user_id(payload)
    form = _get_form(db, form_id, user_id)
    if data.is_respondent_info:
        existing = db.query(Page.page_id).filter(
            Page.form_id == form_id,
            Page.is_respondent_info.is_(True),
            Page.is_delete.is_(False),
        ).first()
        if existing is not None:
            raise APIException(400, "20033", "A form can only have one respondent information block")
        if data.project_outcome_id is not None:
            raise APIException(400, "20034", "Respondent information block cannot link to a project outcome")
    _validate_project_outcome(db, data.project_outcome_id, user_id, form.project_id, form.stakeholder_id)
    page = Page(
        form=form,
        project_outcome_id=data.project_outcome_id,
        is_respondent_info=data.is_respondent_info,
        title=data.title,
        content=data.content,
        position=data.position,
    )
    for question_data in data.questions:
        _add_question(form, page, question_data)
    db.add(page)
    db.commit()
    db.refresh(page)
    return page


@router.patch("/pages/{page_id}", response_model=PageRead)
def update_page(
    page_id: str,
    data: PageUpdate,
    db: Session = Depends(get_db),
    payload: dict = Depends(return_payload),
) -> Page:
    user_id = _user_id(payload)
    page = db.query(Page).join(Form).filter(
        Page.page_id == page_id,
        Page.is_delete.is_(False),
        Form.is_delete.is_(False),
    ).first()
    if page is None:
        raise APIException(404, "20002", "Page not found")
    require_form_role(db, page.form, user_id, GroupRole.EDITOR)
    changes = data.model_dump(exclude_unset=True)
    if changes.get("is_respondent_info"):
        duplicate = db.query(Page.page_id).filter(
            Page.form_id == page.form_id,
            Page.page_id != page.page_id,
            Page.is_respondent_info.is_(True),
            Page.is_delete.is_(False),
        ).first()
        if duplicate is not None:
            raise APIException(400, "20033", "A form can only have one respondent information block")
        if changes.get("project_outcome_id", page.project_outcome_id) is not None:
            raise APIException(400, "20034", "Respondent information block cannot link to a project outcome")
    if "project_outcome_id" in changes:
        _validate_project_outcome(
            db, changes["project_outcome_id"], user_id, page.form.project_id, page.form.stakeholder_id,
        )
    for field, value in changes.items():
        setattr(page, field, value)
    db.commit()
    db.refresh(page)
    return page


@router.delete("/pages/{page_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_page(
    page_id: str,
    db: Session = Depends(get_db),
    payload: dict = Depends(return_payload),
) -> None:
    page = db.query(Page).options(selectinload(Page.questions)).join(Form).filter(
        Page.page_id == page_id,
        Page.is_delete.is_(False),
        Form.is_delete.is_(False),
    ).first()
    if page is None:
        raise APIException(404, "20002", "Page not found")
    require_form_role(db, page.form, _user_id(payload), GroupRole.EDITOR)
    active_page_count = db.query(Page).filter(
        Page.form_id == page.form_id,
        Page.is_delete.is_(False),
    ).count()
    if active_page_count <= 1:
        raise APIException(400, "20025", "A form must keep at least one block")
    page.is_delete = True
    for question in page.questions:
        question.is_delete = True
    db.commit()


@router.post("/{form_id}/pages/{page_id}/questions", response_model=QuestionRead, status_code=status.HTTP_201_CREATED)
def create_question(
    form_id: str,
    page_id: str,
    data: QuestionCreate,
    db: Session = Depends(get_db),
    payload: dict = Depends(return_payload),
) -> Question:
    _cleanup_expired_temporary_questions(db)
    form = _get_form(db, form_id, _user_id(payload))
    page = db.query(Page).filter(
        Page.page_id == page_id,
        Page.form_id == form_id,
        Page.is_delete.is_(False),
    ).first()
    if page is None:
        raise APIException(404, "20002", "Page not found")
    question = _add_question(form, page, data, is_temp=True)
    db.add(question)
    db.commit()
    db.refresh(question)
    return question


@router.patch("/questions/{question_id}", response_model=QuestionRead)
def update_question(
    question_id: str,
    data: QuestionUpdate,
    db: Session = Depends(get_db),
    payload: dict = Depends(return_payload),
) -> Question:
    question = db.query(Question).options(selectinload(Question.options)).join(Form).filter(
        Question.question_id == question_id,
        Question.is_delete.is_(False),
        Form.is_delete.is_(False),
    ).first()
    if question is None:
        raise APIException(404, "20003", "Question not found")
    require_form_role(db, question.form, _user_id(payload), GroupRole.EDITOR)

    changes = data.model_dump(exclude_unset=True)
    option_data = changes.pop("options", None)
    for field, value in changes.items():
        setattr(question, field, value)
    question.is_required = question.question_type != QuestionType.DS
    if question.question_type == QuestionType.SC:
        if question.scale_begin is None or question.scale_end is None:
            raise APIException(400, "20016", "Scale question requires scale_begin and scale_end")
        if question.scale_begin not in SCALE_STARTS:
            raise APIException(400, "20017", "Scale questions must start at 0 or 1")
        if question.scale_end not in SCALE_ENDS:
            raise APIException(400, "20018", "Scale questions must end between 2 and 10")
    else:
        question.scale_begin_label = None
        question.scale_end_label = None
    if question.question_type != QuestionType.CQ:
        for option in question.options:
            option.is_delete = True
        question.is_multiple = False
    if option_data is not None and question.question_type == QuestionType.CQ:
        existing_options = {option.option_id: option for option in question.options}
        retained_ids: set[str] = set()
        for index, option in enumerate(option_data):
            option_id = option.get("option_id")
            existing = existing_options.get(option_id) if option_id else None
            if existing:
                existing.label = option["label"]
                existing.value = option.get("value") or option["label"]
                existing.position = option.get("position") if option.get("position") is not None else index
                existing.is_delete = False
                retained_ids.add(existing.option_id)
            else:
                question.options.append(QuestionOption(
                    label=option["label"],
                    value=option.get("value") or option["label"],
                    position=option.get("position") if option.get("position") is not None else index,
                ))
        for option_id, existing in existing_options.items():
            if option_id not in retained_ids:
                existing.is_delete = True
    active_option_count = sum(not option.is_delete for option in question.options)
    if question.question_type == QuestionType.CQ and active_option_count < 1:
        raise APIException(400, "20018", "Choice question requires at least one option")
    db.commit()
    db.refresh(question)
    return question


@router.delete("/questions/{question_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_question(
    question_id: str,
    db: Session = Depends(get_db),
    payload: dict = Depends(return_payload),
) -> None:
    question = db.query(Question).join(Form).filter(
        Question.question_id == question_id,
        Question.is_delete.is_(False),
        Form.is_delete.is_(False),
    ).first()
    if question is None:
        raise APIException(404, "20003", "Question not found")
    require_form_role(db, question.form, _user_id(payload), GroupRole.EDITOR)
    question.is_delete = True
    db.commit()


def _has_answer(answer, question: Question) -> bool:
    if question.question_type == QuestionType.OQ:
        return bool(answer.text_value and answer.text_value.strip())
    if question.question_type == QuestionType.SC:
        return answer.number_value is not None
    if question.question_type == QuestionType.DT:
        return answer.date_value is not None
    if question.question_type == QuestionType.CQ:
        return bool(answer.option_ids)
    return False


def _serialize_response(response: FormResponse, *, include_email: bool = True) -> FormResponseRead:
    return FormResponseRead(
        response_id=response.response_id,
        form_id=response.form_id,
        respondent_email=response.respondent_email if include_email else None,
        status=response.status,
        is_duplicate_legacy=response.is_duplicate_legacy,
        started_at=response.started_at,
        submitted_at=response.submitted_at,
        consent_record=ConsentRecordRead.model_validate(response.consent_record)
        if response.consent_record is not None
        else None,
        answers=[AnswerRead(
            answer_id=answer.answer_id,
            question_id=answer.question_id,
            content=answer.content,
            number_value=answer.number_value,
            date_value=answer.date_value,
            option_ids=[choice.option_id for choice in answer.selected_options],
        ) for answer in response.answers],
    )


@router.post(
    "/public/{public_token}/responses/check-email",
    response_model=RespondentEmailAvailability,
)
def check_response_email(
    public_token: str,
    data: RespondentEmailCheck,
    db: Session = Depends(get_db),
) -> RespondentEmailAvailability:
    form = db.query(Form.form_id).filter(
        Form.public_token == public_token,
        Form.status == FormStatus.PUBLISHED,
        Form.is_delete.is_(False),
    ).first()
    if form is None:
        raise APIException(404, "20001", "Published form not found")

    respondent_email = str(data.respondent_email).strip().lower()
    existing_response = db.query(FormResponse.response_id).filter(
        FormResponse.form_id == form.form_id,
        func.lower(FormResponse.respondent_email) == respondent_email,
        FormResponse.is_delete.is_(False),
    ).first()
    return RespondentEmailAvailability(can_submit=existing_response is None)


@router.post("/public/{public_token}/responses", response_model=FormResponseRead, status_code=status.HTTP_201_CREATED)
def submit_response(
    public_token: str,
    data: FormResponseCreate,
    db: Session = Depends(get_db),
) -> FormResponseRead:
    form = _public_form_query(db).filter(
        Form.public_token == public_token,
        Form.status == FormStatus.PUBLISHED,
        Form.is_delete.is_(False),
    ).first()
    if form is None:
        raise APIException(404, "20001", "Published form not found")

    consent = form.published_consent
    submitted_consent = data.consent
    if consent is None:
        raise APIException(409, "20038", "This form must be republished with informed consent")
    if submitted_consent.consent_id != consent.consent_id:
        raise APIException(409, "20039", "Informed consent was updated; please reload the form")
    if not submitted_consent.participant_agreed:
        raise APIException(400, "20040", "Participant consent is required")
    respondent_email = str(data.respondent_email).strip().lower()
    existing_response = db.query(FormResponse.response_id).filter(
        FormResponse.form_id == form.form_id,
        func.lower(FormResponse.respondent_email) == respondent_email,
        FormResponse.is_delete.is_(False),
    ).first()
    if existing_response is not None:
        raise APIException(409, "20016", "這個 Email 已填寫過此表單")

    submitted = {item.question_id: item for item in data.answers}
    if len(submitted) != len(data.answers):
        raise APIException(400, "20010", "Duplicate question answer")

    questions = {
        question.question_id: question
        for page in form.pages
        for question in page.questions
        if question.question_type != QuestionType.DS
    }
    unknown_ids = set(submitted) - set(questions)
    if unknown_ids:
        raise APIException(400, "20011", "Answer contains a question outside this form")

    for question in questions.values():
        answer = submitted.get(question.question_id)
        if answer is None or not _has_answer(answer, question):
            raise APIException(400, "20012", f"Required question is missing: {question.question_id}")
        if question.question_type == QuestionType.SC and answer.number_value is not None:
            if not question.scale_begin <= answer.number_value <= question.scale_end:
                raise APIException(400, "20013", "Scale answer is outside the allowed range")
        if question.question_type == QuestionType.CQ:
            allowed = {option.option_id for option in question.options if not option.is_delete}
            if not set(answer.option_ids).issubset(allowed):
                raise APIException(400, "20014", "Invalid choice option")
            if not question.is_multiple and len(answer.option_ids) > 1:
                raise APIException(400, "20015", "This question only allows one option")

    response = FormResponse(
        form=form,
        respondent_email=respondent_email,
        status=ResponseStatus.SUBMITTED,
        submitted_at=datetime.now(timezone.utc),
    )
    response.consent_record = ConsentRecord(
        consent=consent,
        respondent_email=respondent_email,
        participant_agreed=True,
        secondary_use_agreed=(
            submitted_consent.secondary_use_agreed
            if consent.secondary_use_enabled
            else False
        ),
    )
    for question_id, submitted_answer in submitted.items():
        question = questions[question_id]
        answer = Answer(
            form=form,
            response=response,
            form_id=form.form_id,
            page_id=question.page_id,
            question=question,
            content=submitted_answer.text_value if question.question_type == QuestionType.OQ else None,
            number_value=submitted_answer.number_value if question.question_type == QuestionType.SC else None,
            date_value=submitted_answer.date_value if question.question_type == QuestionType.DT else None,
            email=response.respondent_email,
        )
        for option_id in submitted_answer.option_ids:
            answer.selected_options.append(AnswerChoice(option_id=option_id))
        response.answers.append(answer)

    db.add(response)
    try:
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise APIException(409, "20016", "這個 Email 已填寫過此表單") from error
    response = db.query(FormResponse).options(
        selectinload(FormResponse.answers).selectinload(Answer.selected_options),
        selectinload(FormResponse.consent_record),
    ).filter(FormResponse.response_id == response.response_id).one()
    return _serialize_response(response)


@router.get("/{form_id}/responses", response_model=list[FormResponseRead])
def list_responses(
    form_id: str,
    db: Session = Depends(get_db),
    payload: dict = Depends(return_payload),
) -> list[FormResponseRead]:
    user_id = _user_id(payload)
    form = _get_form(db, form_id, user_id, GroupRole.VIEWER)
    # Published projects can be viewed by people outside the project.
    include_email = (
        form.project is None or get_member_project_role(db, form.project, user_id) is not None
    )
    responses = db.query(FormResponse).options(
        selectinload(FormResponse.answers).selectinload(Answer.selected_options),
        selectinload(FormResponse.consent_record),
        with_loader_criteria(Answer, Answer.is_delete.is_(False)),
    ).filter(
        FormResponse.form_id == form_id,
        FormResponse.is_delete.is_(False),
    ).order_by(FormResponse.submitted_at.desc()).all()
    return [_serialize_response(response, include_email=include_email) for response in responses]
