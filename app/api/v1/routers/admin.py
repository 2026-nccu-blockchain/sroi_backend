from fastapi import APIRouter, Request, Depends
from fastapi.responses import FileResponse
from sqlalchemy import func, or_
from sqlalchemy.orm import Session, selectinload
from app.db.session import get_db
from app.models.model import Role, GroupRole, GroupStatus, Account, EnrollmentStatus, EnrollmentVerification, ExternalInvitation, Group, GroupAccount, EMAIL_DOMAIN
from app.core.exceptions import APIException
from app.schemas.common import APIResponse
from datetime import datetime, timedelta
from app.core.deps import verify_token, return_payload
from app.core.permissions import count_group_leaders, get_group_members
from app.schemas.admin import (
    ExtendExternalRequest,
    ExternalInviteRequest,
    RejectEnrollmentRequest,
    UnconfirmGroupRequest,
    UnsuspendRequest,
)
from app.api.services.enrollment import (
    DELETE_REASON_DELETED,
    DELETE_REASON_SUSPENDED,
    ROC_OFFSET,
    SUSPENDED_REASONS,
    now_taipei,
    serialize_enrollment,
    soft_delete_account,
    window_end,
)
from app.api.services.enrollment_files import enrollment_file_path, remove_enrollment_files
from app.api.services.email import send_external_invitation_email
from app.api.services.group_leaders import leaders_by_group
from app.api.services.external_accounts import (
    INVITE_LINK_DAYS,
    account_extra,
    extend_valid_until,
    is_external,
    is_external_expired,
    new_nonce,
    normalize_external_email,
    now_utc,
    serialize_invitation,
)
from app.api.services.enrollment import DISABLED_REASONS, TAIPEI
from app.core.config import get_settings
from app.core.jwt import create_invite_token
import logging

logger = logging.getLogger(__name__)
import re

router = APIRouter()

def require_admin(request: Request, db: Session) -> Account:
    verify_token(request)
    admin_id = return_payload(request)["user_id"]
    admin = db.query(Account).filter(Account.user_id == admin_id, Account.is_delete == False).first()
    if admin is None:
        raise APIException(404, "10001", "user not found")
    if admin.role != Role.ADMIN:
        raise APIException(400, "10008", "permission denied")
    return admin


def pending_enrollments(db: Session) -> dict:
    """每位使用者這一期最新一筆審核中的在學證明"""
    rows = db.query(EnrollmentVerification).join(
        Account, Account.user_id == EnrollmentVerification.user_id
    ).filter(
        EnrollmentVerification.status == EnrollmentStatus.PENDING,
        EnrollmentVerification.is_delete == False,
        EnrollmentVerification.due_year == Account.verify_due_year,
        Account.is_delete == False,
    ).order_by(EnrollmentVerification.create_time.asc()).all()
    latest = {}
    for row in rows:
        latest[row.user_id] = row
    return latest


def pending_verification(db: Session, verification_id: str) -> EnrollmentVerification:
    verification = db.query(EnrollmentVerification).filter(
        EnrollmentVerification.verification_id == verification_id,
        EnrollmentVerification.status == EnrollmentStatus.PENDING,
        EnrollmentVerification.is_delete == False,
    ).first()
    if verification is None:
        raise APIException(404, "10034", "verification not found or already reviewed")
    return verification


@router.get("/enrollment_proof/{VerificationId}")
def download_enrollment_proof(request: Request, VerificationId: str, db: Session = Depends(get_db)):
    require_admin(request, db)
    verification = db.query(EnrollmentVerification).filter(
        EnrollmentVerification.verification_id == VerificationId,
        EnrollmentVerification.is_delete == False,
    ).first()
    if verification is None:
        raise APIException(404, "10034", "verification not found")
    path = enrollment_file_path(verification.stored_name)
    if not path.is_file():
        raise APIException(404, "10034", "verification not found")
    # inline：瀏覽器可以直接預覽 PDF 與圖片
    return FileResponse(
        path,
        media_type=verification.content_type,
        filename=verification.original_name,
        content_disposition_type="inline",
    )


