import time
from collections import defaultdict, deque

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.utils import timezone

from . import services
from .models import Participant, Presentation, Slide


RATE_LIMIT_MESSAGES = 20   # audience messages allowed ...
RATE_LIMIT_SECONDS = 10    # ... per this many seconds on one connection

# Track active connected channel names per presentation id
PRESENCE = defaultdict(set)


class PollConsumer(AsyncJsonWebsocketConsumer):
    """One WebSocket per browser. Presenter and audience share one group per presentation.

    Server -> client
      {"type": "state", ..., "mine": {...}}       full state (connect, slide change, lock)
      {"type": "results", "slide_id", "results"}   new results for a slide
      {"type": "answered", "slide_id", "mine"}     confirmation to the person who answered
      {"type": "nickname", "nickname"}             confirmation of a nickname
      {"type": "error", "code"}

    Client -> server
      {"type": "answer", "slide_id", "option_id" | "value" | "text"}      (audience)
      {"type": "set_nickname", "nickname"}                                  (audience)
      {"type": "next" | "prev" | "toggle_voting"}                           (presenter only)
    """

    async def connect(self):
        self.code = self.scope["url_route"]["kwargs"]["code"]
        info = await self.load_info()
        if info is None:
            await self.close()
            return
        self.presentation_id, self.is_presenter, self.pid = info
        self.group = services.group_name(self.presentation_id)
        self.ip_hash = services.hash_ip(services.client_ip(self.scope))
        self.recent = deque()

        PRESENCE[self.presentation_id].add(self.channel_name)
        await self.channel_layer.group_add(self.group, self.channel_name)
        await self.accept()
        await self.send_json(await self.with_mine(self.view(await self.get_state())))

    def view(self, state):
        return state if self.is_presenter else services.audience_view(state)

    async def disconnect(self, code):
        if hasattr(self, "presentation_id"):
            PRESENCE[self.presentation_id].discard(self.channel_name)
            if not PRESENCE[self.presentation_id]:
                PRESENCE.pop(self.presentation_id, None)
            group = getattr(self, "group", None)
            if group:
                await self.channel_layer.group_discard(group, self.channel_name)

    # ---- incoming ---------------------------------------------------------
    async def receive_json(self, content, **kwargs):
        if not isinstance(content, dict):
            return
        kind = content.get("type")
        if kind == "ping":
            await self.send_json({"type": "pong"})
            return
        if not self.is_presenter and self.rate_limited():
            await self.send_json({"type": "error", "code": "slow_down"})
            return
        if kind == "answer":
            await self.handle_answer(content)
        elif kind == "set_nickname":
            await self.handle_nickname(content)
        elif kind == "presence" and self.is_presenter:
            await self.send_json({"type": "presence", "count": max(len(PRESENCE.get(self.presentation_id, ())), 1)})
        elif kind == "start" and self.is_presenter:
            state = await self.set_status(Presentation.LIVE)
            await self.channel_layer.group_send(self.group, {"type": "push", "payload": state})
        elif kind in ("next", "prev", "toggle_voting") and self.is_presenter:
            state = await self.apply_nav(kind)
            await self.channel_layer.group_send(self.group, {"type": "push", "payload": state})
        elif kind == "timer" and self.is_presenter:
            await self.channel_layer.group_send(
                self.group,
                {
                    "type": "push",
                    "payload": {
                        "type": "timer",
                        "action": content.get("action", "start"),
                        "duration": int(content.get("duration", 30)),
                        "timestamp": time.time(),
                    },
                },
            )
        elif kind == "reaction":
            emoji = str(content.get("emoji", "❤️"))[:4]
            await self.channel_layer.group_send(
                self.group,
                {
                    "type": "push",
                    "payload": {
                        "type": "reaction",
                        "emoji": emoji,
                        "id": f"r_{int(time.time() * 1000)}",
                    },
                },
            )
        elif kind == "toggle_results" and self.is_presenter:
            await self.channel_layer.group_send(
                self.group,
                {"type": "push", "payload": {"type": "toggle_results", "hidden": content.get("hidden", True)}},
            )
        elif kind == "toggle_leaderboard" and self.is_presenter:
            board = await self.get_leaderboard_data()
            await self.channel_layer.group_send(
                self.group,
                {"type": "push", "payload": {"type": "toggle_leaderboard", "leaderboard": board, "visible": content.get("visible", True)}},
            )
        elif kind == "end_presentation" and self.is_presenter:
            state = await self.set_status(Presentation.ENDED)
            await self.channel_layer.group_send(self.group, {"type": "push", "payload": state})
        elif kind == "qa_action" and self.is_presenter:
            slide_id = content.get("slide_id")
            qid = content.get("question_id")
            action = content.get("action")
            if slide_id and qid and action:
                await self.do_qa_action(slide_id, qid, action)
                payload = {
                    "type": "results",
                    "slide_id": slide_id,
                    "results": await self.get_results(slide_id),
                }
                await self.channel_layer.group_send(self.group, {"type": "push", "payload": payload})

    def rate_limited(self):
        """Simple sliding window: protects the server from scripts spamming messages."""
        now = time.monotonic()
        while self.recent and now - self.recent[0] > RATE_LIMIT_SECONDS:
            self.recent.popleft()
        if len(self.recent) >= RATE_LIMIT_MESSAGES:
            return True
        self.recent.append(now)
        return False

    async def handle_answer(self, content):
        result = await self.save_answer(content)
        if "error" in result:
            await self.send_json({"type": "error", "code": result["error"]})
            return
        slide_id = result["slide_id"]
        await self.send_json(
            {"type": "answered", "slide_id": slide_id, "mine": await self.get_mine(slide_id)}
        )
        if result.get("broadcast"):
            payload = {
                "type": "results",
                "slide_id": slide_id,
                "results": await self.get_results(slide_id),
            }
            await self.channel_layer.group_send(self.group, {"type": "push", "payload": payload})

    async def handle_nickname(self, content):
        name = " ".join(str(content.get("nickname", "")).split())[:24]
        if not name or not self.pid:
            return
        if services.is_blocked(name):
            name = "Guest"
        await self.save_nickname(name)
        await self.send_json({"type": "nickname", "nickname": name})

    # ---- group message handler (runs for every member of the group) --------
    async def push(self, event):
        payload = event["payload"]
        if payload.get("type") == "state":
            payload = dict(payload)
            slide = payload.get("slide")
            if slide is not None:
                slide = dict(slide)
                if not self.is_presenter and slide.get("voting_open"):
                    slide["results"] = services.masked_results_data(slide["results"])
                payload["slide"] = slide
            payload = await self.with_mine(self.view(payload))
        await self.send_json(payload)

    async def with_mine(self, state):
        slide = state.get("slide")
        mine = await self.get_mine(slide["id"] if slide else None)
        if slide and slide.get("type") == "quiz" and not slide.get("voting_open") and self.pid:
            rank, players, moved = await self.get_rank_info(slide["id"])
            mine = {**mine, "rank": rank, "players": players, "rank_delta": moved}
        if state.get("ended") and state.get("has_quiz") and self.pid:
            rank, players = await self.get_rank()
            mine = {**mine, "rank": rank, "players": players}
        return {**state, "mine": mine}

    # ---- database helpers (each runs in a worker thread) -------------------
    @database_sync_to_async
    def load_info(self):
        presentation = Presentation.objects.filter(join_code=self.code).first()
        if presentation is None:
            return None
        user = self.scope.get("user")
        is_owner = bool(user and user.is_authenticated and user.id == presentation.owner_id)

        # Check for remote presenter token in query parameters
        from urllib.parse import parse_qs
        query_string = self.scope.get("query_string", b"").decode("utf-8")
        params = parse_qs(query_string)
        token = params.get("token", [None])[0]
        is_remote = bool(token and services.verify_remote_token(token, presentation.id))

        is_presenter = is_owner or is_remote
        session = self.scope.get("session")
        pid = session.get("pid") if session is not None else None
        return presentation.id, is_presenter, pid

    @database_sync_to_async
    def get_state(self):
        state = services.build_state(
            Presentation.objects.get(id=self.presentation_id),
            is_presenter=self.is_presenter,
        )
        state["presence"] = max(len(PRESENCE.get(self.presentation_id, ())), 1)
        return state

    @database_sync_to_async
    def get_mine(self, slide_id):
        return services.mine_for(self.presentation_id, self.pid, slide_id)

    @database_sync_to_async
    def get_rank_info(self, slide_id):
        return services.rank_info(self.presentation_id, self.pid, exclude_slide_id=slide_id)

    @database_sync_to_async
    def get_rank(self):
        return services.rank_for(self.presentation_id, self.pid)

    @database_sync_to_async
    def get_leaderboard_data(self):
        presentation = Presentation.objects.get(id=self.presentation_id)
        board = services.leaderboard(presentation, limit=10)
        for i, row in enumerate(board, start=1):
            row["rank"] = i
        return board

    @database_sync_to_async
    def get_results(self, slide_id):
        return services.results_data(Slide.objects.get(id=slide_id))

    @database_sync_to_async
    def save_answer(self, content):
        return services.save_answer(self.presentation_id, self.pid, content, self.ip_hash)

    @database_sync_to_async
    def save_nickname(self, name):
        Participant.objects.update_or_create(
            presentation_id=self.presentation_id, pid=self.pid, defaults={"nickname": name}
        )

    @database_sync_to_async
    def set_status(self, status):
        presentation = Presentation.objects.get(id=self.presentation_id)
        presentation.session_status = status
        presentation.save(update_fields=["session_status"])
        if status == Presentation.LIVE:
            slide, _, _ = services.current_slide(presentation)
            if slide is not None:
                slide.opened_at = timezone.now()  # quiz speed bonus starts now
                slide.save(update_fields=["opened_at"])
        state = services.build_state(presentation, is_presenter=True)
        state["presence"] = max(len(PRESENCE.get(self.presentation_id, ())), 1)
        return state

    @database_sync_to_async
    def apply_nav(self, action):
        presentation = Presentation.objects.get(id=self.presentation_id)
        slide, total, index = services.current_slide(presentation)
        if action in ("next", "prev") and total:
            new_index = min(max(index + (1 if action == "next" else -1), 0), total - 1)
            if new_index != index:
                presentation.current_index = new_index
                presentation.save(update_fields=["current_index"])
                new_slide, _, _ = services.current_slide(presentation)
                new_slide.opened_at = timezone.now()  # quiz speed bonus starts now
                new_slide.save(update_fields=["opened_at"])
        elif action == "toggle_voting" and slide is not None:
            slide.voting_open = not slide.voting_open
            slide.save(update_fields=["voting_open"])
        return services.build_state(presentation, is_presenter=True)

    @database_sync_to_async
    def do_qa_action(self, slide_id, qid, action):
        slide = Slide.objects.filter(id=slide_id, presentation_id=self.presentation_id).first()
        if slide:
            services.qa_moderate(slide, qid, action)
