from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import sqlite3
import stat
import time
import uuid
from pathlib import Path


def uid() -> str:
    return uuid.uuid4().hex


def canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value) -> str:
    return hashlib.sha256((value if isinstance(value, bytes) else canonical(value).encode("utf-8"))).hexdigest()


class DomainError(ValueError):
    def __init__(self, code: str, message: str, status: int = 400, details=None):
        super().__init__(message)
        self.code, self.status, self.details = code, status, details


class Connection(sqlite3.Connection):
    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        finally:
            self.close()


def linked(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


class Project:
    def __init__(self, root: str | Path):
        raw = Path(root).expanduser().absolute()
        for p in (raw, *raw.parents):
            if linked(p):
                raise DomainError("linked_project", "项目路径不能经过链接或重解析点")
        self.root = raw.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.db_path = self.root / "library.sqlite3"
        from .schema import open_schema
        open_schema(self)

    def connect(self):
        db = sqlite3.connect(self.db_path, timeout=5, isolation_level="DEFERRED", factory=Connection)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA busy_timeout=5000")
        return db

    @contextlib.contextmanager
    def transaction(self):
        db = self.connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def meta(self, key):
        with self.connect() as db:
            row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return row[0] if row else None

    def _provider_keys(self):
        target = self.root / "provider-key"
        if linked(target):
            raise DomainError("linked_key", "模型凭据文件不能是链接")
        try:
            value = json.loads(target.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            # An old unbound key gives no evidence of the provider it belongs to.
            return {}
        if isinstance(value, dict) and value.get("format") == "yuecang-provider-keys/v1" and isinstance(value.get("keys"), dict):
            return value["keys"]
        return {}

    def _write_provider_keys(self, keys):
        target = self.root / "provider-key"
        if linked(target):
            raise DomainError("linked_key", "模型凭据文件不能是链接")
        if not keys:
            target.unlink(missing_ok=True)
            return
        temp = self.root / (".provider-key-" + uid())
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(canonical({"format": "yuecang-provider-keys/v1", "keys": keys}))
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp, target)
        finally:
            temp.unlink(missing_ok=True)

    @staticmethod
    def _stored_settings(db):
        return json.loads(db.execute("SELECT value FROM meta WHERE key='settings'").fetchone()[0])

    def settings(self, private=False, *, db=None):
        value = self._stored_settings(db) if db is not None else json.loads(self.meta("settings"))
        ai = value["ai"]
        credential = ai.pop("credential_id", None)
        ai.pop("api_key", None)
        ai["configured"] = bool(ai.get("endpoint") and ai.get("model"))
        entry = self._provider_keys().get(credential) if credential or private else None
        key = entry.get("key", "") if isinstance(entry, dict) and entry.get("endpoint") == ai.get("endpoint") else ""
        ai["has_api_key"] = bool(key)
        if private:
            ai["api_key"] = key
        return value

    def save_settings(self, payload):
        from yuecang.model_provider import provider_endpoint

        allowed = {"ai": {"endpoint", "model", "token_budget", "max_output_tokens", "api_key"},
                   "storage": {"temporary_bytes", "minimum_free_bytes"}}
        if (not isinstance(payload, dict) or set(payload) - set(allowed)
                or any(not isinstance(fields, dict) or set(fields) - allowed[section]
                       for section, fields in payload.items())):
            raise DomainError("settings", "设置必须为对象，且只能包含已知字段")
        changes = payload.get("ai", {})
        key = changes.get("api_key", "")
        if not isinstance(key, str) or len(key) > 8192 or any(not 33 <= ord(c) <= 126 for c in key):
            raise DomainError("settings", "模型密钥格式不正确")
        with self.transaction() as db:
            current = self._stored_settings(db)
            ai = current["ai"]
            old_endpoint = ai.get("endpoint")
            ai.update({field: value for field, value in changes.items() if field != "api_key"})
            current["storage"].update(payload.get("storage", {}))
            endpoint = ai.get("endpoint")
            if not isinstance(endpoint, str) or endpoint:
                try:
                    provider_endpoint(endpoint)
                except ValueError:
                    raise DomainError("endpoint", "模型服务应使用有效的 HTTPS 或本机 HTTP 地址，且地址中不能包含登录凭据或片段") from None
            model = ai.get("model")
            if not isinstance(model, str) or len(model) > 512 or any(ord(c) < 32 for c in model):
                raise DomainError("settings", "模型名称格式不正确")
            if any(type(ai.get(field)) is not int or ai[field] < 1 for field in ("token_budget", "max_output_tokens")):
                raise DomainError("budget", "模型预算必须为正整数")
            if any(type(value) is not int or value < 0 for value in current["storage"].values()):
                raise DomainError("budget", "空间预算必须为非负整数")
            credentials_changed = "api_key" in changes or endpoint != old_endpoint
            if credentials_changed:
                previous = ai.pop("credential_id", None)
                keys = self._provider_keys()
                if key:
                    if not endpoint:
                        raise DomainError("endpoint", "保存模型密钥前请填写服务地址")
                    retained = {previous: keys[previous]} if previous in keys else {}
                    credential = uid()
                    # Stage both generations until the database selects the new
                    # credential. On rollback the old generation still works.
                    self._write_provider_keys({**retained, credential: {"endpoint": endpoint, "key": key}})
                    ai["credential_id"] = credential
            db.execute("UPDATE meta SET value=? WHERE key='settings'", (canonical(current),))
            self.event(db, "settings.updated", "project")
        if credentials_changed:
            try:
                with self.transaction() as db:
                    selected = self._stored_settings(db)["ai"].get("credential_id")
                    keys = self._provider_keys()
                    self._write_provider_keys({selected: keys[selected]} if selected in keys else {})
            except (OSError, sqlite3.Error):
                # A stale file entry cannot be used without the database id.
                # The next credential update removes it.
                pass
        return self.settings()

    def object_path(self, sha: str) -> Path:
        if not isinstance(sha, str) or len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
            raise DomainError("object_hash", "非法内容对象标识")
        path = self.root / "objects" / sha[:2] / sha
        if linked(path.parent.parent) or linked(path.parent) or linked(path):
            raise DomainError("linked_object", "内容对象不能是链接")
        return path

    def put_stream(self, stream, kind="content", *, owner="write", max_bytes=None, reservation=None):
        limit = self.settings()["storage"]["temporary_bytes"] if max_bytes is None else max_bytes
        own_reservation = reservation is None
        reservation = reservation or uid()
        if own_reservation:
            if owner == "write":
                from ..jobs import process_reservation_owner
                owner = process_reservation_owner()
            self.reserve(reservation, 0, owner)
        else:
            self.check_reservation(reservation, limit, owner)
        temp = self.root / "tmp" / (uid() + ".partial")
        h, size = hashlib.sha256(), 0
        temporary_token = None
        try:
            with temp.open("xb") as out:
                owner_parts = owner.split(":")
                if len(owner_parts) == 2 and all(len(part) == 32 and all(c in "0123456789abcdef" for c in part) for part in owner_parts):
                    from .maintenance import register_temporary
                    temporary_token = register_temporary(self, temp, owner_parts[0])
                while True:
                    chunk = stream.read(1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > limit:
                        raise DomainError("space_budget", "文件超过本项目临时空间预算，可在设置中调整", 413)
                    if own_reservation:
                        self.reserve(reservation, size, owner)
                    else:
                        self.check_reservation(reservation, size, owner, additional_bytes=len(chunk))
                    out.write(chunk)
                    h.update(chunk)
                out.flush()
                os.fsync(out.fileno())
            sha = h.hexdigest()
            target = self.object_path(sha)
            target.parent.mkdir(exist_ok=True)
            try:
                os.link(temp, target)
            except FileExistsError:
                if target.stat().st_size != size or self.hash_file(target) != sha:
                    raise DomainError("corrupt_object", "已有内容对象校验失败")
            except OSError:
                # Both paths are in the same validated project: rename is atomic.
                if target.exists() and self.hash_file(target) != sha:
                    raise DomainError("corrupt_object", "已有内容对象校验失败")
                os.replace(temp, target)
            with self.transaction() as db:
                db.execute("INSERT OR IGNORE INTO objects VALUES(?,?,?,?)", (sha, size, kind, time.time()))
            return sha
        finally:
            try:
                temp.unlink(missing_ok=True)
                if temporary_token:
                    from .maintenance import forget_temporary
                    forget_temporary(self, temporary_token)
            finally:
                if own_reservation:
                    self.release_reservation(reservation, owner)

    def put_bytes(self, payload: bytes, kind="content", *, owner="write"):
        import io
        return self.put_stream(io.BytesIO(payload), kind, owner=owner)

    def put_json(self, value, kind="json", *, owner="write"):
        return self.put_bytes(canonical(value).encode("utf-8"), kind, owner=owner)

    def read_json(self, sha):
        p = self.object_path(sha)
        raw = p.read_bytes()
        if hashlib.sha256(raw).hexdigest() != sha:
            raise DomainError("corrupt_object", "内容对象哈希不匹配")
        return json.loads(raw)

    @staticmethod
    def hash_file(path):
        h = hashlib.sha256()
        with Path(path).open("rb") as f:
            for part in iter(lambda: f.read(1024 * 1024), b""):
                h.update(part)
        return h.hexdigest()

    def reserve(self, reservation, size, owner):
        if type(size) is not int or size < 0:
            raise DomainError("reservation", "空间预留必须为非负整数字节")
        settings = self.settings()["storage"]
        with self.transaction() as db:
            current = db.execute("SELECT bytes,owner FROM reservations WHERE id=?", (reservation,)).fetchone()
            if current and current["owner"] != owner:
                raise DomainError("reservation_owner", "空间预留不属于当前任务", 409)
            total = db.execute("SELECT coalesce(sum(bytes),0) FROM reservations WHERE id<>?", (reservation,)).fetchone()[0]
            if total + size > settings["temporary_bytes"]:
                raise DomainError("space_budget", "并发任务已达到项目临时空间上限", 507)
            # Conservative: all claims, including already materialized bytes, must
            # fit the remaining volume. Check while serialized with other claims.
            if (current is None or size > current["bytes"]) and shutil.disk_usage(self.root).free < settings["minimum_free_bytes"] + total + size:
                raise DomainError("disk_space", "磁盘可用空间不足，任务已停止新增写入", 507)
            db.execute("INSERT INTO reservations VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET bytes=excluded.bytes", (reservation, "temporary", size, owner, time.time()))

    def check_reservation(self, reservation, size, owner, *, additional_bytes=0):
        with self.connect() as db:
            row = db.execute("SELECT bytes,owner FROM reservations WHERE id=?", (reservation,)).fetchone()
        if not row or row["owner"] != owner or row["bytes"] < size:
            raise DomainError("reservation", "写入没有有效空间预留", 409)
        if shutil.disk_usage(self.root).free < self.settings()["storage"]["minimum_free_bytes"] + additional_bytes:
            raise DomainError("disk_space", "磁盘可用空间不足，任务已停止新增写入", 507)

    def release_reservation(self, reservation, owner):
        with self.transaction() as db:
            db.execute("DELETE FROM reservations WHERE id=? AND owner=?", (reservation, owner))

    @staticmethod
    def ref(db, owner, owner_id, sha, role):
        db.execute("INSERT OR IGNORE INTO object_refs VALUES(?,?,?,?)", (owner, owner_id, sha, role))

    @staticmethod
    def event(db, kind, object_id, payload=None):
        db.execute("INSERT INTO events(kind,object_id,payload,created) VALUES(?,?,?,?)", (kind, object_id, canonical(payload or {}), time.time()))

    def storage_status(self):
        with self.connect() as db:
            objects = db.execute("SELECT count(*),coalesce(sum(size),0) FROM objects").fetchone()
            reserved = db.execute("SELECT coalesce(sum(bytes),0) FROM reservations").fetchone()[0]
        disk = shutil.disk_usage(self.root)
        return {"object_count": objects[0], "object_bytes": objects[1], "reserved_bytes": reserved, "free_bytes": disk.free, "database_bytes": self.db_path.stat().st_size, "limits": self.settings()["storage"]}

    def row(self, table, identifier, db=None):
        allowed = {"sources", "books", "editions", "revisions", "branches", "review_requests", "proposals", "jobs", "exports"}
        if table not in allowed:
            raise ValueError(table)
        if db is None:
            with self.connect() as connection:
                return self.row(table, identifier, connection)
        if not isinstance(identifier, str) or not identifier:
            raise DomainError("identifier", "对象标识必须为非空文字")
        try:
            identifier.encode("utf-8")
        except UnicodeError as exc:
            raise DomainError("identifier", "对象标识包含无效字符") from exc
        row = db.execute(f"SELECT * FROM {table} WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise DomainError("not_found", "对象不存在", 404)
        return dict(row)