@router.post("/approve_enrollment/{VerificationId}", response_model=APIResponse, response_model_exclude_none=True)
def approve_enrollment(request: Request, VerificationId: str, db: Session = Depends(get_db)) -> dict:
    admin = require_admin(request, db)
    verification = pending_verification(db, VerificationId)
    user = db.query(Account).filter(Account.user_id == verification.user_id, Account.is_delete == False).first()
    if user is None:
        raise APIException(404, "10001", "user not found")
    # 只審這一期的證明；通過就延長一年，下次驗證年 + 1
    if user.verify_due_year != verification.due_year:
        raise APIException(404, "10034", "verification not found or already reviewed")
    verification.status = EnrollmentStatus.APPROVED
    verification.reviewed_by = admin.user_id
    verification.reviewed_at = datetime.now().astimezone()
    user.verify_due_year = verification.due_year + 1
    db.commit()

    return APIResponse(
        status_code="00000",
        message="success",
        response_datetime=datetime.now(),
    )


@router.post("/reject_enrollment/{VerificationId}", response_model=APIResponse, response_model_exclude_none=True)
def reject_enrollment(request: Request, VerificationId: str, data: RejectEnrollmentRequest, db: Session = Depends(get_db)) -> dict:
    admin = require_admin(request, db)
    verification = pending_verification(db, VerificationId)
    verification.status = EnrollmentStatus.REJECTED
    verification.reason = data.reason
    verification.reviewed_by = admin.user_id
    verification.reviewed_at = datetime.now().astimezone()
    db.commit()

    return APIResponse(
        status_code="00000",
        message="success",
        response_datetime=datetime.now(),
    )


@router.post("/confirm_group/{GroupId}", response_model=APIResponse, response_model_exclude_none=True)
def confirm_group(request: Request, GroupId: str, db: Session = Depends(get_db)) -> dict:
    verify_token(request)
    payload = return_payload(request)
    admin_id = payload["user_id"]
    admin = db.query(Account).filter(Account.user_id == admin_id, Account.is_delete == False).first()
    if admin is None:
        raise APIException(404, "10001", "user not found")
    if admin.role != Role.ADMIN:
        raise APIException(400, "10008", "permission denied")
    group = db.query(Group).filter(Group.group_id == GroupId, Group.status == GroupStatus.IN_PROGRESS, Group.is_delete == False).first()
    if group is None:
        raise APIException(404, "10013", "group not found")
    # 申請人在 add_group 時就已經是組長，這裡只要改狀態
    if count_group_leaders(db, group.group_id) == 0:
        raise APIException(400, "10023", "group has no applicant")
    group.status = GroupStatus.VERIFIED
    db.commit()

    return APIResponse(
        status_code="00000",
        message="success",
        response_datetime=datetime.now(),
    )


@router.post("/unconfirm_group/{GroupId}", response_model=APIResponse, response_model_exclude_none=True)
def unconfirm_group(request: Request, GroupId: str, data: UnconfirmGroupRequest, db: Session = Depends(get_db)) -> dict:
    verify_token(request)
    payload = return_payload(request)
    admin_id = payload["user_id"]
    admin = db.query(Account).filter(Account.user_id == admin_id, Account.is_delete == False).first()
    if admin is None:
        raise APIException(404, "10001", "user not found")
    if admin.role != Role.ADMIN:
        raise APIException(400, "10008", "permission denied")
    group = db.query(Group).filter(Group.group_id == GroupId, Group.status == GroupStatus.IN_PROGRESS, Group.is_delete == False).first()
    if group is None:
        raise APIException(404, "10013", "group not found")
    group.status = GroupStatus.UNVERIFIED
    group.reason = data.reason
    db.commit()

    return APIResponse(
        status_code="00000",
        message="success",
        response_datetime=datetime.now(),
    )


USER_STATUS_ACTIVE = "active"
USER_STATUS_SUSPENDED = "suspended"


