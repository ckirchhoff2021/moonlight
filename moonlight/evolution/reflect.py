"""L1 Experience & Memory Reflection with snapshot-backed apply and rollback."""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from moonlight.config import MoonlightConfig, MoonlightPaths, load_config, redact_secrets
from moonlight.memory.manager import MemoryManager
from moonlight.storage.db import EvolutionProposalRecord, MessageRecord, Storage, TraceRecord

SummarizerFn = Callable[[str, list[MessageRecord], list[TraceRecord]], list[dict[str, Any]]]

_PREFERENCE_MARKERS = (
    "以后",
    "记住",
    "偏好",
    "不要",
    "请总是",
    "always ",
    "never ",
    "prefer ",
    "remember ",
    "don't ",
    "do not ",
)
_CORRECTION_MARKERS = (
    "错了",
    "不对",
    "应该",
    "改成",
    "修复",
    "instead",
    "wrong",
    "actually",
    "fix ",
)


class L1Reflector:
    """Extracts structured L1 lessons from session history into pending evolution proposals."""

    def __init__(
        self,
        storage: Storage,
        memory_manager: MemoryManager | None = None,
        *,
        config: MoonlightConfig | None = None,
        paths: MoonlightPaths | None = None,
    ) -> None:
        self.storage = storage
        self.paths = paths or MoonlightPaths.from_env()
        self.config = config or load_config(paths=self.paths, readonly=True)
        self.memory = memory_manager or MemoryManager(
            storage, config=self.config, paths=self.paths
        )

    def _snapshots_dir(self, proposal_id: str) -> Path:
        return self.paths.evolution_dir / "snapshots" / proposal_id

    def _redact(self, text: str) -> str:
        secrets = self.config.get_secret_values(paths=self.paths)
        return redact_secrets(text, secrets)

    def _offline_extract_lessons(
        self,
        session_id: str,
        cwd: str,
        messages: list[MessageRecord],
        traces: list[TraceRecord],
    ) -> list[dict[str, Any]]:
        lessons: list[dict[str, Any]] = []
        seen_titles: set[str] = set()

        # 1. Scan traces for errors or negative feedback
        for tr in traces:
            if tr.errors or tr.feedback == -1:
                err_summary = "; ".join(tr.errors[:2]) if tr.errors else "Negative user feedback"
                title = f"Avoid pitfall in {tr.skill_name or 'session turn'}"
                if title not in seen_titles:
                    seen_titles.add(title)
                    lessons.append(
                        {
                            "trigger": f"Running skill/workflow `{tr.skill_name or 'general'}` in {cwd}",
                            "correct_action": "Validate preconditions & inspect tool outputs before proceeding",
                            "pitfall": err_summary,
                            "target_layer": "episodic",
                            "title": title,
                            "content": (
                                f"Trigger: {tr.skill_name or 'general'} task\n"
                                f"Pitfall: {err_summary}\n"
                                f"Correct Action: Check tool parameters and verify environment readiness first."
                            ),
                            "confidence": 0.85,
                        }
                    )

        # 2. Scan user messages for explicit preferences or corrections
        for idx, msg in enumerate(messages):
            if msg.role != "user" or not msg.content.strip():
                continue
            low = msg.content.lower()
            if any(m in low for m in _PREFERENCE_MARKERS):
                snippet = msg.content.strip().splitlines()[0][:120]
                title = f"User preference: {snippet[:48]}"
                if title not in seen_titles:
                    seen_titles.add(title)
                    lessons.append(
                        {
                            "trigger": "Future sessions for this user",
                            "correct_action": snippet,
                            "pitfall": "Ignoring explicit user preference",
                            "target_layer": "user_profile",
                            "title": title,
                            "content": f"- {snippet}",
                            "confidence": 0.9,
                        }
                    )
            elif any(m in low for m in _CORRECTION_MARKERS):
                prev_assistant = ""
                if idx > 0 and messages[idx - 1].role == "assistant":
                    prev_assistant = messages[idx - 1].content.strip().splitlines()[0][:100]
                snippet = msg.content.strip().splitlines()[0][:140]
                title = f"Correction rule: {snippet[:44]}"
                if title not in seen_titles:
                    seen_titles.add(title)
                    lessons.append(
                        {
                            "trigger": f"Context in {cwd}",
                            "correct_action": snippet,
                            "pitfall": prev_assistant or "Previous approach rejected by user",
                            "target_layer": "episodic",
                            "title": title,
                            "content": (
                                f"Trigger: Similar task in {cwd}\n"
                                f"Pitfall: {prev_assistant or 'Prior attempt needed correction'}\n"
                                f"Correct Action: {snippet}"
                            ),
                            "confidence": 0.88,
                        }
                    )

        # 3. Fallback general summary lesson if session has activity
        if not lessons and messages:
            user_msgs = [m.content.strip() for m in messages if m.role == "user" and m.content.strip()]
            first_goal = user_msgs[0].splitlines()[0][:100] if user_msgs else "Session execution"
            lessons.append(
                {
                    "trigger": f"Tasks similar to: {first_goal}",
                    "correct_action": "Follow verified steps from this session",
                    "pitfall": "Repeating unnecessary exploration",
                    "target_layer": "episodic",
                    "title": f"Session insight: {first_goal[:48]}",
                    "content": (
                        f"Trigger: {first_goal}\n"
                        f"Correct Action: Completed across {len(messages)} messages in {cwd}."
                    ),
                    "confidence": 0.72,
                }
            )
        return lessons

    def reflect_session(
        self,
        session_id: str,
        *,
        summarizer: SummarizerFn | None = None,
    ) -> list[EvolutionProposalRecord]:
        """Analyze session messages/traces and emit pending L1 `evolution_proposals`."""
        session = self.storage.get_session(session_id)
        if session is None:
            raise KeyError(f"Session not found: {session_id}")
        messages = self.storage.list_messages(session_id)
        traces = self.storage.list_traces(session_id=session_id)
        if not messages and not traces:
            return []

        raw_lessons = (
            summarizer(session_id, messages, traces)
            if summarizer is not None
            else self._offline_extract_lessons(session_id, session.cwd, messages, traces)
        )

        proposals: list[EvolutionProposalRecord] = []
        for item in raw_lessons:
            target_layer = str(item.get("target_layer") or "episodic")
            if target_layer not in {"episodic", "user_profile", "project"}:
                target_layer = "episodic"

            title = self._redact(str(item.get("title") or "Session Lesson")).strip()
            content = self._redact(str(item.get("content") or item.get("correct_action") or title)).strip()
            trigger = self._redact(str(item.get("trigger") or "")).strip()
            correct_action = self._redact(str(item.get("correct_action") or content)).strip()
            pitfall = self._redact(str(item.get("pitfall") or "")).strip()
            confidence = float(item.get("confidence", 0.85))

            if target_layer == "user_profile":
                target_path = str(self.memory.user_profile_path)
            elif target_layer == "project":
                target_path = str(self.memory.project_memory_paths(session.cwd)["moonlight_memory_md"])
            else:
                target_path = f"memories://episodic/{session_id}"

            diff_text = (
                f"--- a/{target_layer}\n"
                f"+++ b/{target_layer}\n"
                f"@@ L1 Reflection ({title}) @@\n"
                f"+ Trigger: {trigger}\n"
                f"+ Correct Action: {correct_action}\n"
                f"+ Pitfall: {pitfall}\n"
                f"+ Content: {content}"
            )

            lesson_payload = {
                "session_id": session_id,
                "scope_cwd": session.cwd,
                "target_layer": target_layer,
                "title": title,
                "content": content,
                "trigger": trigger,
                "correct_action": correct_action,
                "pitfall": pitfall,
                "confidence": confidence,
            }

            prop = self.storage.create_proposal(
                tier="L1",
                target_type=target_layer,
                target_path=target_path,
                summary=f"[L1 {target_layer}] {title}",
                diff_text=diff_text,
                metrics_before={"messages": len(messages), "traces": len(traces)},
                metrics_after={"lesson": lesson_payload},
            )
            proposals.append(prop)
        return proposals

    def apply_l1_proposal(self, proposal_id: str) -> EvolutionProposalRecord:
        """Snapshot existing target state, apply L1 memory/profile update, and mark approved."""
        prop = self.storage.get_proposal(proposal_id)
        if prop is None:
            raise KeyError(f"Proposal not found: {proposal_id}")
        if prop.tier != "L1":
            raise ValueError(f"Proposal {proposal_id} is tier {prop.tier}, expected L1")
        if prop.status != "pending":
            raise ValueError(f"Proposal {proposal_id} is already {prop.status}")

        lesson = dict(prop.metrics_after.get("lesson") or {})
        target_layer = str(lesson.get("target_layer") or prop.target_type or "episodic")
        title = str(lesson.get("title") or prop.summary)
        content = str(lesson.get("content") or prop.diff_text)
        scope_cwd = str(lesson.get("scope_cwd") or "")
        session_id = lesson.get("session_id")
        confidence = float(lesson.get("confidence", 0.85))

        snap_dir = self._snapshots_dir(proposal_id)
        snap_dir.mkdir(parents=True, exist_ok=True)
        snapshot_meta: dict[str, Any] = {
            "proposal_id": proposal_id,
            "tier": "L1",
            "target_layer": target_layer,
            "target_path": prop.target_path,
            "created_memory_id": None,
            "file_existed": False,
            "previous_file_content": None,
        }

        if target_layer == "user_profile":
            profile_path = self.memory.user_profile_path
            if profile_path.is_file():
                snapshot_meta["file_existed"] = True
                snapshot_meta["previous_file_content"] = profile_path.read_text(encoding="utf-8")
            rec = self.memory.add(
                title=title,
                content=content,
                layer="user_profile",
                scope_cwd=scope_cwd,
                source_session_id=session_id,
                confidence=confidence,
                memory_id=f"l1_{proposal_id[:12]}_{uuid.uuid4().hex[:6]}",
            )
            snapshot_meta["created_memory_id"] = rec.id
        elif target_layer == "project" and scope_cwd:
            mem_path = self.memory.project_memory_paths(scope_cwd)["moonlight_memory_md"]
            if mem_path.is_file():
                snapshot_meta["file_existed"] = True
                snapshot_meta["previous_file_content"] = mem_path.read_text(encoding="utf-8")
            rec = self.memory.add(
                title=title,
                content=content,
                layer="project",
                scope_cwd=scope_cwd,
                source_session_id=session_id,
                confidence=confidence,
                memory_id=f"l1_{proposal_id[:12]}_{uuid.uuid4().hex[:6]}",
            )
            snapshot_meta["created_memory_id"] = rec.id
        else:
            rec = self.memory.add(
                title=title,
                content=content,
                layer="episodic",
                scope_cwd=scope_cwd,
                source_session_id=session_id,
                confidence=confidence,
                memory_id=f"l1_{proposal_id[:12]}_{uuid.uuid4().hex[:6]}",
            )
            snapshot_meta["created_memory_id"] = rec.id

        snap_file = snap_dir / "snapshot.json"
        snap_file.write_text(
            json.dumps(snapshot_meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        updated = self.storage.resolve_proposal(
            proposal_id, status="approved", snapshot_path=str(snap_file)
        )
        assert updated is not None
        return updated

    def rollback_l1_proposal(self, proposal_id: str) -> EvolutionProposalRecord:
        """Restore target file and remove created episodic record using saved snapshot."""
        prop = self.storage.get_proposal(proposal_id)
        if prop is None:
            raise KeyError(f"Proposal not found: {proposal_id}")
        if prop.status != "approved":
            raise ValueError(f"Only approved proposals can be rolled back (status={prop.status})")
        if not prop.snapshot_path or not Path(prop.snapshot_path).is_file():
            raise FileNotFoundError(f"Snapshot missing for proposal {proposal_id}")

        snap = json.loads(Path(prop.snapshot_path).read_text(encoding="utf-8"))
        created_mid = snap.get("created_memory_id")
        if created_mid:
            self.memory.delete(str(created_mid))

        target_layer = snap.get("target_layer")
        target_path_str = snap.get("target_path")
        if target_layer in {"user_profile", "project"} and target_path_str:
            target_path = Path(target_path_str)
            if snap.get("file_existed"):
                target_path.parent.mkdir(parents=True, exist_ok=True)
                target_path.write_text(snap.get("previous_file_content") or "", encoding="utf-8")
            elif target_path.exists():
                target_path.unlink()

        updated = self.storage.resolve_proposal(proposal_id, status="rolled_back")
        assert updated is not None
        return updated


def sanitize_slug(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", value).strip("-") or "item"
