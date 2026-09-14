"""ProxyBindingRepository 单元测试：新增、覆盖、删除、唯一约束语义（设计文档 阶段一）"""
import sys, os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import unittest
from contextlib import contextmanager

from sqlmodel import SQLModel, Session
from sqlalchemy import create_engine

from src.data.models.account_proxy_binding import AccountProxyBindingModel
import src.data.repositories.proxy_binding_repository as repo_mod


def make_repo():
    engine = create_engine('sqlite:///:memory:')
    SQLModel.metadata.create_all(engine, tables=[AccountProxyBindingModel.__table__])

    @contextmanager
    def fake_scope():
        with Session(engine) as session:
            yield session

    # 仓储方法在调用时从模块全局解析 session_scope，直接替换即可
    repo_mod.session_scope = fake_scope
    return repo_mod.ProxyBindingRepository()


class TestProxyBindingRepository(unittest.TestCase):
    def setUp(self):
        # 保存原始 session_scope，tearDown 中恢复，避免污染同进程内其他测试用例
        self._orig_session_scope = repo_mod.session_scope
        self.repo = make_repo()

    def tearDown(self):
        repo_mod.session_scope = self._orig_session_scope

    def test_upsert_then_get(self):
        model = self.repo.upsert('acc1', 'http://1.2.3.4:8080')
        self.assertIsNotNone(model.id)
        # 时间列由数据库 DEFAULT CURRENT_TIMESTAMP 填充，应用侧不得显式插 NULL
        self.assertIsNotNone(model.create_time)
        self.assertIsNotNone(model.update_time)
        row = self.repo.get_by_account('acc1')
        self.assertEqual(row.proxy_url, 'http://1.2.3.4:8080')

    def test_upsert_overwrites_same_account(self):
        self.repo.upsert('acc1', 'http://1.2.3.4:8080')
        self.repo.upsert('acc1', 'socks5h://1.2.3.4:1080')
        row = self.repo.get_by_account('acc1')
        self.assertEqual(row.proxy_url, 'socks5h://1.2.3.4:1080')
        # 覆盖不产生第二行（一账号一绑定）
        bindings = self.repo.get_by_accounts(['acc1'])
        self.assertEqual(list(bindings.keys()), ['acc1'])

    def test_get_by_accounts_batch(self):
        self.repo.upsert('acc1', 'http://1.2.3.4:8080')
        self.repo.upsert('acc2', 'http://5.6.7.8:8080')
        result = self.repo.get_by_accounts(['acc1', 'acc2', 'acc3'])
        self.assertEqual(set(result.keys()), {'acc1', 'acc2'})
        self.assertEqual(result['acc2'].proxy_url, 'http://5.6.7.8:8080')

    def test_get_by_accounts_empty_list(self):
        self.assertEqual(self.repo.get_by_accounts([]), {})

    def test_delete_returns_rowcount_and_idempotent(self):
        self.repo.upsert('acc1', 'http://1.2.3.4:8080')
        self.assertEqual(self.repo.delete('acc1'), 1)
        self.assertIsNone(self.repo.get_by_account('acc1'))
        self.assertEqual(self.repo.delete('acc1'), 0)  # 幂等

    def test_same_proxy_reusable_by_multiple_accounts(self):
        self.repo.upsert('acc1', 'http://1.2.3.4:8080')
        self.repo.upsert('acc2', 'http://1.2.3.4:8080')
        self.assertEqual(
            sorted(self.repo.get_account_ids_by_proxy('http://1.2.3.4:8080')),
            ['acc1', 'acc2'])

    def test_get_account_ids_by_proxy_no_match(self):
        self.assertEqual(self.repo.get_account_ids_by_proxy('http://9.9.9.9:1'), [])


if __name__ == '__main__':
    unittest.main()