def serialize_admin_user(user: Account, status: str = USER_STATUS_ACTIVE) -> dict:
    """所有使用者列表的一列：姓名、編號、單位、email、狀態"""
    return {
        "user_id": user.user_id,
        "campus_id": user.campus_id,
        "name": user.name,
        # 政大帳號只存前綴，補上網域
        "email": user.email if "@" in user.email else user.email + EMAIL_DOMAIN,
        "account_type": user.account_type,
        "organization": user.organization,
        "valid_until": user.valid_until,
        "status": status,
        # 停權原因：suspended 管理員停權；enrollment_expired 在學驗證逾期；external_expired 使用期限到期
        "suspend_reason": user.delete_reason if status == USER_STATUS_SUSPENDED else None,
    }


@router.get("/all_user", response_model=APIResponse, response_model_exclude_none=True)
def show_all_user(request: Request, db: Session = Depends(get_db)) -> dict:
    require_admin(request, db)
    all_user = db.query(Account).filter(Account.is_delete == False).all()
    admin = []
    db_editor = []
    normal_user = []
    for user in all_user:
        if user.role == Role.ADMIN:
            admin.append(user)
        elif user.role == Role.DB_EDITOR:
            db_editor.append(user)
        elif user.role == Role.NORMAL:
            normal_user.append(user)
    # 停權（手動或期限到期）的帳號是軟刪除，另外查，放回原本角色的清單
    suspended = db.query(Account).filter(
        Account.is_delete == True,
        Account.delete_reason.in_(SUSPENDED_REASONS),
    ).all()
    suspended_by_role = {role: [] for role in Role}
    for user in suspended:
        suspended_by_role[user.role].append(serialize_admin_user(user, USER_STATUS_SUSPENDED))

    return APIResponse(
        status_code="00000",
        message="success",
        response_datetime=datetime.now(),
        admin=[serialize_admin_user(a) for a in admin] + suspended_by_role[Role.ADMIN],
        db_editor=[serialize_admin_user(de) for de in db_editor] + suspended_by_role[Role.DB_EDITOR],
        normal_user=[serialize_admin_user(nu) for nu in normal_user] + suspended_by_role[Role.NORMAL],
    )


@router.get("/pending_enrollments", response_model=APIResponse, response_model_exclude_none=True)
def show_pending_enrollments(request: Request, db: Session = Depends(get_db)) -> dict:
    """在學驗證：等待審核的在學證明，最早上傳的排前面"""
    require_admin(request, db)
    pending = pending_enrollments(db)
    users = db.query(Account).filter(Account.user_id.in_(pending.keys()), Account.is_delete == False).all() if pending else []
    rows = [
        {**serialize_admin_user(user), "submitted_at": pending[user.user_id].create_time}
        for user in users
    ]
    rows.sort(key=lambda row: row["submitted_at"])

    return APIResponse(
        status_code="00000",
        message="success",
        response_datetime=datetime.now(),
        users=rows,
    )


@router.get("/one_user/{UserId}", response_model=APIResponse, response_model_exclude_none=True)
def show_one_user(request: Request, UserId: str, db: Session = Depends(get_db)) -> dict:
    verify_token(request)
    payload = return_payload(request)
    admin_id = payload["user_id"]
    admin = db.query(Account).filter(Account.user_id == admin_id, Account.is_delete == False).first()
    if admin is None:
        raise APIException(404, "10001", "user not found")
    if admin.role != Role.ADMIN:
        raise APIException(400, "10008", "permission denied")
    user = db.query(Account).filter(Account.user_id == UserId, Account.is_delete == False).first()
    if user is None:
        raise APIException(404, "10001", "user not found")

    return APIResponse(
        status_code="00000",
        message="success",
        response_datetime=datetime.now(),
        user_id=user.user_id,
        campus_id=user.campus_id,
        name=user.name,
        email=user.email,
        role=user.role.value,
        enrollment=serialize_enrollment(db, user),
        **account_extra(user),
    )


