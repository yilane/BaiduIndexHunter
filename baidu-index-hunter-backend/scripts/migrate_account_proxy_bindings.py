"""
幂等迁移脚本：创建 account_proxy_bindings 表并校验唯一索引（设计文档 §17）
用法: venv/Scripts/python scripts/migrate_account_proxy_bindings.py
"""
import os
import sys

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text
from src.data.database import session_scope
from src.core.logger import log

# 排序规则与现有库（cookies 表）保持一致；utf8mb4_0900_ai_ci 需 MySQL 8.0+，5.7 不支持
CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS `account_proxy_bindings` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `account_id` varchar(50) NOT NULL,
  `proxy_url` varchar(1024) NOT NULL,
  `create_time` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `update_time` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_account_proxy_account_id` (`account_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci
"""


def migrate() -> None:
    with session_scope() as session:
        session.exec(text(CREATE_TABLE_SQL))
        session.commit()

        table_ok = session.exec(text(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = DATABASE() AND table_name = 'account_proxy_bindings'"
        )).scalar()
        index_ok = session.exec(text(
            "SELECT COUNT(*) FROM information_schema.statistics "
            "WHERE table_schema = DATABASE() "
            "  AND table_name = 'account_proxy_bindings' "
            "  AND index_name = 'uk_account_proxy_account_id'"
        )).scalar()
        if not table_ok or not index_ok:
            raise RuntimeError("account_proxy_bindings 表或唯一索引 uk_account_proxy_account_id 校验失败")
    log.info("迁移完成：account_proxy_bindings 表与唯一索引均已就绪")


if __name__ == '__main__':
    migrate()
