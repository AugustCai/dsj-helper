"""数据备份（docs/29）：接口 / 队列 / 权限。

覆盖：
- 入队 202、并发 409、列表、详情、删除；
- 五档权限分离（能看 ≠ 能备 ≠ 能下 ≠ 能删 ≠ 能改定时）；
- **静态路由不被 `{backup_id}` 抢占**（`/meta`、`/schedule`）；
- 审计落库。
"""
from __future__ import annotations

import json

import pytest

from app.modules.backup.models import SysBackupJob


def _api(r):
    assert r.status_code < 400, r.text
    return r.json()


@pytest.fixture()
def backup_dir(tmp_path, monkeypatch):
    """备份产物目录指到临时目录，避免污染仓库 data/backups。"""
    from app.core.config import settings

    d = tmp_path / "backups"
    d.mkdir()
    monkeypatch.setattr(settings, "BACKUP_DIR", str(d), raising=False)
    return d


class TestEnqueueAndList:
    def test_create_returns_202_and_queues(self, b3, backup_dir):
        r = b3.client().post("/api/v1/system/backups", json={"note": "升级前"}, headers=b3.headers("admin"))
        assert r.status_code == 202, r.text
        body = r.json()
        assert body["status"] == "queued"
        assert body["trigger_source"] == "manual"
        assert body["note"] == "升级前"
        assert body["filename"].startswith("db_") and body["filename"].endswith(".sql.gz")

    def test_second_create_while_queued_is_409(self, b3, backup_dir):
        """并发保护：已有 queued 时再点必须 409，而不是默默排两个。"""
        b3.client().post("/api/v1/system/backups", json={}, headers=b3.headers("admin"))
        r = b3.client().post("/api/v1/system/backups", json={}, headers=b3.headers("admin"))
        assert r.status_code == 409, r.text
        body = r.json()
        # 统一错误体：{"code": ..., "message": ...}（app.core.errors.AppError）
        assert body.get("code") == "BACKUP_BUSY", body

    def test_list_paginates_and_orders_desc(self, b3, backup_dir):
        for i in range(3):
            b3.db.add(SysBackupJob(filename=f"db_2026010{i}_000000.sql.gz", status="success", size_bytes=100 * (i + 1)))
        b3.db.commit()
        body = _api(b3.client().get("/api/v1/system/backups", headers=b3.headers("admin")))
        assert body["total"] == 3
        # 倒序：最后创建的排最前
        assert body["items"][0]["size_bytes"] == 300

    def test_get_detail_404_for_missing(self, b3, backup_dir):
        r = b3.client().get("/api/v1/system/backups/99999", headers=b3.headers("admin"))
        assert r.status_code == 404


class TestStaticRoutesNotShadowed:
    """⚠️ `/meta`、`/schedule` 必须排在 `/{backup_id}` 之前，否则会被当 id 解析成 422。"""

    def test_meta_route(self, b3, backup_dir):
        r = b3.client().get("/api/v1/system/backups/meta", headers=b3.headers("admin"))
        assert r.status_code == 200, r.text
        body = r.json()
        assert "disk_free_bytes" in body and "counts" in body

    def test_schedule_route(self, b3, backup_dir):
        r = b3.client().get("/api/v1/system/backups/schedule", headers=b3.headers("admin"))
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["freq"] in ("daily", "weekly", "monthly")
        assert body["max_dom"] == 28


class TestScheduleUpdate:
    def test_update_and_read_back(self, b3, backup_dir):
        r = b3.client().put(
            "/api/v1/system/backups/schedule",
            json={"enabled": True, "freq": "weekly", "time": "03:30", "dow": 2, "keep": 5},
            headers=b3.headers("admin"),
        )
        body = _api(r)
        assert body["enabled"] is True
        assert body["freq"] == "weekly" and body["time"] == "03:30" and body["dow"] == 2
        assert body["keep"] == 5
        assert body["cron_label"] == "每周三 03:30"
        assert body["next_run_at"] is not None

    def test_disabled_has_no_next_run(self, b3, backup_dir):
        body = _api(
            b3.client().put("/api/v1/system/backups/schedule", json={"enabled": False}, headers=b3.headers("admin"))
        )
        assert body["next_run_at"] is None

    def test_dom_above_28_rejected(self, b3, backup_dir):
        """每月 31 号在 2 月永不触发 —— 必须在入口拦掉。"""
        r = b3.client().put(
            "/api/v1/system/backups/schedule", json={"freq": "monthly", "dom": 31}, headers=b3.headers("admin")
        )
        assert r.status_code == 422, r.text

    def test_bad_time_rejected(self, b3, backup_dir):
        r = b3.client().put(
            "/api/v1/system/backups/schedule", json={"time": "25:99"}, headers=b3.headers("admin")
        )
        assert r.status_code == 422

    def test_unknown_field_rejected(self, b3, backup_dir):
        """extra=forbid：拼错的字段宁可 422，也不要静默丢弃后提示"保存成功"。"""
        r = b3.client().put(
            "/api/v1/system/backups/schedule", json={"keep_num": 5}, headers=b3.headers("admin")
        )
        assert r.status_code == 422


class TestPermissions:
    """五档分权：能看 ≠ 能备 ≠ 能下 ≠ 能删 ≠ 能改定时。"""

    def test_operator_cannot_view(self, b3, backup_dir):
        r = b3.client().get("/api/v1/system/backups", headers=b3.headers("alice"))
        assert r.status_code == 403, r.text

    def test_operator_cannot_create(self, b3, backup_dir):
        r = b3.client().post("/api/v1/system/backups", json={}, headers=b3.headers("alice"))
        assert r.status_code == 403

    def test_admin_can_everything(self, b3, backup_dir):
        h = b3.headers("admin")
        b3.client().post("/api/v1/system/backups", json={}, headers=h)
        assert b3.client().get("/api/v1/system/backups", headers=h).status_code == 200
        assert b3.client().get("/api/v1/system/backups/meta", headers=h).status_code == 200
        assert b3.client().get("/api/v1/system/backups/schedule", headers=h).status_code == 200


class TestDelete:
    def test_delete_removes_row(self, b3, backup_dir):
        row = SysBackupJob(filename="db_20260101_000000.sql.gz", status="failed", error_msg="x")
        b3.db.add(row)
        b3.db.commit()
        rid = row.id
        r = b3.client().delete(f"/api/v1/system/backups/{rid}", headers=b3.headers("admin"))
        assert r.status_code == 200, r.text
        assert b3.client().get(f"/api/v1/system/backups/{rid}", headers=b3.headers("admin")).status_code == 404

    def test_running_backup_cannot_be_deleted(self, b3, backup_dir):
        row = SysBackupJob(filename="db_running.sql.gz", status="running")
        b3.db.add(row)
        b3.db.commit()
        r = b3.client().delete(f"/api/v1/system/backups/{row.id}", headers=b3.headers("admin"))
        assert r.status_code == 409

    def test_download_rejects_unsuccessful(self, b3, backup_dir):
        row = SysBackupJob(filename="db_q.sql.gz", status="queued")
        b3.db.add(row)
        b3.db.commit()
        r = b3.client().get(f"/api/v1/system/backups/{row.id}/download", headers=b3.headers("admin"))
        assert r.status_code == 409


class TestAudit:
    def test_create_is_audited(self, b3, backup_dir):
        from app.modules.audit.models import AuditLog

        b3.client().post("/api/v1/system/backups", json={}, headers=b3.headers("admin"))
        actions = {
            r.action
            for r in b3.fresh().query(AuditLog).filter(AuditLog.action.like("backup%")).all()
        }
        assert "backup.create" in actions