@router.get("/all_groups", response_model=APIResponse, response_model_exclude_none=True)
def show_all_groups(request: Request, db: Session = Depends(get_db)) -> dict:
    verify_token(request)
    payload = return_payload(request)
    admin_id = payload["user_id"]
    admin = db.query(Account).filter(Account.user_id == admin_id, Account.is_delete == False).first()
    if admin is None:
        raise APIException(404, "10001", "user not found")
    if admin.role != Role.ADMIN:
        raise APIException(400, "10008", "permission denied")    
    # 一次載入建立者，避免每個群組各查一次
    all_groups = db.query(Group).options(selectinload(Group.creator)).filter(Group.is_delete == False).all()
    # 列表要顯示組長、也要能用組長名稱搜尋；一次查完，不用每個群組各查一次
    leaders = leaders_by_group(db, [group.group_id for group in all_groups])
    agree_groups = []
    in_progress_groups = []
    disagree_groups = []
    for group in all_groups:
        if group.status == GroupStatus.VERIFIED:
            agree_groups.append(group)
        elif group.status == GroupStatus.IN_PROGRESS:
            in_progress_groups.append(group)
        elif group.status == GroupStatus.UNVERIFIED:
            disagree_groups.append(group)

    def creator_of(group: Group) -> dict | None:
        creator = group.creator
        if creator is None:
            return None
        return {"user_id": creator.user_id, "campus_id": creator.campus_id, "name": creator.name}

    return APIResponse(
        status_code="00000",
        message="success",
        response_datetime=datetime.now(),
        agree_groups=[
            {
                "group_id": ag.group_id,
                "title": ag.title,
                "desc": ag.desc,
                "begin": ag.begin,
                "end": ag.end,
                "leaders": leaders.get(ag.group_id, []),
                "creator": creator_of(ag)
            }
            for ag in agree_groups
        ],
        in_progress_groups=[
            {
                "group_id": ipg.group_id,
                "title": ipg.title,
                "desc": ipg.desc,
                "begin": ipg.begin,
                "end": ipg.end,
                "leaders": leaders.get(ipg.group_id, []),
                "creator": creator_of(ipg)
            }
            for ipg in in_progress_groups
        ],
        disagree_groups=[
            {
                "group_id": dg.group_id,
                "title": dg.title,
                "desc": dg.desc,
                "begin": dg.begin,
                "end": dg.end,
                "leaders": leaders.get(dg.group_id, []),
                "reason": dg.reason,
                "creator": creator_of(dg)
            }
            for dg in disagree_groups
        ],
    )


@router.get("/one_group/{GroupId}", response_model=APIResponse, response_model_exclude_none=True)
def show_one_group(request: Request, GroupId: str, db: Session = Depends(get_db)) -> dict:
    verify_token(request)
    payload = return_payload(request)
    admin_id = payload["user_id"]
    admin = db.query(Account).filter(Account.user_id == admin_id, Account.is_delete == False).first()
    if admin is None:
        raise APIException(404, "10001", "user not found")
    if admin.role != Role.ADMIN:
        raise APIException(400, "10008", "permission denied")
    # 管理員可以看任何狀態的群組
    group = db.query(Group).filter(Group.group_id == GroupId, Group.is_delete == False).first()
    if group is None:
        raise APIException(404, "10013", "group not found")
    group_leaders, group_members = get_group_members(db, GroupId)

    return APIResponse(
        status_code="00000",
        message="success",
        response_datetime=datetime.now(),
        group_id=group.group_id,
        title=group.title,
        desc=group.desc,
        begin=group.begin,
        end=group.end,
        status=group.status.value,
        reason=group.reason,
        group_leaders=group_leaders,
        group_members=group_members,
    )


@router.post("/add_db_editor/{UserId}", response_model=APIResponse, response_model_exclude_none=True)
def add_db_editor(request: Request, UserId: str, db: Session = Depends(get_db)) -> dict:
    verify_token(request)
    payload = return_payload(request)
    admin_id = payload["user_id"]
    admin = db.query(Account).filter(Account.user_id == admin_id, Account.is_delete == False).first()
    if admin is None:
        raise APIException(404, "10001", "user not found")
    if admin.role != Role.ADMIN:
        raise APIException(400, "10008", "permission denied")
    user = db.query(Account).filter(Account.user_id == UserId, Account.role == Role.NORMAL, Account.is_delete == False).first()
    if user is None:
        raise APIException(404, "10001", "user not found")
    user.role = Role.DB_EDITOR
    db.commit()

    return APIResponse(
        status_code="00000",
        message="success",
        response_datetime=datetime.now(),
    )


