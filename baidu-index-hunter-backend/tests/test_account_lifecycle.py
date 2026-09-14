"""账号生命周期测试：删除/改名同步迁移绑定（设计文档 §8.4/§19-9/10）"""
import sys, os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import unittest
from contextlib import contextmanager
from unittest.mock import patch

from sqlmodel import SQLModel, Session
from sqlalchemy import create_engine

from src.data.models.cookie import CookieModel
from src.data.models.account_proxy_binding import AccountProxyBindingModel
import src.data.repositories.account_lifecycle_repository as lifecycle_mod
from src.data.repositories.cookie_repository import CookieRepository
from src.data.repositories.proxy_binding_repository import ProxyBindingRepository


def make_engine():
    engine = create_engine('sqlite:///:memory:')
    SQLModel.metadata.create_all(engine, tables=[
        CookieModel.__table__, AccountProxyBindingModel.__table__])

    @contextmanager
    def fake_scope():
        with Session(engine) as session:
            yield session

    # 三个仓储共用同一个内存库，验证跨表一致性
    import src.data.repositories.cookie_repository as cookie_repo_mod
    import src.data.repositories.proxy_binding_repository as binding_repo_mod
    lifecycle_mod.session_scope = fake_scope
    cookie_repo_mod.session_scope = fake_scope
    binding_repo_mod.session_scope = fake_scope
    return engine


class TestAccountLifecycle(unittest.TestCase):
    def setUp(self):
        # 保存原始 session_scope，tearDown 中恢复，避免污染同进程内其他测试用例
        import src.data.repositories.cookie_repository as cookie_repo_mod
        import src.data.repositories.proxy_binding_repository as binding_repo_mod
        self._scope_mods = (lifecycle_mod, cookie_repo_mod, binding_repo_mod)
        self._orig_scopes = tuple(m.session_scope for m in self._scope_mods)
        self.engine = make_engine()
        self.lifecycle = lifecycle_mod.AccountLifecycleRepository()
        self.cookies = CookieRepository()
        self.bindings = ProxyBindingRepository()
        with Session(self.engine) as s:
            s.add(CookieModel(account_id='acc1', cookie_name='BAIDUID', cookie_value='v'))
            s.commit()
        self.bindings.upsert('acc1', 'http://1.2.3.4:8080')

    def tearDown(self):
        for mod, orig in zip(self._scope_mods, self._orig_scopes):
            mod.session_scope = orig

    def test_delete_account_removes_cookies_and_binding(self):
        deleted = self.lifecycle.delete_account('acc1')
        self.assertEqual(deleted, 1)
        self.assertEqual(self.cookies.get_cookies_by_account_id('acc1'), [])
        self.assertIsNone(self.bindings.get_by_account('acc1'))

    def test_delete_unknown_account_returns_zero(self):
        self.assertEqual(self.lifecycle.delete_account('ghost'), 0)

    def test_rename_account_migrates_binding(self):
        updated = self.lifecycle.rename_account('acc1', 'acc2')
        self.assertEqual(updated, 1)
        self.assertIsNone(self.bindings.get_by_account('acc1'))
        self.assertEqual(self.bindings.get_by_account('acc2').proxy_url, 'http://1.2.3.4:8080')
        self.assertEqual(len(self.cookies.get_cookies_by_account_id('acc2')), 1)

    def test_rename_without_binding_still_works(self):
        self.bindings.delete('acc1')
        self.assertEqual(self.lifecycle.rename_account('acc1', 'acc2'), 1)

    def test_rename_conflict_rolls_back_and_raises(self):
        # 目标账号已有绑定时：唯一键冲突 → 事务回滚并抛异常（设计文档 §8.4）
        self.bindings.upsert('acc2', 'http://5.6.7.8:8080')
        with self.assertRaises(Exception):
            self.lifecycle.rename_account('acc1', 'acc2')
        # 回滚后原绑定保持不变
        self.assertEqual(self.bindings.get_by_account('acc1').proxy_url, 'http://1.2.3.4:8080')
        self.assertEqual(self.bindings.get_by_account('acc2').proxy_url, 'http://5.6.7.8:8080')


class TestServiceWiring(unittest.TestCase):
    def test_delete_service_invalidates_proxy_cache_after_commit(self):
        """事务提交后同步内存缓存（设计文档 §8.4）"""
        from src.services.cookie_service import cookie_service
        from src.services.account_proxy_manager import account_proxy_manager
        # Redis 计数回写依赖真实 MySQL（测试环境不可用），按既有模式补丁仓储方法
        with patch.object(lifecycle_mod.AccountLifecycleRepository, 'delete_account',
                          return_value=3) as del_mock, \
             patch.object(type(account_proxy_manager), 'invalidate_account') as inv, \
             patch.object(type(cookie_service.repo), 'get_available_account_ids',
                          return_value=[]) as avail:
            cookie_service.delete_by_account_id('acc1')
        del_mock.assert_called_once_with('acc1')
        inv.assert_called_once_with('acc1')


if __name__ == '__main__':
    unittest.main()
