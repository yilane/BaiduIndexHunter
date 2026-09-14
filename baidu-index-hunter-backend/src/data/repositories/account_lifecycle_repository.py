"""
账号生命周期仓储：Cookie 与代理绑定的跨表一致操作（设计文档 §8.4）
事务提交后，调用方负责同步 Redis Cookie 数据与代理内存缓存。
"""
from sqlalchemy import update, delete as sa_delete

from src.data.database import session_scope
from src.data.models.cookie import CookieModel
from src.data.models.account_proxy_binding import AccountProxyBindingModel


class AccountLifecycleRepository:
    def delete_account(self, account_id: str) -> int:
        """同一事务删除该账号的 Cookie 与代理绑定，返回删除的 Cookie 行数"""
        with session_scope() as session:
            deleted = session.exec(sa_delete(CookieModel).where(
                CookieModel.account_id == account_id))
            session.exec(sa_delete(AccountProxyBindingModel).where(
                AccountProxyBindingModel.account_id == account_id))
            session.commit()
            return deleted.rowcount

    def rename_account(self, old_account_id: str, new_account_id: str) -> int:
        """同一事务更新该账号 Cookie 与绑定的 account_id，返回更新的 Cookie 行数。
        目标账号已存在绑定时唯一键冲突使事务回滚并抛出异常（由上层转为接口错误）。"""
        with session_scope() as session:
            updated = session.exec(update(CookieModel).where(
                CookieModel.account_id == old_account_id).values(account_id=new_account_id))
            session.exec(update(AccountProxyBindingModel).where(
                AccountProxyBindingModel.account_id == old_account_id).values(account_id=new_account_id))
            session.commit()
            return updated.rowcount


# 全局单例
account_lifecycle_repo = AccountLifecycleRepository()
