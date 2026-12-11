from pydantic import BaseModel
from datetime import datetime

class AddGroupRequest(BaseModel):
    title: str
    desc: str
    begin: datetime
    end: datetime