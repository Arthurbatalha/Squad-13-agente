"""ACO-03: uma ação pendente por conversa, versionada, no SQLite da EST-01.

`ui_sessions.pending_action` guarda a prévia exibida e `action_executions`
guarda o registro da ação. Cada mudança confere conversa, técnico, `action_id`
e versão e atualiza as duas tabelas na mesma transação. Nada grava no GLPI:
`confirm` apenas autoriza a versão exata, para a etapa de execução.
"""

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from src.actions.preparation import PreparedAction
from src.api.schemas import PendingAction, WriteResultReply

# Enquanto houver ação nestes estados, a conversa não aceita outra escrita.
OPEN_STATES = ("pending", "confirmed", "executing")


class ActionError(Exception):
    """`code` segue os códigos de erro do contrato da UI-01."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class PendingActionStore:
    def __init__(self, db_path):
        self._path = Path(db_path)

    @contextmanager
    def _transaction(self):
        conn = sqlite3.connect(self._path, isolation_level=None, timeout=10)
        try:
            # Trava a escrita antes da leitura: duas decisões não se cruzam.
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
        finally:
            conn.close()

    @staticmethod
    def _session(conn, thread_id, staff_user_id):
        row = conn.execute(
            "SELECT character_id, pending_action FROM ui_sessions WHERE thread_id = ?",
            (thread_id,),
        ).fetchone()
        if row is None or row[0] != staff_user_id:
            raise ActionError("session_not_found", "Sessão não encontrada.")
        return PendingAction.model_validate_json(row[1]) if row[1] else None

    @staticmethod
    def _record(conn, thread_id, staff_user_id, action_id):
        row = conn.execute(
            """SELECT version, operation, payload_json, target, status, result_json
               FROM action_executions
               WHERE action_id = ? AND thread_id = ? AND staff_user_id = ?""",
            (action_id, thread_id, staff_user_id),
        ).fetchone()
        if row is None:
            return None
        return {
            "action_id": action_id, "version": row[0], "operation": row[1],
            "payload": json.loads(row[2]), "target": row[3], "status": row[4],
            "result": json.loads(row[5]) if row[5] else None,
        }

    @staticmethod
    def _show(conn, thread_id, action):
        conn.execute(
            """UPDATE ui_sessions SET pending_action = ?,
               updated_at = CURRENT_TIMESTAMP WHERE thread_id = ?""",
            (action.model_dump_json() if action else None, thread_id),
        )

    def _require_current(self, conn, thread_id, staff_user_id, action_id, version):
        pending = self._session(conn, thread_id, staff_user_id)
        if pending is None:
            raise ActionError("no_pending_action", "Não há ação pendente.")
        if pending.action_id != action_id or pending.version != version:
            raise ActionError(
                "stale_action_version",
                "A ação mudou; confirme a prévia mais recente.",
            )
        return pending

    def current(self, thread_id, staff_user_id):
        with self._transaction() as conn:
            return self._session(conn, thread_id, staff_user_id)

    def create(self, thread_id, staff_user_id, prepared: PreparedAction) -> PendingAction:
        if prepared.staff_user_id != staff_user_id:
            raise ActionError("session_not_found", "Sessão não encontrada.")
        with self._transaction() as conn:
            pending = self._session(conn, thread_id, staff_user_id)
            marks = ",".join("?" * len(OPEN_STATES))
            busy = conn.execute(
                f"""SELECT 1 FROM action_executions
                    WHERE thread_id = ? AND status IN ({marks})""",
                (thread_id, *OPEN_STATES),
            ).fetchone()
            if pending is not None or busy:
                raise ActionError(
                    "action_pending", "Já existe uma ação em andamento nesta conversa."
                )
            action = PendingAction(
                action_id=uuid4().hex, version=1, operation=prepared.operation,
                staff_user_id=staff_user_id, payload=prepared.payload,
                preview_text=prepared.preview_text,
            )
            conn.execute(
                """INSERT INTO action_executions
                   (action_id, thread_id, version, operation, payload_json,
                    staff_user_id, target, status)
                   VALUES (?, ?, 1, ?, ?, ?, ?, 'pending')""",
                (action.action_id, thread_id, action.operation,
                 action.payload.model_dump_json(), staff_user_id, prepared.target),
            )
            self._show(conn, thread_id, action)
            return action

    def revise(self, thread_id, staff_user_id, action_id, version,
               prepared: PreparedAction) -> PendingAction:
        """Alteração gera nova versão; a anterior deixa de poder ser confirmada."""
        with self._transaction() as conn:
            pending = self._require_current(
                conn, thread_id, staff_user_id, action_id, version
            )
            if (prepared.operation != pending.operation
                    or prepared.staff_user_id != staff_user_id):
                raise ActionError(
                    "invalid_request", "A edição não pode trocar a operação."
                )
            action = PendingAction(
                action_id=action_id, version=version + 1,
                operation=pending.operation, staff_user_id=staff_user_id,
                payload=prepared.payload, preview_text=prepared.preview_text,
            )
            conn.execute(
                """UPDATE action_executions SET status = 'pending', version = ?, payload_json = ?,
                   target = ?, updated_at = CURRENT_TIMESTAMP WHERE action_id = ?""",
                (action.version, action.payload.model_dump_json(),
                 prepared.target, action_id),
            )
            self._show(conn, thread_id, action)
            return action

    def confirm(self, thread_id, staff_user_id, action_id, version, *, keep_preview=False) -> dict:
        """Autoriza a versão exibida. Repetir devolve o mesmo registro."""
        with self._transaction() as conn:
            self._session(conn, thread_id, staff_user_id)
            record = self._record(conn, thread_id, staff_user_id, action_id)
            if record and record["version"] == version and record["status"] == "confirmed":
                return record
            self._require_current(conn, thread_id, staff_user_id, action_id, version)
            changed = conn.execute(
                """UPDATE action_executions SET status = 'confirmed',
                   updated_at = CURRENT_TIMESTAMP
                   WHERE action_id = ? AND version = ? AND status = 'pending'""",
                (action_id, version),
            ).rowcount
            if changed != 1:
                raise ActionError("no_pending_action", "A ação não está mais pendente.")
            if not keep_preview:
                self._show(conn, thread_id, None)
            return self._record(conn, thread_id, staff_user_id, action_id)

    @staticmethod
    def _cancel(conn, thread_id, action_id, message):
        result = WriteResultReply(action_id=action_id, status="cancelled", message=message)
        conn.execute(
            """UPDATE action_executions SET status = 'cancelled', result_json = ?,
               updated_at = CURRENT_TIMESTAMP WHERE action_id = ?""",
            (result.model_dump_json(), action_id),
        )
        conn.execute(
            """UPDATE ui_sessions SET pending_action = NULL, last_write_result = ?,
               updated_at = CURRENT_TIMESTAMP WHERE thread_id = ?""",
            (result.model_dump_json(), thread_id),
        )
        return result

    def cancel(self, thread_id, staff_user_id, action_id, version) -> WriteResultReply:
        with self._transaction() as conn:
            self._session(conn, thread_id, staff_user_id)
            record = self._record(conn, thread_id, staff_user_id, action_id)
            if record and record["version"] == version and record["status"] == "cancelled":
                return WriteResultReply.model_validate(record["result"])
            self._require_current(conn, thread_id, staff_user_id, action_id, version)
            return self._cancel(conn, thread_id, action_id,
                                "Ação cancelada. Nada foi gravado.")

    def invalidate(self, thread_id) -> None:
        """Troca de identidade: revoga o que ainda não começou a executar.

        Deve ser chamado antes de `switch_ui_session`, que apaga a linha da sessão.
        """
        with self._transaction() as conn:
            rows = conn.execute(
                """SELECT action_id FROM action_executions
                   WHERE thread_id = ? AND status IN ('pending', 'confirmed')""",
                (thread_id,),
            ).fetchall()
            for (action_id,) in rows:
                self._cancel(conn, thread_id, action_id,
                             "Autorização invalidada pela troca de técnico.")
