"""本地研究空间的一致性快照备份、完整性校验与安全恢复（FR-17）。"""

import hashlib
import json
import os
import platform
import shutil
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory, mkstemp
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile
from zlib import error as CompressionError


if "ROUTER_SCHEMA" not in globals():
    from agent_task_schema import ROUTER_SCHEMA

BACKUP_FORMAT_VERSION = 2
APP_VERSION = "0.1.0"
MAX_ARCHIVE_BYTES = 512 * 1024 * 1024
MAX_MEMBER_BYTES = 512 * 1024 * 1024
ALLOWED_MEMBERS = {"manifest.json", "library.sqlite3"}
COUNT_TABLES = (
    ("documents", "source_documents"),
    ("studies", "saved_passage_studies"),
    ("annotations", "reading_annotations"),
    ("bookmarks", "reading_bookmarks"),
    ("sessions", "research_sessions"),
    ("turns", "research_turns"),
    ("agent_tasks", "agent_tasks"),
    ("agent_task_units", "agent_task_units"),
)


class BackupError(Exception):
    """可直接显示给用户的备份或恢复错误。"""


def file_sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def collect_db_stats(db):
    existing_tables = {
        row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    counts = {}
    for label, table in COUNT_TABLES:
        if table in existing_tables:
            counts[label] = int(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        else:
            counts[label] = 0
    documents = []
    if "source_documents" in existing_tables:
        for row in db.execute("""
            SELECT document_id, title, filename, text_hash, char_count
            FROM source_documents ORDER BY imported_at DESC, document_id
        """):
            documents.append({
                "document_id": row[0],
                "title": row[1],
                "filename": row[2],
                "text_hash": row[3],
                "char_count": int(row[4]),
            })
    return counts, documents


def prepare_backup_task_records(db, *, restoring=False):
    db.execute("PRAGMA journal_mode=DELETE")
    db.executescript(ROUTER_SCHEMA)
    db.execute("DROP TABLE IF EXISTS agent_narrative_cache")
    with db:
        if restoring:
            db.execute("""UPDATE agent_tasks SET state='interrupted',idempotency_key=NULL,
                       exit_reason='router_interrupted' WHERE state IN ('running','queued')""")
        else:
            db.execute("""DELETE FROM agent_task_units WHERE task_id IN
                       (SELECT task_id FROM agent_tasks WHERE state IN ('running','queued'))""")
            db.execute("""DELETE FROM agent_tasks WHERE state IN ('running','queued')""")
            db.execute("""UPDATE agent_tasks SET parent_id=NULL WHERE parent_id NOT IN (SELECT task_id FROM agent_tasks)""")
        db.execute("UPDATE agent_tasks SET idempotency_key=NULL")
    # Scrub SQLite free pages from removed live records before hashing/exporting.
    db.execute("VACUUM")


def create_backup(db_path, destination):
    if destination.suffix.lower() != ".zip":
        raise BackupError("请使用 .zip 扩展名保存研究空间备份。")
    if not db_path.is_file():
        raise BackupError("当前本地书库尚未初始化，暂无可备份数据。")
    with TemporaryDirectory(prefix="subtext-backup-") as temp_dir:
        snapshot_path = Path(temp_dir) / "library.sqlite3"
        with closing(sqlite3.connect(db_path, timeout=30)) as source_db, closing(sqlite3.connect(snapshot_path, timeout=30)) as dest_db:
            source_db.backup(dest_db)
            dest_db.execute("DROP TABLE IF EXISTS ai_policy_settings")
            prepare_backup_task_records(dest_db)
            counts, documents = collect_db_stats(dest_db)

        db_hash = file_sha256(snapshot_path)
        manifest = {
            "format_version": BACKUP_FORMAT_VERSION,
            "app_version": APP_VERSION,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "source_platform": platform.system(),
            "credentials_excluded": True,
            "library_sha256": db_hash,
            "library_bytes": snapshot_path.stat().st_size,
            "counts": counts,
            "documents": documents,
        }
        manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")

        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = mkstemp(prefix=".subtext-backup-", dir=destination.parent)
            os.close(fd)
            temp_zip = Path(temporary)
            try:
                with ZipFile(temp_zip, "w", compression=ZIP_DEFLATED) as archive:
                    archive.writestr("manifest.json", manifest_bytes)
                    archive.write(snapshot_path, arcname="library.sqlite3")
                os.replace(temp_zip, destination)
            finally:
                temp_zip.unlink(missing_ok=True)
        except OSError as error:
            raise BackupError("无法写入备份文件，请检查目标目录权限与磁盘空间。") from error

    return {
        "filename": destination.name,
        "archive_bytes": destination.stat().st_size,
        "manifest": manifest,
    }


def extract_and_verify_archive(archive_path, work_dir):
    if not archive_path.is_file():
        raise BackupError("找不到所选的备份文件。")
    archive_size = archive_path.stat().st_size
    if archive_size == 0 or archive_size > MAX_ARCHIVE_BYTES:
        raise BackupError("备份文件为空或超过允许的大小上限。")
    archive_sha256 = file_sha256(archive_path)

    try:
        with ZipFile(archive_path, "r") as archive:
            names = archive.namelist()
            if set(names) != ALLOWED_MEMBERS or len(names) != len(ALLOWED_MEMBERS):
                raise BackupError("备份文件结构无效，缺少清单或数据库快照。")
            for info in archive.infolist():
                if info.file_size > MAX_MEMBER_BYTES:
                    raise BackupError("备份内容超过允许的解压大小上限。")
                if info.filename not in ALLOWED_MEMBERS:
                    raise BackupError("备份文件包含不受支持的路径。")
            manifest_raw = archive.read("manifest.json")
            try:
                manifest = json.loads(manifest_raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as error:
                raise BackupError("备份清单损坏，无法解析。") from error
            if not isinstance(manifest, dict) or manifest.get("format_version") not in (1, BACKUP_FORMAT_VERSION):
                raise BackupError("此备份格式版本不受当前 Subtext 支持。")
            expected_hash = manifest.get("library_sha256")
            if not isinstance(expected_hash, str) or len(expected_hash) != 64:
                raise BackupError("备份清单缺少有效的完整性校验码。")

            extracted_db = Path(work_dir) / "library.sqlite3"
            with archive.open("library.sqlite3", "r") as src, extracted_db.open("wb") as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)
    except (BadZipFile, CompressionError, KeyError, RuntimeError) as error:
        raise BackupError("备份压缩包已损坏，无法读取。") from error

    actual_hash = file_sha256(extracted_db)
    if actual_hash != expected_hash:
        raise BackupError("备份完整性校验失败（SHA-256 不匹配），已取消操作并保留原有数据。")

    try:
        with closing(sqlite3.connect(extracted_db, timeout=30)) as check_db:
            integrity = check_db.execute("PRAGMA integrity_check").fetchone()
            if not integrity or integrity[0] != "ok":
                raise BackupError("备份数据库完整性校验未通过，已保留原有数据。")
            fk_issues = check_db.execute("PRAGMA foreign_key_check").fetchall()
            if fk_issues:
                raise BackupError("备份数据库存在引用关系损坏，已保留原有数据。")
            counts, documents = collect_db_stats(check_db)
    except sqlite3.Error as error:
        raise BackupError("备份文件不是有效的 Subtext 研究空间数据库。") from error

    return archive_sha256, manifest, extracted_db, counts, documents


def inspect_backup(db_path, archive_path):
    with TemporaryDirectory(prefix="subtext-inspect-") as work_dir:
        archive_sha256, manifest, _extracted_db, counts, backup_docs = extract_and_verify_archive(
            archive_path, work_dir
        )

    current_counts = {label: 0 for label, _ in COUNT_TABLES}
    current_docs = []
    if db_path.is_file():
        with closing(sqlite3.connect(db_path, timeout=30)) as current_db:
            current_counts, current_docs = collect_db_stats(current_db)

    current_map = {doc["document_id"]: doc for doc in current_docs}
    backup_map = {doc["document_id"]: doc for doc in backup_docs}
    shared_ids = set(current_map) & set(backup_map)
    hash_conflicts = [
        doc_id for doc_id in shared_ids
        if current_map[doc_id]["text_hash"] != backup_map[doc_id]["text_hash"]
    ]
    return {
        "filename": archive_path.name,
        "archive_sha256": archive_sha256,
        "format_version": manifest["format_version"],
        "app_version": manifest.get("app_version", "unknown"),
        "created_at": manifest.get("created_at", ""),
        "source_platform": manifest.get("source_platform", "unknown"),
        "credentials_excluded": bool(manifest.get("credentials_excluded", True)),
        "backup_counts": counts,
        "current_counts": current_counts,
        "backup_documents": backup_docs[:50],
        "comparison": {
            "shared_documents": len(shared_ids),
            "only_in_backup": len(set(backup_map) - set(current_map)),
            "only_in_current": len(set(current_map) - set(backup_map)),
            "hash_conflicts": len(hash_conflicts),
        },
    }


def restore_backup(db_path, archive_path, expected_archive_sha256):
    if not isinstance(expected_archive_sha256, str) or len(expected_archive_sha256) != 64:
        raise BackupError("恢复校验标识无效，请重新选择并检查备份文件。")
    with TemporaryDirectory(prefix="subtext-restore-") as work_dir:
        archive_sha256, _manifest, extracted_db, counts, _docs = extract_and_verify_archive(
            archive_path, work_dir
        )
        if archive_sha256 != expected_archive_sha256:
            raise BackupError("备份文件在预览后发生变化，请重新检查后再恢复。")

        with closing(sqlite3.connect(extracted_db, timeout=30)) as restored_db:
            restored_db.execute("DROP TABLE IF EXISTS ai_policy_settings")
            prepare_backup_task_records(restored_db, restoring=True)

        db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        staged = db_path.with_name(f".{db_path.name}.restoring")
        rollback = db_path.with_name(f".{db_path.name}.rollback")
        had_existing = db_path.is_file()
        try:
            shutil.copyfile(extracted_db, staged)
            if had_existing:
                shutil.copyfile(db_path, rollback)
            os.replace(staged, db_path)
            # 清理可能残留的旧 WAL/SHM 文件并验证新库可打开。
            for suffix in ("-wal", "-shm"):
                side = db_path.with_name(db_path.name + suffix)
                side.unlink(missing_ok=True)
            with closing(sqlite3.connect(db_path, timeout=30)) as verify_db:
                integrity = verify_db.execute("PRAGMA integrity_check").fetchone()
                if not integrity or integrity[0] != "ok":
                    raise BackupError("恢复后校验失败，已回滚原有数据。")
        except Exception as error:
            staged.unlink(missing_ok=True)
            if had_existing and rollback.is_file():
                os.replace(rollback, db_path)
            if isinstance(error, BackupError):
                raise
            raise BackupError("恢复过程中出现磁盘或权限错误，已保留原有数据。") from error
        finally:
            staged.unlink(missing_ok=True)
            rollback.unlink(missing_ok=True)

    return {
        "restored": True,
        "counts": counts,
    }


def workspace_status(db_path):
    counts = {label: 0 for label, _ in COUNT_TABLES}
    size_bytes = 0
    if db_path.is_file():
        size_bytes = db_path.stat().st_size
        with closing(sqlite3.connect(db_path, timeout=30)) as db:
            counts, _ = collect_db_stats(db)
    return {
        "db_exists": db_path.is_file(),
        "size_bytes": size_bytes,
        "counts": counts,
    }


def main():
    try:
        request = json.load(sys.stdin)
        command = request["command"]
        db_path = Path(sys.argv[1])
        if command == "status":
            data = workspace_status(db_path)
        elif command == "create":
            data = create_backup(db_path, Path(request["path"]))
        elif command == "inspect":
            data = inspect_backup(db_path, Path(request["path"]))
        elif command == "restore":
            data = restore_backup(db_path, Path(request["path"]), request.get("archive_sha256"))
        else:
            raise BackupError("不支持的备份操作。")
        reply = {"status": "success", "data": data}
    except BackupError as error:
        reply = {"status": "failure", "error": str(error)}
    except (OSError, sqlite3.Error, KeyError, TypeError, ValueError):
        reply = {"status": "failure", "error": "无法完成研究空间备份或恢复操作，请检查磁盘与权限后重试。"}
    print(json.dumps(reply, ensure_ascii=True))


if __name__ == "__main__":
    main()
