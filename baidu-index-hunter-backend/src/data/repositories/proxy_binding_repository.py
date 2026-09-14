"""
账号代理绑定仓储（设计文档 §8.1）
"""
from typing import Dict, List, Optional
from sqlmodel import select, col, delete

from src.data.database import session_scope
from src.data.models.account_proxy_binding import AccountProxyBindingModel
from src.data.repositories.base_repository import BaseRepository


class ProxyBindingRepository(BaseRepository[AccountProxyBindingModel]):
    def __init__(self):
        super().__init__(AccountProxyBindingModel)

    def get_by_account(self, account_id: str) -> Optional[AccountProxyBindingModel]:
        """获取单个账号的绑定"""
        with session_scope() as session:
            statement = select(AccountProxyBindingModel).where(
                AccountProxyBindingModel.account_id == account_id)
            return session.exec(statement).first()

    def get_by_accounts(self, account_ids: List[str]) -> Dict[str, AccountProxyBindingModel]:
        """批量获取绑定（列表页必须使用，禁止逐账号 N+1 查询，设计文档 §8.1）"""
        if not account_ids:
            return {}
        with session_scope() as session:
            statement = select(AccountProxyBindingModel).where(
                col(AccountProxyBindingModel.account_id).in_(account_ids))
            rows = session.exec(statement).all()
            return {r.account_id: AccountProxyBindingModel.model_validate(r) for r in rows}

    def upsert(self, account_id: str, proxy_url: str) -> AccountProxyBindingModel:
        """新增或覆盖绑定；account_id 唯一键在数据库层兜底"""
        with session_scope() as session:
            existing = session.exec(select(AccountProxyBindingModel).where(
                AccountProxyBindingModel.account_id == account_id)).first()
            if existing:
                existing.proxy_url = proxy_url
                model = existing
            else:
                model = AccountProxyBindingModel(account_id=account_id, proxy_url=proxy_url)
                session.add(model)
            session.commit()
            session.refresh(model)
            return AccountProxyBindingModel.model_validate(model)

    def delete(self, account_id: str) -> int:
        """删除绑定，返回删除行数（0 表示本就未绑定，接口幂等）"""
        with session_scope() as session:
            result = session.exec(delete(AccountProxyBindingModel).where(
                AccountProxyBindingModel.account_id == account_id))
            session.commit()
            return result.rowcount

    def get_account_ids_by_proxy(self, proxy_url: str) -> List[str]:
        """查询仍引用该代理地址的全部账号（解除绑定时判断是否清除共享健康状态，设计文档 §13.3/§16）"""
        with session_scope() as session:
            statement = select(AccountProxyBindingModel.account_id).where(
                AccountProxyBindingModel.proxy_url == proxy_url)
            return list(session.exec(statement).all())


# 全局单例
proxy_binding_repo = ProxyBindingRepository()