@router.post("/remove_db_editor/{UserId}", response_model=APIResponse, response_model_exclude_none=True)
def remove_db_editor(request: Request, UserId: str, db: Session = Depends(get_db)) -> dict:
    verify_token(request)
    payload = return_payload(request)
    admin_id = payload["user_id"]
    admin = db.query(Account).filter(Account.user_id == admin_id, Account.is_delete == False).first()
    if admin is None:
        raise APIException(404, "10001", "user not found")
    if admin.role != Role.ADMIN:
        raise APIException(400, "10008", "permission denied")
    user = db.query(Account).filter(Account.user_id == UserId, Account.role == Role.DB_EDITOR, Account.is_delete == False).first()
    if user is None:
        raise APIException(404, "10001", "user not found")
    user.role = Role.NORMAL
    db.commit()

    return APIResponse(
        status_code="00000",
        message="success",
        response_datetime=datetime.now(),
    )


@router.post("/add_admin/{UserId}", response_model=APIResponse, response_model_exclude_none=True)
def add_admin(request: Request, UserId: str, db: Session = Depends(get_db)) -> dict:
    verify_token(request)
    payload = return_payload(request)
    admin_id = payload["user_id"]
    admin = db.query(Account).filter(Account.user_id == admin_id, Account.is_delete == False).first()
    if admin is None:
        raise APIException(404, "10001", "user not found")
    if admin.role != Role.ADMIN:
        raise APIException(400, "10008", "permission denied")
    user = db.query(Account).filter(Account.user_id == UserId, 
                                    or_(Account.role == Role.NORMAL, Account.role == Role.DB_EDITOR), Account.is_delete == False).first()
    if user is None:
        raise APIException(404, "10001", "user not found")
    user.role = Role.ADMIN
    db.commit()

    return APIResponse(
        status_code="00000",
        message="success",
        response_datetime=datetime.now(),
    )


@router.post("/remove_admin/{UserId}", response_model=APIResponse, response_model_exclude_none=True)
def remove_admin(request: Request, UserId: str, db: Session = Depends(get_db)) -> dict:
    verify_token(request)
    payload = return_payload(request)
    admin_id = payload["user_id"]
    admin = db.query(Account).filter(Account.user_id == admin_id, Account.is_delete == False).first()
    if admin is None:
        raise APIException(404, "10001", "user not found")
    if admin.role != Role.ADMIN:
        raise APIException(400, "10008", "permission denied")
    # 不能移除自己，確保系統至少保留一位管理員
    if UserId == admin_id:
        raise APIException(400, "10015", "can't change own permissions")
    user = db.query(Account).filter(Account.user_id == UserId, Account.role == Role.ADMIN, Account.is_delete == False).first()
    if user is None:
        raise APIException(404, "10001", "user not found")
    user.role = Role.NORMAL
    db.commit()

    return APIResponse(
        status_code="00000",
        message="success",
        response_datetime=datetime.now(),
    )


def _leader_groups(db: Session, user_id: str) -> list[dict]:
    """使用者擔任組長的群組（未刪除），附上每個群組目前的組長人數（只算未停權的帳號），依群組名稱排序"""
    groups = db.query(Group).join(GroupAccount, GroupAccount.group_id == Group.group_id).filter(
        GroupAccount.user_id == user_id,
        GroupAccount.group_role == GroupRole.LEADER,
        GroupAccount.is_delete == False,
        Group.is_delete == False,
    ).order_by(Group.title).all()
    if not groups:
        return []
    counts = dict(
        db.query(GroupAccount.group_id, func.count(GroupAccount.uuid)).join(
            Account, Account.user_id == GroupAccount.user_id
        ).filter(
            GroupAccount.group_id.in_([group.group_id for group in groups]),
            GroupAccount.group_role == GroupRole.LEADER,
            GroupAccount.is_delete == False,
            Account.is_delete == False,
        ).group_by(GroupAccount.group_id).all()
    )
    return [
        {
            "group_id": group.group_id,
            "title": group.title,
            "leader_count": counts.get(group.group_id, 0),
            "is_only_leader": counts.get(group.group_id, 0) <= 1,
        }
        for group in groups
    ]


