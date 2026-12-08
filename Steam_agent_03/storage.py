"""SQLite task/profile persistence with atomic optimistic concurrency checks."""

from __future__ import annotations

import json
from contextlib import contextmanager
from dataclasses import fields, is_dataclass
from pathlib import Path
import sqlite3

from schemas import TaskState, UserProfile, utc_now


class StateConflictError(RuntimeError):
    pass


def _encode_dataclass(value):
    # JSON already walks nested values, so avoid copying the whole task first.
    if is_dataclass(value) and not isinstance(value, type):
        return {item.name: getattr(value, item.name) for item in fields(value)}
    raise TypeError(f"{type(value).__name__} is not JSON serializable")


def _decode_profile(row) -> UserProfile | None:
    if row is None or row[2] is None:
        return None
    data = json.loads(row[2])
    data.update(user_id=row[0], version=row[1], updated_at=row[3])
    return UserProfile.from_dict(data)


class Storage:
    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY, user_id TEXT NOT NULL,
                    version INTEGER NOT NULL, state_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS user_profiles (
                    user_id TEXT PRIMARY KEY,
                    version INTEGER NOT NULL,
                    profile_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.db_path, timeout=10)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def get_task(self, task_id: str, user_id: str | None = None) -> TaskState | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT user_id, state_json FROM tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
        if row is None or (user_id is not None and row[0] != user_id):
            return None
        return TaskState.from_dict(json.loads(row[1]))

    def get_profile(self, user_id: str) -> UserProfile | None:
        """Return only the requested user's profile; reading never creates a row."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT user_id, version, profile_json, updated_at "
                "FROM user_profiles WHERE user_id = ?", (user_id,)
            ).fetchone()
        return _decode_profile(row)

    def get_task_context(self, task_id: str, user_id: str) -> tuple[TaskState | None, UserProfile | None]:
        """Read an owned task and its optional profile in the same SQLite snapshot."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT t.user_id, CASE WHEN t.user_id = ? THEN t.state_json END, "
                "p.user_id, p.version, p.profile_json, p.updated_at "
                "FROM tasks AS t LEFT JOIN user_profiles AS p "
                "ON p.user_id = t.user_id AND p.user_id = ? WHERE t.task_id = ?",
                (user_id, user_id, task_id),
            ).fetchone()
        if row is None:
            return None, None
        if row[0] != user_id:
            raise PermissionError("不能访问其他用户的任务。")
        return TaskState.from_dict(json.loads(row[1])), _decode_profile(row[2:])

    def save_task(
        self, state: TaskState, expected_version: int | None = None, *,
        profile: UserProfile | None = None,
        expected_profile_version: int | None = None,
    ) -> None:
        """Save a task and an optional profile in the same transaction.

        ``expected_version=None`` retains the legacy new-task insert behavior.
        For a supplied profile, ``expected_profile_version=None`` means that no
        profile may exist yet. Existing-profile writes must advance its version
        by one and match the stored version. Any conflict rolls back both writes.
        Task-only calls never create or change a profile.
        """
        serialized = json.dumps(state, default=_encode_dataclass, ensure_ascii=False, separators=(",", ":"))
        normalized_profile = None
        profile_json = None
        profile_updated_at = None
        if profile is not None:
            if profile.user_id != state.user_id:
                raise PermissionError("不能为其他用户保存偏好档案。")
            normalized_profile = UserProfile.from_dict(profile.to_dict())
            if type(normalized_profile.version) is not int or normalized_profile.version < 0:
                raise ValueError("档案版本必须为非负整数。")
            if expected_profile_version is not None:
                if type(expected_profile_version) is not int or expected_profile_version < 0:
                    raise ValueError("预期档案版本必须为非负整数。")
                if normalized_profile.version != expected_profile_version + 1:
                    raise ValueError("更新偏好档案时必须将版本递增一次。")
            profile_updated_at = normalized_profile.updated_at or utc_now()
            data = normalized_profile.to_dict()
            data["updated_at"] = profile_updated_at
            profile_json = json.dumps(data, ensure_ascii=False)

        with self._connect() as connection:
            if expected_version is None:
                connection.execute(
                    "INSERT INTO tasks VALUES (?, ?, ?, ?, ?)",
                    (state.task_id, state.user_id, state.version, serialized, utc_now()),
                )
            else:
                cursor = connection.execute(
                    "UPDATE tasks SET version=?, state_json=?, updated_at=? "
                    "WHERE task_id=? AND user_id=? AND version=?",
                    (state.version, serialized, utc_now(), state.task_id, state.user_id, expected_version),
                )
                if cursor.rowcount != 1:
                    raise StateConflictError("任务已被其他请求修改，请刷新后重试。")
            if normalized_profile is not None:
                if expected_profile_version is None:
                    try:
                        connection.execute(
                            "INSERT INTO user_profiles (user_id, version, profile_json, updated_at) "
                            "VALUES (?, ?, ?, ?)",
                            (normalized_profile.user_id, normalized_profile.version,
                             profile_json, profile_updated_at),
                        )
                    except sqlite3.IntegrityError:
                        raise StateConflictError("偏好档案已被其他请求创建，请刷新后重试。") from None
                else:
                    cursor = connection.execute(
                        "UPDATE user_profiles SET version=?, profile_json=?, updated_at=? "
                        "WHERE user_id=? AND version=?",
                        (normalized_profile.version, profile_json, profile_updated_at,
                         normalized_profile.user_id, expected_profile_version),
                    )
                    if cursor.rowcount != 1:
                        raise StateConflictError("偏好档案已被其他请求修改，请刷新后重试。")
