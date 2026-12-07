"""Pydantic request/response models."""
from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, Field


# ---------- new-edition entries ----------

class EntryIn(BaseModel):
    entry_no: str = Field(..., min_length=1, description="条目编号，新版手册内唯一")
    manual_no: str = Field(..., min_length=1, description="手册号")
    chapter: str = Field(..., min_length=1, description="章节号/章节名")
    source_text: str = Field(..., min_length=1, description="原句（英文）")
    translation: str = Field("", description="已有译文，留空表示待译条目")


class EntryBatchIn(BaseModel):
    entries: List[EntryIn]


class EntryOut(BaseModel):
    entry_no: str
    manual_no: str
    chapter: str
    source_text: str
    translation: str


# ---------- old review manuscripts ----------

class ReviewItemIn(BaseModel):
    manual_no: str
    chapter: str
    source_text: str
    translation: str = Field("", description="旧审稿中的英译；空白记录会被忽略")


class ManuscriptIn(BaseModel):
    manuscript_no: str = Field(..., min_length=1, description="稿号，唯一")
    note: str = ""
    items: List[ReviewItemIn]


class ManuscriptOut(BaseModel):
    manuscript_no: str
    received_at: str
    withdrawn: bool
    withdrawn_at: Optional[str]
    note: str
    item_count: int


class WithdrawResult(BaseModel):
    manuscript_no: str
    withdrawn: bool
    withdrawn_at: Optional[str]
    affected_package_prefills: List[str] = Field(
        ..., description="引用了该审稿作为依据的预填条目编号"
    )
    still_confirmed: List[str] = Field(
        ..., description="撤稿后仍可被其余有效审稿确认的预填条目编号"
    )
    now_unconfirmable: List[str] = Field(
        ..., description="撤稿后译文不再唯一确定的预填条目编号（下载将被拦截）"
    )


# ---------- handoff packages ----------

class PackageSummary(BaseModel):
    package_no: str
    created_at: str
    entry_count: int
    retained_count: int
    prefilled_count: int
    missing_count: int
    conflict_count: int


class EvidenceOut(BaseModel):
    manuscript_no: str
    translation: str


class PackageItemOut(BaseModel):
    entry_no: str
    manual_no: str
    chapter: str
    source_text: str
    status: str  # retained / prefilled / missing_translation / conflicting_translation
    translation: str
    candidate_count: Optional[int] = None
    distinct_translations: Optional[List[str]] = None
    evidence: Optional[List[EvidenceOut]] = None


class PackageDetail(PackageSummary):
    items: List[PackageItemOut]


class BlockedItem(BaseModel):
    entry_no: str
    reason: str  # not_unique | mismatch
    package_translation: str
    current_translations: List[str]
    supporting_manuscripts: List[str]


class DownloadResult(BaseModel):
    package_no: str
    downloadable: bool
    generated_at: str
    package: Optional[PackageDetail] = None
    blocked_items: Optional[List[BlockedItem]] = None
