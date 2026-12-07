"""End-to-end tests for the handoff service, using a temp SQLite database."""
from __future__ import annotations

import importlib
import os
import tempfile

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(monkeypatch):
    tmpdir = tempfile.mkdtemp()
    monkeypatch.setenv("HANDOFF_DB_PATH", os.path.join(tmpdir, "test.db"))
    import app.database as database
    import app.main as main
    importlib.reload(database)
    importlib.reload(main)
    database.init_db()
    with TestClient(main.app) as c:
        yield c


# ------------------------------------------------------------------ helpers

def _entries_payload():
    return {
        "entries": [
            # 已带译文 -> retained，照留
            {"entry_no": "E01", "manual_no": "M-X1", "chapter": "CH3",
             "source_text": "Disconnect the battery.", "translation": "断开蓄电池。"},
            # 两个旧审稿、同一译文 -> prefilled
            {"entry_no": "E02", "manual_no": "M-X1", "chapter": "CH3",
             "source_text": "Remove the retaining bolts.", "translation": ""},
            # 只有一个旧审稿 -> prefilled
            {"entry_no": "E03", "manual_no": "M-X1", "chapter": "CH4",
             "source_text": "Inspect the gasket for wear.", "translation": ""},
            # 两个旧审稿、译文分歧 -> conflict
            {"entry_no": "E04", "manual_no": "M-X1", "chapter": "CH4",
             "source_text": "Torque the fitting to 25 Nm.", "translation": ""},
            # 没有任何审稿 -> missing
            {"entry_no": "E05", "manual_no": "M-X1", "chapter": "CH5",
             "source_text": "Replace the fuel filter.", "translation": ""},
            # 审稿存在但译文为空白 -> 视为无有效审稿 -> missing
            {"entry_no": "E06", "manual_no": "M-X1", "chapter": "CH5",
             "source_text": "Bleed the hydraulic system.", "translation": ""},
        ]
    }


def _manuscript(no, items, note=""):
    return {"manuscript_no": no, "note": note, "items": items}


MS_A = _manuscript("MS-A", [
    {"manual_no": "M-X1", "chapter": "CH3",
     "source_text": "Remove the retaining bolts.", "translation": "拆下固定螺栓。"},
    {"manual_no": "M-X1", "chapter": "CH4",
     "source_text": "Inspect the gasket for wear.", "translation": "检查垫片是否磨损。"},
    {"manual_no": "M-X1", "chapter": "CH4",
     "source_text": "Torque the fitting to 25 Nm.", "translation": "将接头拧紧至 25 牛·米。"},
    {"manual_no": "M-X1", "chapter": "CH5",
     "source_text": "Bleed the hydraulic system.", "translation": ""},  # 空白，忽略
])

MS_B = _manuscript("MS-B", [
    {"manual_no": "M-X1", "chapter": "CH3",
     "source_text": "Remove the retaining bolts.", "translation": "拆下固定螺栓。"},
    {"manual_no": "M-X1", "chapter": "CH4",
     "source_text": "Torque the fitting to 25 Nm.", "translation": "把接头扭矩调到 25 Nm。"},
])


def _seed(client):
    r = client.post("/entries", json=_entries_payload())
    assert r.status_code == 201, r.text
    assert client.post("/manuscripts", json=MS_A).status_code == 201
    assert client.post("/manuscripts", json=MS_B).status_code == 201


def _status_map(pkg):
    return {i["entry_no"]: i for i in pkg["items"]}


# -------------------------------------------------------------------- tests

def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_package_classification_and_counts(client):
    _seed(client)
    r = client.post("/packages")
    assert r.status_code == 201, r.text
    summary = r.json()
    assert (summary["entry_count"], summary["retained_count"],
            summary["prefilled_count"], summary["missing_count"],
            summary["conflict_count"]) == (6, 1, 2, 2, 1)

    pkg = client.get(f"/packages/{summary['package_no']}").json()
    items = _status_map(pkg)

    assert items["E01"]["status"] == "retained"
    assert items["E01"]["translation"] == "断开蓄电池。"

    assert items["E02"]["status"] == "prefilled"
    assert items["E02"]["translation"] == "拆下固定螺栓。"
    assert {e["manuscript_no"] for e in items["E02"]["evidence"]} == {"MS-A", "MS-B"}

    assert items["E03"]["status"] == "prefilled"
    assert items["E03"]["candidate_count"] == 1

    assert items["E04"]["status"] == "conflicting_translation"
    assert items["E04"]["translation"] == ""
    assert len(items["E04"]["distinct_translations"]) == 2

    assert items["E05"]["status"] == "missing_translation"
    assert items["E06"]["status"] == "missing_translation"


def test_snapshot_is_immutable_after_later_ingest(client):
    _seed(client)
    pkg_no = client.post("/packages").json()["package_no"]
    before = client.get(f"/packages/{pkg_no}").json()

    # 包生成后再收到新审稿，包内内容不得改变
    client.post("/manuscripts", json=_manuscript("MS-C", [
        {"manual_no": "M-X1", "chapter": "CH5",
         "source_text": "Replace the fuel filter.", "translation": "更换燃油滤清器。"},
    ]))
    after = client.get(f"/packages/{pkg_no}").json()
    assert after == before
    assert _status_map(after)["E05"]["status"] == "missing_translation"


