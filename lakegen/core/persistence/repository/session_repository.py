from __future__ import annotations

from collections.abc import Mapping, Sequence

from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row

from lakegen.core.error.base import BaseError
from lakegen.core.error.code import ErrorCode
from lakegen.core.persistence.repository.base import Repository


class SessionRepository(Repository):
    def create(self, data: Mapping[str, object]) -> None:
        payload = dict(data)
        session_id = self._required_string(payload, "id")
        row = {
            "id": session_id,
            "owner_id": self._required_string(payload, "owner_id"),
            "name": payload.get("name"),
            "catalog_name": payload.get("catalog_name"),
            "parent_id": payload.get("parent_id"),
            "system_prompt": payload.get("system_prompt"),
            "compression_prompt": payload.get("compression_prompt"),
            "compression_model": payload.get("compression_model"),
            "prompt_name": payload.get("prompt_name"),
            "model": payload.get("model"),
            "provider": payload.get("provider"),
            "context_window": payload.get("context_window"),
        }

        try:
            self._database.insert("sessions", row)
        except UniqueViolation as error:
            raise BaseError(
                ErrorCode.ALREADY_EXISTS,
                f"Session {session_id!r} already exists.",
            ) from error

    def get(self, identifier: str) -> dict[str, object]:
        row = self._database.fetch_one(
            """
            SELECT id, owner_id, name, catalog_name, parent_id, created_at,
                   system_prompt, compression_prompt, compression_model,
                   prompt_name, model, provider, context_window
            FROM sessions
            WHERE id = %s
            """,
            (identifier,),
        )
        if row is None:
            self._raise_not_found(identifier)
        return row

    def list(
        self,
        identifier: str,
        offset: int | None,
        limit: int | None,
    ) -> list[dict[str, object]]:
        return self._database.fetch_all(
            """
            SELECT id, name, catalog_name, created_at
            FROM sessions
            WHERE owner_id = %s
            ORDER BY created_at DESC, id DESC
            LIMIT %s OFFSET %s
            """,
            (identifier, limit if limit is not None else 100, offset or 0),
        )

    def set_catalog_name(self, session_id: str, catalog_name: str) -> None:
        row = self._database.fetch_one(
            """
            UPDATE sessions
            SET catalog_name = %s
            WHERE id = %s
              AND (catalog_name IS NULL OR catalog_name = %s)
            RETURNING catalog_name
            """,
            (catalog_name, session_id, catalog_name),
        )
        if row is not None:
            return
        existing = self._database.fetch_one(
            "SELECT catalog_name FROM sessions WHERE id = %s",
            (session_id,),
        )
        if existing is None:
            self._raise_not_found(session_id)
        raise BaseError(
            ErrorCode.INVALID_ARGUMENT,
            "Session catalog cannot be changed.",
        )

    def set_name_if_empty(self, session_id: str, name: str) -> str | None:
        """Claim the name only while the session is unnamed.

        Returns the stored name, or ``None`` when the session already had one
        (or no longer exists). The ``name IS NULL`` guard makes the claim
        atomic, so a user rename and the auto-title emitted by the first turn
        cannot overwrite each other.
        """
        row = self._database.fetch_one(
            """
            UPDATE sessions
            SET name = %s
            WHERE id = %s
              AND name IS NULL
            RETURNING name
            """,
            (name, session_id),
        )
        return str(row["name"]) if row is not None else None

    def rename(self, session_id: str, name: str) -> None:
        """Overwrite the session name unconditionally."""
        row = self._database.fetch_one(
            "UPDATE sessions SET name = %s WHERE id = %s RETURNING name",
            (name, session_id),
        )
        if row is None:
            self._raise_not_found(session_id)

    def exists(self, identifier: str) -> bool:
        if not identifier:
            return False
        return (
            self._database.fetch_one(
                "SELECT 1 AS found FROM sessions WHERE id = %s",
                (identifier,),
            )
            is not None
        )

    def list_children(self, session_id: str) -> list[str]:
        rows = self._database.fetch_all(
            """
            SELECT id
            FROM sessions
            WHERE parent_id = %s
            ORDER BY created_at ASC, id ASC
            """,
            (session_id,),
        )
        return [str(row["id"]) for row in rows]

    def list_descendant_ids(self, session_id: str) -> list[str]:
        rows = self._database.fetch_all(
            """
            WITH RECURSIVE subtree AS (
                SELECT id
                FROM sessions
                WHERE parent_id = %s
                UNION ALL
                SELECT child.id
                FROM sessions AS child
                JOIN subtree ON child.parent_id = subtree.id
            )
            SELECT id FROM subtree
            """,
            (session_id,),
        )
        return [str(row["id"]) for row in rows]

    def delete(self, identifiers: str | Sequence[str]) -> None:
        """Delete one or more sessions and their descendants."""
        self.delete_subtree(identifiers)

    def delete_subtree(self, identifiers: str | Sequence[str]) -> list[str]:
        """Delete roots, all descendants, and their turns in one transaction."""
        ids = [identifiers] if isinstance(identifiers, str) else list(identifiers)
        if not ids:
            return []

        with (
            self._database.transaction() as connection,
            connection.cursor(row_factory=dict_row) as cursor,
        ):
            cursor.execute(
                """
                WITH RECURSIVE subtree AS (
                    SELECT id, 0 AS depth
                    FROM sessions
                    WHERE id = ANY(%s)
                    UNION ALL
                    SELECT child.id, subtree.depth + 1
                    FROM sessions AS child
                    JOIN subtree ON child.parent_id = subtree.id
                )
                SELECT id, MIN(depth) AS depth
                FROM subtree
                GROUP BY id
                ORDER BY MIN(depth) DESC, id
                """,
                (ids,),
            )
            rows = cursor.fetchall()
            found_roots = {str(row["id"]) for row in rows if int(row["depth"]) == 0}
            missing = set(ids) - found_roots
            if missing:
                self._raise_not_found(next(iter(missing)))

            subtree_ids = [str(row["id"]) for row in rows]
            self._database.execute(
                "DELETE FROM agent_turns WHERE session_id = ANY(%s)",
                (subtree_ids,),
                connection=connection,
            )

            by_depth: dict[int, list[str]] = {}
            for row in rows:
                by_depth.setdefault(int(row["depth"]), []).append(str(row["id"]))
            deleted: list[str] = []
            for depth in sorted(by_depth, reverse=True):
                cursor.execute(
                    "DELETE FROM sessions WHERE id = ANY(%s) RETURNING id",
                    (by_depth[depth],),
                )
                deleted.extend(str(row["id"]) for row in cursor.fetchall())
            return deleted

    @staticmethod
    def _raise_not_found(identifier: str) -> None:
        raise BaseError(
            ErrorCode.SESSION_NOT_FOUND,
            f"Session {identifier!r} not found.",
        )


session_repository = SessionRepository()
