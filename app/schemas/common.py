from pydantic import BaseModel
from datetime import datetime
from typing import Optional


# 合法請求的回應格式
class APIResponse(BaseModel):
    status_code: str
    message: Optional[str] = None
    response_datetime: datetime
    # 不加 data 欄位，或直接把要回傳的欄位寫在這層
    # 其他欄位依需求加
    token: Optional[str] = None
    register_token: Optional[str] = None
    reset_token: Optional[str] = None
    user_id: Optional[str] = None
    campus_id: Optional[str] = None
    email: Optional[str] = None
    name: Optional[str] = None
    role: Optional[str] = None
    users: Optional[list] = None
    agree_groups: Optional[list] = None
    in_progress_groups: Optional[list] = None
    disagree_groups: Optional[list] = None
    verified_groups: Optional[list] = None
    unverified_groups: Optional[list] = None
    status: Optional[str] = None
    reason: Optional[str] = None
    group_id: Optional[str] = None
    title: Optional[str] = None
    desc: Optional[str] = None
    begin: Optional[datetime] = None
    end: Optional[datetime] = None
    group_leaders: Optional[list] = None
    group_members: Optional[list] = None
    group_role: Optional[str] = None
    # 停權、刪除前確認：使用者擔任組長的群組
    leader_groups: Optional[list] = None
    admin: Optional[list] = None
    db_editor: Optional[list] = None
    normal_user: Optional[list] = None
    # 校外帳號
    account_type: Optional[str] = None
    organization: Optional[str] = None
    valid_until: Optional[datetime] = None
    invitation: Optional[dict] = None
    invitations: Optional[list] = None
    # 在學驗證
    enrollment: Optional[dict] = None
    enrollment_pending_user: Optional[list] = None
    

# 錯誤回應的格式 
class ErrorResponse(BaseModel):
    status_code: str
    message: str
    response_datetime: datetime