def test_download_ok_then_withdraw_with_remaining_confirmation(client):
    _seed(client)
    pkg_no = client.post("/packages").json()["package_no"]

    r = client.get(f"/packages/{pkg_no}/download")
    assert r.status_code == 200
    assert r.headers["content-disposition"].endswith(f'filename="{pkg_no}.json"')
    assert r.json()["package_no"] == pkg_no

    # 撤回 MS-B：E02 仍由 MS-A 唯一确认，可照常下载
    impact = client.post("/manuscripts/MS-B/withdraw").json()
    assert impact["affected_package_prefills"] == ["E02"]
    assert impact["still_confirmed"] == ["E02"]
    assert impact["now_unconfirmable"] == []

    assert client.get(f"/packages/{pkg_no}/verify").json()["downloadable"] is True
    assert client.get(f"/packages/{pkg_no}/download").status_code == 200


def test_withdraw_last_supporting_manuscript_blocks_download(client):
    _seed(client)
    pkg_no = client.post("/packages").json()["package_no"]

    # E03 只由 MS-A 支持；撤回 MS-A 后 E03 无有效审稿 -> 整包停发
    impact = client.post("/manuscripts/MS-A/withdraw").json()
    assert "E02" in impact["affected_package_prefills"]
    assert "E03" in impact["now_unconfirmable"]
    assert "E02" in impact["still_confirmed"]  # MS-B 仍在

    verify = client.get(f"/packages/{pkg_no}/verify").json()
    assert verify["downloadable"] is False
    blocked = {b["entry_no"]: b for b in verify["blocked_items"]}
    assert blocked["E03"]["reason"] == "not_unique"
    assert blocked["E03"]["current_translations"] == []

    dl = client.get(f"/packages/{pkg_no}/download")
    assert dl.status_code == 409
    assert {b["entry_no"] for b in dl.json()["blocked_items"]} == {"E03"}

    # 恢复审稿后放行
    client.post("/manuscripts/MS-A/reinstate")
    assert client.get(f"/packages/{pkg_no}/download").status_code == 200


def test_divergent_new_manuscript_causes_not_unique_block(client):
    _seed(client)
    pkg_no = client.post("/packages").json()["package_no"]

    # 包生成后新增一份对 E02 给出不同译文的审稿 -> 译法不再唯一
    client.post("/manuscripts", json=_manuscript("MS-D", [
        {"manual_no": "M-X1", "chapter": "CH3",
         "source_text": "Remove the retaining bolts.", "translation": "卸下锁紧螺栓。"},
    ]))
    dl = client.get(f"/packages/{pkg_no}/download")
    assert dl.status_code == 409
    blocked = {b["entry_no"]: b for b in dl.json()["blocked_items"]}
    assert blocked["E02"]["reason"] == "not_unique"
    assert blocked["E02"]["package_translation"] == "拆下固定螺栓。"
    assert "卸下锁紧螺栓。" in blocked["E02"]["current_translations"]

    # 撤回引入分歧的 MS-D 后恢复唯一，重新放行
    client.post("/manuscripts/MS-D/withdraw")
    assert client.get(f"/packages/{pkg_no}/download").status_code == 200


def test_single_current_translation_differing_from_package_is_mismatch(client):
    _seed(client)
    pkg_no = client.post("/packages").json()["package_no"]

    # 撤回全部支持 E02 的旧审稿，再录入一份不同译文的新审稿：
    # 现行有效译法唯一，但与包内预填不符 -> mismatch
    client.post("/manuscripts/MS-A/withdraw")
    client.post("/manuscripts/MS-B/withdraw")
    client.post("/manuscripts", json=_manuscript("MS-E", [
        {"manual_no": "M-X1", "chapter": "CH3",
         "source_text": "Remove the retaining bolts.", "translation": "卸下锁紧螺栓。"},
    ]))
    dl = client.get(f"/packages/{pkg_no}/download")
    assert dl.status_code == 409
    blocked = {b["entry_no"]: b for b in dl.json()["blocked_items"]}
    assert blocked["E02"]["reason"] == "mismatch"
    assert blocked["E02"]["current_translations"] == ["卸下锁紧螺栓。"]


def test_duplicate_manuscript_no_conflicts(client):
    _seed(client)
    r = client.post("/manuscripts", json=_manuscript("MS-A", []))
    assert r.status_code == 409


def test_duplicate_item_inside_one_manuscript_conflicts(client):
    r = client.post("/manuscripts", json=_manuscript("MS-Z", [
        {"manual_no": "M1", "chapter": "C1", "source_text": "S1", "translation": "译法甲"},
        {"manual_no": "M1", "chapter": "C1", "source_text": "S1", "translation": "译法乙"},
    ]))
    assert r.status_code == 409
    # 事务回滚，不留残稿
    assert client.get("/manuscripts").json() == []


def test_unknown_package_and_manuscript_404(client):
    assert client.get("/packages/NOPE/download").status_code == 404
    assert client.post("/manuscripts/NOPE/withdraw").status_code == 404


def test_chapter_and_manual_scoping(client):
    """同一句原句在不同手册号/章节下互不串用。"""
    client.post("/entries", json={"entries": [
        {"entry_no": "E10", "manual_no": "M-X2", "chapter": "CH3",
         "source_text": "Remove the retaining bolts.", "translation": ""},
    ]})
    client.post("/manuscripts", json=MS_A)  # MS-A 的记录全部属于 M-X1
    pkg_no = client.post("/packages").json()["package_no"]
    item = _status_map(client.get(f"/packages/{pkg_no}").json())["E10"]
    assert item["status"] == "missing_translation"