@router.get("/user_leader_groups/{UserId}", response_model=APIResponse, response_model_exclude_none=True)
def show_user_leader_groups(request: Request, UserId: str, db: Session = Depends(get_db)) -> dict:
    """停權、刪除前確認：使用者是哪些群組的組長、是否為唯一的組長"""
    require_admin(request, db)
    user = db.query(Account).filter(Account.user_id == UserId, Account.is_delete == False).first()
    if user is None:
        raise APIException(404, "10001", "user not found")

    return APIResponse(
        status_code="00000",
        message="success",
        response_datetime=datetime.now(),
        leader_groups=_leader_groups(db, UserId),
    )


@router.post("/suspend_user/{UserId}", response_model=APIResponse, response_model_exclude_none=True)
def suspend_user(request: Request, UserId: str, db: Session = Depends(get_db)) -> dict:
    """停權：帳號軟刪除並退出所有群組；之後不能用相同的學號（email 前綴）登入或重新註冊。
    是某個群組唯一的組長時不能停權，要先由管理員調整該群組的組長"""
    admin = require_admin(request, db)
    if UserId == admin.user_id:
        raise APIException(400, "10015", "can't change own permissions")
    user = db.query(Account).filter(Account.user_id == UserId, Account.is_delete == False).first()
    if user is None:
        raise APIException(404, "10001", "user not found")
    # 只能停權一般使用者；管理員、資料庫編輯者要先移除權限
    if user.role != Role.NORMAL:
        raise APIException(400, "10036", "demote before suspending")
    if any(group["is_only_leader"] for group in _leader_groups(db, UserId)):
        raise APIException(400, "10046", "only leader of a group")
    soft_delete_account(db, user, DELETE_REASON_SUSPENDED)
    db.commit()

    return APIResponse(
        status_code="00000",
        message="success",
        response_datetime=datetime.now(),
    )


@router.post("/unsuspend_user/{UserId}", response_model=APIResponse, response_model_exclude_none=True)
def unsuspend_user(request: Request, UserId: str, data: UnsuspendRequest, db: Session = Depends(get_db)) -> dict:
    """解除停權（手動或期限到期）：帳號恢復，可以再登入；停權時退出的群組不會自動加回。
    校外帳號已過使用期限要一併延長；學生在學驗證已逾期就改成下一年 9 月再驗證"""
    require_admin(request, db)
    user = db.query(Account).filter(
        Account.user_id == UserId,
        Account.is_delete == True,
        Account.delete_reason.in_(SUSPENDED_REASONS),
    ).first()
    if user is None:
        raise APIException(404, "10001", "user not found")
    # 同一個 email 已經有使用中的帳號（例如停權後被刪除再重新註冊）就不能恢復
    if db.query(Account).filter(Account.email == user.email, Account.is_delete == False).first() is not None:
        raise APIException(400, "10006", "register duplicate")
    if is_external_expired(user):
        if data.years is None:
            raise APIException(400, "10045", "years required for expired external account")
        extend_valid_until(user, data.years)
    now = now_taipei()
    if user.verify_due_year is not None and now >= window_end(user.verify_due_year):
        user.verify_due_year = now.year - ROC_OFFSET + 1
    user.is_delete = False
    user.delete_reason = None
    db.commit()

    return APIResponse(
        status_code="00000",
        message="success",
        response_datetime=datetime.now(),
    )


DELETED_USER_NAME = "已刪除的使用者"


def anonymize_account(db: Session, user: Account) -> list[str]:
    """刪除後去識別化：清掉姓名、編號、email、所屬單位與在學證明。不 commit，由呼叫端決定。
    回傳要刪除的在學證明檔名，等 commit 成功後再刪檔案，避免 rollback 後資料還在、檔案卻不見"""
    user.name = DELETED_USER_NAME
    user.campus_id = None
    # email 不能是 null；用含 # 的值，不會跟任何真實帳號重複，也不能用來登入
    user.email = f"deleted#{user.user_id}"
    user.organization = None
    # 校外人士的邀請紀錄也存著 email 和所屬單位
    db.query(ExternalInvitation).filter(ExternalInvitation.accepted_user_id == user.user_id).update(
        {ExternalInvitation.email: user.email, ExternalInvitation.organization: ""},
        synchronize_session=False,
    )
    # 在學證明（含已作廢的）全部作廢，原始檔名可能含姓名或學號，一併清掉
    verifications = db.query(EnrollmentVerification).filter(EnrollmentVerification.user_id == user.user_id).all()
    for verification in verifications:
        verification.is_delete = True
        verification.original_name = ""
    user.verify_due_year = None
    return [verification.stored_name for verification in verifications]


