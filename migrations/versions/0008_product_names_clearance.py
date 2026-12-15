"""product_names: 福利品與一般商品分開（名稱＋is_clearance 才是唯一鍵）

Revision ID: 0008_product_names_clearance
Revises: 0007_drop_product_first_seen_at
Create Date: 2026-12-15 00:00:00.000000

原價屋會把同名商品同時列在一般分類與「福利品出清」，兩者價格不同，實際上
也是不同商品。原本 product_names.name 全域唯一，兩筆會被當成同一商品，價格
歷史混在一起、目前價格取決於頁面上誰排在後面。

這裡只改 schema，並把「所屬商品目前在福利品分類」的名稱標成福利品——對只
出現在福利品的商品這是正確的。曾在一般分類與福利品之間來回的少數商品，
價格歷史已經混在一起，光靠資料庫無法分辨每一筆來自哪個分類，必須回頭讀
原始 HTML 拆開，不在 migration 內處理。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0008_product_names_clearance"
down_revision: Union[str, Sequence[str], None] = "0007_drop_product_first_seen_at"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("product_names") as batch_op:
        batch_op.add_column(sa.Column("is_clearance", sa.Boolean(), nullable=False,
                                      server_default=sa.text("0")))
        batch_op.drop_index("ix_product_names_name")
        batch_op.create_index("ix_product_names_name", ["name"], unique=False)
        batch_op.create_unique_constraint("uq_product_names_name_clearance",
                                          ["name", "is_clearance"])
    op.execute(
        "UPDATE product_names SET is_clearance = 1 WHERE product_id IN ("
        " SELECT p.id FROM products p JOIN categories c ON c.id = p.category_id"
        " WHERE c.name LIKE '%福利品%')"
    )


def downgrade() -> None:
    # 降版時若已有同名的福利品與一般商品，name 的唯一索引會建立失敗；
    # 這是刻意的：必須先人工合併，否則會悄悄遺失資料。
    with op.batch_alter_table("product_names") as batch_op:
        batch_op.drop_constraint("uq_product_names_name_clearance", type_="unique")
        batch_op.drop_index("ix_product_names_name")
        batch_op.create_index("ix_product_names_name", ["name"], unique=True)
        batch_op.drop_column("is_clearance")
