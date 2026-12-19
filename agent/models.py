"""Structured outputs passed between agents (validated with Pydantic)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class WriteOp(BaseModel):
    op: Literal["add_expense", "add_supply", "set_supply", "ac_report", "ac_topup",
                "add_unavailable", "complete_assignment"]
    who: str = Field(description="這筆紀錄是關於哪位室友（付錢的人、回報的人、不方便的人）；用室友名稱")
    item: str | None = Field(default=None, description="物資名稱（add_expense、add_supply、set_supply）")
    qty: float | None = Field(default=None, description="數量（標準單位）；add_supply 是增加多少，set_supply 是現在剩多少")
    unit: str | None = Field(default=None, description="標準單位（見 supplies-rules 的 items）")
    amount: float | None = Field(default=None, description="add_expense：這個品項的總價；ac_topup：儲值金額（元）")
    balance: float | None = Field(default=None, description="ac_report／ac_topup：讀卡機上顯示的餘額（元）")
    shared: bool | None = Field(default=None, description="add_expense：是否為共用物資（私用不能記）")
    start: str | None = Field(default=None, description="add_unavailable：開始日期 YYYY-MM-DD")
    end: str | None = Field(default=None, description="add_unavailable：結束日期 YYYY-MM-DD")
    reason: str | None = Field(default=None, description="add_unavailable：原因")
    assignment_id: str | None = Field(default=None, description="complete_assignment：指派編號")


class WriteDraft(BaseModel):
    ops: list[WriteOp]
    summary: str = Field(description="給使用者看的一句話預覽")
    private_excluded: list[str] = Field(default_factory=list, description="判斷為私用、不記帳的東西")
    questions: list[str] = Field(default_factory=list, description="還不確定、需要當事人確認的地方")


class Assignment(BaseModel):
    kind: Literal["ac_topup", "supplies"]
    task: str = Field(description="要做的事，例：冷氣卡儲值 400 元／買抽取式衛生紙 1 串、洗手乳 1 瓶")
    assignee: str = Field(description="被指派的室友名稱")
    deadline: str = Field(description="期限 YYYY-MM-DD HH:MM")
    reason: str = Field(description="給被指派的人看的理由：急不急、為什麼是他（引用金額、次數）")
    exception_reason: str | None = Field(default=None, description="不是程式建議人選時，為什麼改派這個人")


class TaskResult(BaseModel):
    status: Literal["done", "blocked", "write_ready", "assign_ready"]
    message: str
    draft: WriteDraft | None = None
    assignment: Assignment | None = None
    check: dict | None = None
    steps: int = 0
    llm_calls: int = 0