@router.delete("/delete_user/{UserId}", response_model=APIResponse, response_model_exclude_none=True)
def delete_user(request: Request, UserId: str, db: Session = Depends(get_db)) -> dict:
    """刪除：帳號軟刪除、退出所有群組、去識別化並刪除在學證明檔案；跟停權不同，之後可以用相同的 email 重新註冊。
    跟停權一樣，是某個群組唯一的組長時不能刪除，要先由管理員調整該群組的組長"""
    admin = require_admin(request, db)
    if UserId == admin.user_id:
        raise APIException(400, "10015", "can't change own permissions")
    user = db.query(Account).filter(Account.user_id == UserId, Account.is_delete == False).first()
    if user is None:
        raise APIException(404, "10001", "user not found")
    # 跟停權一樣，管理員、資料庫編輯者要先移除權限
    if user.role != Role.NORMAL:
        raise APIException(400, "10036", "demote before deleting")
    if any(group["is_only_leader"] for group in _leader_groups(db, UserId)):
        raise APIException(400, "10046", "only leader of a group")
    soft_delete_account(db, user, DELETE_REASON_DELETED)
    enrollment_files = anonymize_account(db, user)
    db.commit()
    remove_enrollment_files(enrollment_files)

    return APIResponse(
        status_code="00000",
        message="success",
        response_datetime=datetime.now(),
    )


@router.get("/search_user", response_model=APIResponse, response_model_exclude_none=True)
def group_search_user(request: Request, Search: str, db: Session = Depends(get_db)) -> dict:
    verify_token(request)
    payload = return_payload(request)
    admin_id = payload["user_id"]
    admin = db.query(Account).filter(Account.user_id == admin_id, Account.is_delete == False).first()
    if admin is None:
        raise APIException(404, "10001", "user not found")
    if admin.role != Role.ADMIN:
        raise APIException(400, "10008", "permission denied")
    users = db.query(Account).filter(or_(Account.campus_id.ilike(f"%{Search}%"), Account.name.ilike(f"%{Search}%")), Account.is_delete == False).all()

    return APIResponse(
        status_code="00000",
        message="success",
        response_datetime=datetime.now(),
        users=[
            {
                "user_id": user.user_id,
                "campus_id": user.campus_id,
                "name": user.name
            }
            for user in users
        ],
    )


def active_invitation(db: Session, invitation_id: str) -> ExternalInvitation:
    invitation = db.query(ExternalInvitation).filter(
        ExternalInvitation.invitation_id == invitation_id,
        ExternalInvitation.is_delete == False,
        ExternalInvitation.accepted_at.is_(None),
    ).first()
    if invitation is None:
        raise APIException(404, "10041", "invitation not found")
    return invitation


def send_invitation(db: Session, invitation: ExternalInvitation) -> None:
    """產生新的連結（7 天）並寄信；寄信失敗就整筆不寫入"""
    invitation.token_nonce = new_nonce()
    invitation.expires_at = now_utc() + timedelta(days=INVITE_LINK_DAYS)
    db.flush()
    token = create_invite_token(invitation.invitation_id, invitation.token_nonce, invitation.expires_at)
    link = f"{get_settings().frontend_base_url.rstrip('/')}/auth/accept-invite?token={token}"
    expires_text = invitation.expires_at.astimezone(TAIPEI).strftime("%Y/%m/%d %H:%M")
    try:
        send_external_invitation_email(
            recipient_email=invitation.email,
            link=link,
            organization=invitation.organization,
            valid_years=invitation.valid_years,
            expires_text=expires_text,
        )
    except Exception:
        db.rollback()
        logger.exception("校外邀請信寄送失敗：%s", invitation.email)
        raise APIException(500, "10028", "failed to send invitation email")
    db.commit()


