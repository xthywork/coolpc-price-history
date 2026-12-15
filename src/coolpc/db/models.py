from __future__ import annotations
import datetime
from sqlalchemy import ForeignKey, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Category(Base):
    __tablename__ = "categories"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    # 人工設定的顯示名稱，只影響畫面呈現；抓取比對永遠只認 name，不讀這個
    # 欄位，見 migrations/versions/0004_category_display_names.py 的說明。
    display_name: Mapped[str | None] = mapped_column(default=None)
    # 人工設定的顯示排序，數字小排前面；None 排在所有有設定的後面，同樣
    # 只影響畫面呈現，見 migrations/versions/0005_category_sort_order.py。
    sort_order: Mapped[int | None] = mapped_column(default=None)
    subcategories: Mapped[list["Subcategory"]] = relationship(back_populates="category")

    @property
    def label(self) -> str:
        return self.display_name or self.name


class Subcategory(Base):
    __tablename__ = "subcategories"
    __table_args__ = (UniqueConstraint("category_id", "name"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    category_id: Mapped[int] = mapped_column(ForeignKey("categories.id"))
    name: Mapped[str]
    display_name: Mapped[str | None] = mapped_column(default=None)
    category: Mapped["Category"] = relationship(back_populates="subcategories")

    @property
    def label(self) -> str:
        return self.display_name or self.name


class Product(Base):
    __tablename__ = "products"
    id: Mapped[int] = mapped_column(primary_key=True)
    category_id: Mapped[int] = mapped_column(ForeignKey("categories.id"))
    subcategory_id: Mapped[int] = mapped_column(ForeignKey("subcategories.id"))
    current_name: Mapped[str] = mapped_column(index=True)
    brand: Mapped[str | None] = mapped_column(default=None)
    model: Mapped[str | None] = mapped_column(default=None)
    current_status: Mapped[str | None] = mapped_column(default=None)
    current_price: Mapped[int]
    is_active: Mapped[bool] = mapped_column(default=True)
    last_seen_at: Mapped[datetime.datetime]
    merged_into_id: Mapped[int | None] = mapped_column(ForeignKey("products.id"), default=None)
    created_at: Mapped[datetime.datetime]


class ProductName(Base):
    __tablename__ = "product_names"
    # 福利品分開處理：原價屋會把同名商品同時列在一般分類與「福利品出清」，
    # 價格不同、實際上也是不同商品（展示品／整新品），所以名稱只在
    # 「同名＋同為福利品與否」時才視為同一商品。
    __table_args__ = (UniqueConstraint("name", "is_clearance", name="uq_product_names_name_clearance"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    name: Mapped[str] = mapped_column(index=True)
    is_clearance: Mapped[bool] = mapped_column(default=False, server_default="0")
    first_seen_at: Mapped[datetime.datetime]
    last_seen_at: Mapped[datetime.datetime]


class PriceHistory(Base):
    __tablename__ = "price_history"
    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    price: Mapped[int]
    status: Mapped[str | None] = mapped_column(default=None)
    badges: Mapped[str | None] = mapped_column(default=None)
    scraped_at: Mapped[datetime.datetime] = mapped_column(index=True)
    snapshot_id: Mapped[int] = mapped_column(ForeignKey("scrape_snapshots.id"))


class ScrapeSnapshot(Base):
    __tablename__ = "scrape_snapshots"
    id: Mapped[int] = mapped_column(primary_key=True)
    fetched_at: Mapped[datetime.datetime]
    scrape_type: Mapped[str]
    raw_html_path: Mapped[str | None] = mapped_column(default=None)
    status: Mapped[str] = mapped_column(default="success")
    error_message: Mapped[str | None] = mapped_column(default=None)
    total_products: Mapped[int] = mapped_column(default=0)
    new_products: Mapped[int] = mapped_column(default=0)
    delisted_products: Mapped[int] = mapped_column(default=0)
    price_up_count: Mapped[int] = mapped_column(default=0)
    price_down_count: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime.datetime]


class MergeLog(Base):
    __tablename__ = "merge_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    source_product_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    target_product_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    merged_at: Mapped[datetime.datetime]
    undone_at: Mapped[datetime.datetime | None] = mapped_column(default=None)
    # JSON 陣列，記錄本次合併時被改掛到 target 的 ProductName.id 清單，
    # 供 Task 15 的 undo_merge 精確還原（不能只靠時間或名稱反推）。
    moved_name_ids: Mapped[str] = mapped_column(default="[]")


class SimilarityHint(Base):
    __tablename__ = "similarity_hints"
    id: Mapped[int] = mapped_column(primary_key=True)
    product_a_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    product_b_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    score: Mapped[float]
    computed_at: Mapped[datetime.datetime]
    dismissed: Mapped[bool] = mapped_column(default=False)
