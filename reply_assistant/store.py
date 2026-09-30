"""Private TTL sessions; SQLite transactions protect revisions and idempotency.

Run workers are in-process (deploy one worker); interrupted jobs are marked failed
on startup. No GM database is accessed. DB contents include private drafts.
"""
from __future__ import annotations

import json
import secrets
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from .context import digest
from .errors import ReplyError


def new_id():
    return uuid.uuid4().hex


class Store:
    def __init__(self, settings, clock=time.time):
        self.settings, self.clock = settings, clock
        if settings.database != ":memory:":
            Path(settings.database).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(settings.database, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY, tenant TEXT, owner TEXT, group_id TEXT,
                composer TEXT, revision INTEGER, created REAL, expires REAL, data TEXT);
            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY, session_id TEXT REFERENCES sessions(id) ON DELETE CASCADE,
                request_id TEXT, request_hash TEXT, revision INTEGER, status TEXT, data TEXT,
                UNIQUE(session_id, request_id));
            CREATE TABLE IF NOT EXISTS feedback (
                run_id TEXT REFERENCES runs(id) ON DELETE CASCADE,
                event_id TEXT, data TEXT, PRIMARY KEY(run_id, event_id));
        """)
        self.lock = threading.RLock()
        with self.db:
            self.db.execute("UPDATE runs SET status='failed', data=? WHERE status IN ('queued','fetching','planning','searching','generating','validating')",
                            (json.dumps({"error": "服务重启，请重新生成"}, ensure_ascii=False),))

    def _prune(self):
        self.db.execute("DELETE FROM sessions WHERE expires<=?", (self.clock(),))

    def _session(self, sid, principal):
        row = self.db.execute("SELECT * FROM sessions WHERE id=? AND tenant=? AND owner=?",
                              (sid, principal.tenant_id, principal.user_id)).fetchone()
        if row is None or row["expires"] <= self.clock():
            raise ReplyError("session_missing", "辅助会话已过期，请重新开始", 404)
        if row["group_id"] not in principal.groups:
            raise ReplyError("forbidden", "群访问权限已失效", 403)
        return {**dict(row), "data": json.loads(row["data"])}

    def create(self, principal, request):
        from .context import authorize
        authorize(principal, request.group_id)
        now, sid = self.clock(), new_id()
        with self.lock, self.db:
            self._prune()
            count = self.db.execute("SELECT count(*) FROM sessions WHERE tenant=? AND owner=?",
                                    (principal.tenant_id, principal.user_id)).fetchone()[0]
            if count >= 40:
                raise ReplyError("session_limit", "辅助会话过多，请关闭旧会话后重试", 429)
            self.db.execute("INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?)",
                (sid, principal.tenant_id, principal.user_id, request.group_id, request.composer_id,
                 0, now, now + self.settings.session_ttl, json.dumps({"anchor": None, "history": [],
                    "workspace_revision": 0, "workspace": self.empty_workspace()})))
            return self._session(sid, principal)

    def session(self, sid, principal):
        with self.lock:
            return self._session(sid, principal)

    @staticmethod
    def empty_workspace():
        return {"editor_text": "", "instruction": "", "mode": "compose", "research": False,
                "target_ids": [], "requirements": [], "selected_run_id": None, "selected_variant_id": None}

    @classmethod
    def workspace(cls, session):
        state = session["data"]
        if "workspace" in state:
            return dict(state["workspace"])
        # Read old stored sessions without rewriting their anchor or history.
        workspace = cls.empty_workspace()
        requests = state.get("user_requests", [])
        if requests:
            workspace.update(editor_text=requests[-1].get("draft", ""),
                             instruction=requests[-1].get("instruction", ""))
        return workspace

    @classmethod
    def workspace_public(cls, session):
        return {"session_id": session["id"], "revision": session["revision"],
                "expires": session["expires"],
                "workspace_revision": session["data"].get("workspace_revision", 0),
                "workspace": cls.workspace(session)}

    def _save_state(self, session, state, *, touch=True):
        expires = min(self.clock() + self.settings.session_ttl,
                      session["created"] + self.settings.max_session_age) if touch else session["expires"]
        self.db.execute("UPDATE sessions SET expires=?,data=? WHERE id=?",
                        (expires, json.dumps(state, ensure_ascii=False), session["id"]))

    @staticmethod
    def _workspace_cas(session, expected):
        if session["data"].get("workspace_revision", 0) != expected:
            raise ReplyError("workspace_conflict", "编辑工作区已更新，请恢复最新版本后重试", 409)
        if session["data"].get("closed"):
            raise ReplyError("draft_unavailable", "上一回复已发送，请开始新的辅助会话", 409)

    def save_workspace(self, sid, principal, request):
        with self.lock, self.db:
            session = self._session(sid, principal)
            self._workspace_cas(session, request.workspace_revision)
            state = session["data"]
            workspace = self.workspace(session)
            workspace.update(request.model_dump(exclude={"workspace_revision"}))
            state.update(workspace=workspace, workspace_revision=request.workspace_revision + 1)
            state.pop("insertion_binding", None)
            self._save_state(session, state)
            return self.workspace_public(self._session(sid, principal))

    def runs(self, sid, principal):
        with self.lock:
            self._session(sid, principal)
            rows = self.db.execute("SELECT * FROM runs WHERE session_id=? ORDER BY revision", (sid,)).fetchall()
            return [{**dict(row), "data": json.loads(row["data"])} for row in rows]

    def bind_selection(self, sid, principal, request):
        with self.lock, self.db:
            session = self._session(sid, principal)
            self._workspace_cas(session, request.workspace_revision)
            run = self.run(request.run_id, principal)
            if run["session_id"] != sid or run["status"] != "completed":
                raise ReplyError("base_unavailable", "所选版本不属于当前编辑会话或不可用", 409)
            self.select_variant(run["data"]["proposal"], request.variant_id)
            state, token = session["data"], secrets.token_urlsafe(32)
            workspace = self.workspace(session)
            workspace.update(selected_run_id=request.run_id,
                             selected_variant_id=request.variant_id or "primary")
            state.update(workspace=workspace, workspace_revision=request.workspace_revision + 1)
            state["insertion_binding"] = {"token_hash": digest(token), "run_id": request.run_id,
                "variant_id": request.variant_id or "primary", "revision": session["revision"],
                "workspace_revision": state["workspace_revision"], "composer_revision": request.composer_revision,
                "expires": min(session["expires"], self.clock() + 120)}
            self._save_state(session, state)
            return {**self.workspace_public(self._session(sid, principal)), "binding_token": token}

    def consume_binding(self, rid, principal, request):
        with self.lock, self.db:
            run = self.run(rid, principal)
            session = self._session(run["session_id"], principal)
            state = session["data"]
            binding = state.get("insertion_binding") or {}
            valid = (not state.get("closed") and binding.get("token_hash") == digest(request.binding_token)
                and binding.get("run_id") == rid
                and binding.get("variant_id") == (request.variant_id or "primary")
                and binding.get("revision") == session["revision"]
                and binding.get("workspace_revision") == state.get("workspace_revision", 0)
                and binding.get("composer_revision") == request.composer_revision
                and binding.get("expires", 0) > self.clock())
            if not valid:
                raise ReplyError("binding_expired", "插入凭据已失效，请重新选择版本后再插入", 409)
            state.pop("insertion_binding", None)
            self._save_state(session, state, touch=False)

    def reserve(self, sid, principal, request):
        request_data = request.model_dump()
        request_hash = digest(request_data)
        with self.lock, self.db:
            session = self._session(sid, principal)
            old = self.db.execute("SELECT * FROM runs WHERE session_id=? AND request_id=?",
                                  (sid, request.request_id)).fetchone()
            if old:
                if old["request_hash"] != request_hash:
                    raise ReplyError("idempotency_conflict", "重复请求的内容不一致", 409)
                return {**dict(old), "data": json.loads(old["data"])}, session, False
            if session["revision"] != request.base_revision:
                raise ReplyError("revision_conflict", "辅助会话已有新版本，请重新开始或恢复最新版本", 409)
            if session["data"].get("closed"):
                raise ReplyError("new_branch_required", "上一回复已发送，请开始新的辅助会话", 409)
            if session["revision"] >= self.settings.max_rounds:
                raise ReplyError("round_limit", "本轮调整较多，请开始新回复", 409)
            anchor = session["data"].get("anchor")
            if anchor and anchor["target_ids"] != request.target_ids:
                raise ReplyError("new_branch_required", "回复对象已改变，请开始新回复", 409)
            if request.base_run_id:
                base = self.run(request.base_run_id, principal)
                if base["session_id"] != sid or base["status"] != "completed":
                    raise ReplyError("base_unavailable", "所选版本不属于当前编辑会话或不可用", 409)
                self.select_variant(base["data"]["proposal"], request.base_variant_id)
            revision, rid = session["revision"] + 1, new_id()
            expires = min(self.clock() + self.settings.session_ttl,
                          session["created"] + self.settings.max_session_age)
            data = {"request": request_data, "metrics": [], "attempts": []}
            state = session["data"]
            if state.get("anchor") is None:
                state["anchor"] = {"mode": request.mode, "target_ids": request.target_ids,
                                   "research": request.research,
                                   "draft": request.draft, "instruction": request.instruction}
            state.setdefault("user_requests", []).append({"draft": request.draft, "instruction": request.instruction,
                "mode": request.mode, "requirements": request.requirements})
            workspace = self.workspace(session)
            # A saved editor buffer may differ from the candidate being revised.
            if not state.get("workspace_revision"):
                workspace["editor_text"] = request.draft
            workspace.update(instruction=request.instruction, mode=request.mode, research=request.research,
                             target_ids=request.target_ids)
            if request.requirements is not None:
                workspace["requirements"] = request.requirements
            state.update(workspace=workspace, workspace_revision=state.get("workspace_revision", 0) + 1)
            state.pop("insertion_binding", None)
            data["workspace_revision"] = state["workspace_revision"]
            self.db.execute("UPDATE sessions SET revision=?,expires=?,data=? WHERE id=?",
                            (revision, expires, json.dumps(state, ensure_ascii=False), sid))
            self.db.execute("INSERT INTO runs VALUES (?,?,?,?,?,?,?)",
                            (rid, sid, request.request_id, request_hash, revision, "queued",
                             json.dumps(data, ensure_ascii=False)))
            return {"id": rid, "session_id": sid, "revision": revision, "status": "queued", "data": data}, session, True

    def run(self, rid, principal):
        with self.lock:
            row = self.db.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
            if row is None:
                raise ReplyError("run_missing", "找不到本次回复", 404)
            self._session(row["session_id"], principal)
            return {**dict(row), "data": json.loads(row["data"])}

    def update(self, rid, status, data):
        with self.lock, self.db:
            row = self.db.execute("SELECT r.status,s.revision,r.revision AS run_revision,s.expires,s.data AS session_data FROM runs r JOIN sessions s ON r.session_id=s.id WHERE r.id=?", (rid,)).fetchone()
            if not row or row["expires"] <= self.clock() or row["status"] in ("cancelled", "superseded"):
                return False
            if json.loads(row["session_data"]).get("closed"):
                self.db.execute("UPDATE runs SET status='cancelled' WHERE id=? AND status IN ('queued','fetching','planning','searching','generating','validating')", (rid,))
                return False
            if row["revision"] != row["run_revision"]:
                self.db.execute("UPDATE runs SET status='superseded' WHERE id=?", (rid,))
                return False
            self.db.execute("UPDATE runs SET status=?,data=? WHERE id=?",
                            (status, json.dumps(data, ensure_ascii=False), rid))
            return True

    def finish(self, rid, principal, data):
        with self.lock, self.db:
            run = self.run(rid, principal)
            session = self._session(run["session_id"], principal)
            if session["data"].get("closed"):
                self.db.execute("UPDATE runs SET status='cancelled' WHERE id=? AND status IN ('queued','fetching','planning','searching','generating','validating')", (rid,))
                return False
            if run["status"] in ("cancelled", "superseded") or session["revision"] != run["revision"]:
                self.db.execute("UPDATE runs SET status='superseded' WHERE id=? AND status!='cancelled'", (rid,))
                return False
            request = data["request"]
            state = session["data"]
            if state.get("anchor") is None:
                state["anchor"] = {"mode": request["mode"], "target_ids": request["target_ids"],
                                   "research": request.get("research", False),
                                   "draft": request["draft"], "instruction": request["instruction"]}
            state["history"].append({"run_id": rid, "revision": run["revision"], "mode": request["mode"],
                                     "draft": request["draft"], "instruction": request["instruction"],
                                     "requirements": request.get("requirements"),
                                     "candidate": data["proposal"], "context_stamp": data["context_stamp"]})
            state["last_dependencies"] = data["dependencies"]
            state["last_acl_stamp"] = data["acl_stamp"]
            if (data["proposal"]["status"] == "draft"
                    and state.get("workspace_revision", 0) == data.get("workspace_revision")):
                workspace = self.workspace(session)
                workspace.update(selected_run_id=rid, selected_variant_id="primary")
                state.update(workspace=workspace, workspace_revision=state.get("workspace_revision", 0) + 1)
                state.pop("insertion_binding", None)
            # max_rounds bounds retained history; never silently summarize user constraints.
            self.db.execute("UPDATE sessions SET data=? WHERE id=?", (json.dumps(state, ensure_ascii=False), session["id"]))
            status = "completed" if data["proposal"]["status"] == "draft" else "needs_input"
            self.db.execute("UPDATE runs SET status=?,data=? WHERE id=?", (status, json.dumps(data, ensure_ascii=False), rid))
            return True

    def cancel(self, rid, principal):
        with self.lock, self.db:
            run = self.run(rid, principal)
            if run["status"] in ("queued", "fetching", "planning", "searching", "generating", "validating"):
                self.db.execute("UPDATE runs SET status='cancelled' WHERE id=?", (rid,))

    def delete(self, sid, principal):
        with self.lock, self.db:
            self._session(sid, principal)
            self.db.execute("DELETE FROM sessions WHERE id=?", (sid,))

    def feedback(self, rid, principal, feedback):
        body = json.dumps(feedback.model_dump(), ensure_ascii=False, sort_keys=True)
        with self.lock, self.db:
            self.run(rid, principal)
            old = self.db.execute("SELECT data FROM feedback WHERE run_id=? AND event_id=?",
                                  (rid, feedback.event_id)).fetchone()
            if old and old[0] != body:
                raise ReplyError("idempotency_conflict", "反馈事件内容不一致", 409)
            self.db.execute("INSERT OR IGNORE INTO feedback VALUES (?,?,?)", (rid, feedback.event_id, body))
            if feedback.kind == "sent":
                run = self.run(rid, principal)
                session = self._session(run["session_id"], principal)
                session["data"]["closed"] = True
                session["data"].pop("insertion_binding", None)
                self.db.execute("UPDATE sessions SET data=? WHERE id=?", (json.dumps(session["data"], ensure_ascii=False), session["id"]))
                self.db.execute("UPDATE runs SET status='cancelled' WHERE session_id=? AND status IN ('queued','fetching','planning','searching','generating','validating')", (session["id"],))

    def close(self):
        self.db.close()

    @staticmethod
    def select_variant(proposal, variant_id):
        if not variant_id or variant_id == "primary":
            return proposal
        for variant in proposal.get("variants", []):
            if variant["id"] == variant_id:
                return variant
        raise ReplyError("variant_missing", "所选风格版本不存在", 422)