@router.post("/external_invitations", response_model=APIResponse, response_model_exclude_none=True)
def invite_external(request: Request, data: ExternalInviteRequest, db: Session = Depends(get_db)) -> dict:
    """邀請校外人士：寄出 7 天有效的設定密碼連結；對方完成設定才建立帳號"""
    admin = require_admin(request, db)
    email = normalize_external_email(data.email)
    if db.query(Account).filter(Account.email == email, Account.is_delete == False).first() is not None:
        raise APIException(400, "10006", "register duplicate")
    # 被停權的 email 不能再邀請
    if db.query(Account).filter(
        Account.email == email, Account.is_delete == True, Account.delete_reason.in_(DISABLED_REASONS)
    ).first() is not None:
        raise APIException(403, "10035", "account suspended")
    # 同一個 email 已經在邀請中，新的取代舊的（舊連結失效）
    db.query(ExternalInvitation).filter(
        ExternalInvitation.email == email,
        ExternalInvitation.is_delete == False,
        ExternalInvitation.accepted_at.is_(None),
    ).update({ExternalInvitation.is_delete: True}, synchronize_session=False)
    invitation = ExternalInvitation(
        email=email,
        organization=data.organization,
        valid_years=data.valid_years,
        invited_by=admin.user_id,
        token_nonce=new_nonce(),
        expires_at=now_utc(),
        # 用程式時間：資料庫的 now() 在同一交易內相同，排不出先後
        create_time=now_utc(),
    )
    db.add(invitation)
    send_invitation(db, invitation)

    return APIResponse(
        status_code="00000",
        message="success",
        response_datetime=datetime.now(),
        invitation=serialize_invitation(invitation),
    )


@router.get("/external_invitations", response_model=APIResponse, response_model_exclude_none=True)
def list_external_invitations(request: Request, db: Session = Depends(get_db)) -> dict:
    """還沒完成設定的邀請（含連結已過期的），最新的在前"""
    require_admin(request, db)
    invitations = db.query(ExternalInvitation).filter(
        ExternalInvitation.is_delete == False,
        ExternalInvitation.accepted_at.is_(None),
    ).order_by(ExternalInvitation.create_time.desc()).all()
    now = now_utc()
    return APIResponse(
        status_code="00000",
        message="success",
        response_datetime=datetime.now(),
        invitations=[serialize_invitation(invitation, now) for invitation in invitations],
    )


@router.post("/external_invitations/{InvitationId}/resend", response_model=APIResponse, response_model_exclude_none=True)
def resend_external_invitation(request: Request, InvitationId: str, db: Session = Depends(get_db)) -> dict:
    """重寄：舊連結失效，新連結重新計算 7 天"""
    require_admin(request, db)
    invitation = active_invitation(db, InvitationId)
    send_invitation(db, invitation)

    return APIResponse(
        status_code="00000",
        message="success",
        response_datetime=datetime.now(),
        invitation=serialize_invitation(invitation),
    )


@router.delete("/external_invitations/{InvitationId}", response_model=APIResponse, response_model_exclude_none=True)
def cancel_external_invitation(request: Request, InvitationId: str, db: Session = Depends(get_db)) -> dict:
    """取消邀請：連結立即失效"""
    require_admin(request, db)
    invitation = active_invitation(db, InvitationId)
    invitation.is_delete = True
    db.commit()

    return APIResponse(
        status_code="00000",
        message="success",
        response_datetime=datetime.now(),
    )


@router.post("/extend_external/{UserId}", response_model=APIResponse, response_model_exclude_none=True)
def extend_external(request: Request, UserId: str, data: ExtendExternalRequest, db: Session = Depends(get_db)) -> dict:
    """延長校外帳號：還沒到期從原到期日往後加，已到期從今天起算"""
    require_admin(request, db)
    user = db.query(Account).filter(Account.user_id == UserId, Account.is_delete == False).first()
    if user is None:
        raise APIException(404, "10001", "user not found")
    if not is_external(user):
        raise APIException(400, "10042", "not an external account")
    extend_valid_until(user, data.years)
    db.commit()

    return APIResponse(
        status_code="00000",
        message="success",
        response_datetime=datetime.now(),
        valid_until=user.valid_until,
    )

