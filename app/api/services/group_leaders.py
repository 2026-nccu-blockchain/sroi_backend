from sqlalchemy.orm import Session

from app.models.model import Account, GroupAccount, GroupRole


def leaders_by_group(db: Session, group_ids: list[str]) -> dict[str, list[dict]]:
    """一次查出多個群組的組長，依加入群組的時間由早到晚排序"""
    if not group_ids:
        return {}
    rows = (
        db.query(GroupAccount.group_id, Account.user_id, Account.campus_id, Account.name)
        .join(Account, Account.user_id == GroupAccount.user_id)
        .filter(
            GroupAccount.group_id.in_(group_ids),
            GroupAccount.group_role == GroupRole.LEADER,
            GroupAccount.is_delete.is_(False),
            Account.is_delete.is_(False),
        )
        # uuid 只是讓同一時間加入的排序固定
        .order_by(GroupAccount.create_time, GroupAccount.uuid)
        .all()
    )
    leaders: dict[str, list[dict]] = {}
    for group_id, user_id, campus_id, name in rows:
        leaders.setdefault(group_id, []).append({"user_id": user_id, "campus_id": campus_id, "name": name})
    return leaders
