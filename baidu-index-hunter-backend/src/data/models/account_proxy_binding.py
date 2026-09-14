"""
账号代理绑定数据模型（设计文档 §6）
"""
from datetime import datetime
from typing import Optional
from sqlmodel import Field
from src.data.models.base import BaseDataModel


class AccountProxyBindingModel(BaseDataModel, table=True):
    """对应数据库中的 account_proxy_bindings 表（一个账号最多一条绑定）"""
    __tablename__ = "account_proxy_bindings"

    id: Optional[int] = Field(default=None, primary_key=True, description="自增ID")
    account_id: str = Field(..., max_length=50, unique=True, description="账号ID")
    proxy_url: str = Field(..., max_length=1024, description="规范化后的完整代理地址")
    create_time: Optional[datetime] = Field(None, description="创建时间")
    update_time: Optional[datetime] = Field(None, description="更新时间")
