"""Run with:  python manage.py test

Covers answer rules (one vote, closed, quiz points...), permissions, CSV safety,
AI input validation (without calling the real API) and the WebSocket consumer.
"""
import csv
import io
import json
import re
from unittest.mock import patch

from channels.db import database_sync_to_async
from channels.testing import WebsocketCommunicator
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import ai, services
from .consumers import PollConsumer
from .forms import SlideForm
from .models import Participant, Presentation, Response, Slide

User = get_user_model()

IN_MEMORY_LAYER = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}


def make_user(name="host"):
    return User.objects.create_user(name, password="pw-12345-xyz")


def make_presentation(user, **kwargs):
    kwargs.setdefault("session_status", "live")  # most tests exercise a running session
    return Presentation.objects.create(owner=user, title="Demo", **kwargs)


def answer(presentation, pid, slide, **fields):
    return services.save_answer(presentation.id, pid, {"slide_id": slide.id, **fields})


class AnswerRuleTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.p = make_presentation(self.user)
        self.poll = services.create_slide(
            self.p, slide_type=Slide.POLL, question="Favourite?", options=[("A", False), ("B", False)]
        )
        self.opt_a, self.opt_b = list(self.poll.options.all())

    def test_vote_is_counted(self):
        result = answer(self.p, "u1", self.poll, option_id=self.opt_a.id)
        self.assertTrue(result["broadcast"])
        data = services.results_data(self.poll)
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["counts"][str(self.opt_a.id)], 1)

    def test_second_vote_is_rejected(self):
        answer(self.p, "u1", self.poll, option_id=self.opt_a.id)
        result = answer(self.p, "u1", self.poll, option_id=self.opt_b.id)
        self.assertEqual(result, {"error": "already_voted"})
        self.assertEqual(services.results_data(self.poll)["total"], 1)

    def test_closed_voting_is_rejected(self):
        self.poll.voting_open = False
        self.poll.save()
        self.assertEqual(answer(self.p, "u1", self.poll, option_id=self.opt_a.id), {"error": "closed"})

    def test_only_current_slide_accepts_answers(self):
        second = services.create_slide(
            self.p, slide_type=Slide.POLL, question="Next?", options=[("X", False), ("Y", False)]
        )
        option = second.options.first()
        self.assertEqual(answer(self.p, "u1", second, option_id=option.id), {"error": "not_current"})

    def test_option_from_another_question_is_rejected(self):
        other = services.create_slide(
            self.p, slide_type=Slide.POLL, question="Other", options=[("X", False), ("Y", False)]
        )
        foreign = other.options.first()
        self.assertEqual(answer(self.p, "u1", self.poll, option_id=foreign.id), {"error": "bad_request"})

    def test_missing_session_is_rejected(self):
        self.assertEqual(answer(self.p, "", self.poll, option_id=self.opt_a.id), {"error": "no_session"})

    def test_garbage_input_does_not_crash(self):
        for bad in (None, "abc", [], {"x": 1}):
            result = answer(self.p, "u1", self.poll, option_id=bad)
            self.assertEqual(result, {"error": "bad_request"})

    def test_reset_slide_clears_answers(self):
        answer(self.p, "u1", self.poll, option_id=self.opt_a.id)
        services.reset_slide(self.poll)
        self.assertEqual(services.results_data(self.poll)["total"], 0)

    def test_ip_limit(self):
        self.p.max_per_ip = 1
        self.p.save()
        poll = Slide.objects.get(pk=self.poll.pk)
        ok = services.save_answer(self.p.id, "u1", {"slide_id": poll.id, "option_id": self.opt_a.id}, "iphash")
        blocked = services.save_answer(self.p.id, "u2", {"slide_id": poll.id, "option_id": self.opt_a.id}, "iphash")
        other_ip = services.save_answer(self.p.id, "u3", {"slide_id": poll.id, "option_id": self.opt_a.id}, "different")
        self.assertTrue(ok["broadcast"])
        self.assertEqual(blocked, {"error": "ip_limit"})
        self.assertTrue(other_ip["broadcast"])


class ScaleAndTextTests(TestCase):
    def setUp(self):
        self.user = make_user()

    def test_scale_range_and_average(self):
        p = make_presentation(self.user)
        slide = services.create_slide(p, slide_type=Slide.SCALE, question="Rate", scale_min=1, scale_max=5)
        self.assertEqual(answer(p, "u1", slide, value=9), {"error": "bad_request"})
        answer(p, "u1", slide, value=2)
        answer(p, "u2", slide, value=4)
        data = services.results_data(slide)
        self.assertEqual(data["total"], 2)
        self.assertEqual(data["average"], 3.0)

    def test_scale_can_start_at_zero(self):
        p = make_presentation(self.user)
        slide = services.create_slide(p, slide_type=Slide.SCALE, question="NPS", scale_min=0, scale_max=10)
        self.assertTrue(answer(p, "u1", slide, value=0)["broadcast"])

    def test_text_limit_and_duplicates(self):
        p = make_presentation(self.user)
        slide = services.create_slide(p, slide_type=Slide.WORDCLOUD, question="One word?")
        for word in ("one", "two", "three"):
            self.assertTrue(answer(p, "u1", slide, text=word)["broadcast"])
        self.assertEqual(answer(p, "u1", slide, text="four"), {"error": "limit"})
        self.assertEqual(answer(p, "u2", slide, text="Hello")["slide_id"], slide.id)
        self.assertEqual(answer(p, "u2", slide, text="hello"), {"error": "duplicate"})

    def test_wordcloud_counts_case_insensitively(self):
        p = make_presentation(self.user)
        slide = services.create_slide(p, slide_type=Slide.WORDCLOUD, question="One word?")
        answer(p, "u1", slide, text="Python")
        answer(p, "u2", slide, text="python")
        words = services.results_data(slide)["words"]
        self.assertEqual(len(words), 1)
        self.assertEqual(words[0]["count"], 2)

    @override_settings(BLOCKED_WORDS=["badword"])
    def test_blocked_words_are_held_back(self):
        p = make_presentation(self.user)
        slide = services.create_slide(p, slide_type=Slide.TEXT, question="Comments?")
        result = answer(p, "u1", slide, text="this is a BadWord here")
        self.assertFalse(result["broadcast"])
        data = services.results_data(slide)
        self.assertEqual(data["entries"], [])
        self.assertEqual(data["hidden"], 1)


class QuizTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.p = make_presentation(self.user)
        self.quiz = services.create_slide(
            self.p, slide_type=Slide.QUIZ, question="Capital of France?",
            options=[("London", False), ("Paris", True), ("Rome", False)],
        )
        self.quiz.opened_at = timezone.now()
        self.quiz.save()
        self.london, self.paris, _ = list(self.quiz.options.all())

    def test_correct_answer_scores_and_leaderboard(self):
        Participant.objects.create(presentation=self.p, pid="u1", nickname="Ann")
        answer(self.p, "u1", self.quiz, option_id=self.paris.id)
        answer(self.p, "u2", self.quiz, option_id=self.london.id)
        board = services.leaderboard(self.p)
        self.assertEqual(len(board), 1)  # wrong answer scores nothing
        self.assertEqual(board[0]["name"], "Ann")
        self.assertTrue(100 <= board[0]["points"] <= 200)

    def test_answer_is_hidden_until_voting_is_locked(self):
        state = services.audience_view(services.build_state(self.p))
        self.assertIsNone(state["slide"]["correct_option_id"])
        self.assertIsNone(state["slide"]["leaderboard"])
        self.assertTrue(all("is_correct" not in o for o in state["slide"]["options"]))

        self.quiz.voting_open = False
        self.quiz.save()
        state = services.audience_view(services.build_state(self.p))
        self.assertEqual(state["slide"]["correct_option_id"], self.paris.id)
        self.assertIsNotNone(state["slide"]["leaderboard"])


class FormTests(TestCase):
    def test_quiz_needs_exactly_one_correct_option(self):
        base = {"type": "quiz", "question": "Q?"}
        none_marked = SlideForm({**base, "options": "A\nB"})
        two_marked = SlideForm({**base, "options": "*A\n*B"})
        good = SlideForm({**base, "options": "*A\nB"})
        self.assertFalse(none_marked.is_valid())
        self.assertFalse(two_marked.is_valid())
        self.assertTrue(good.is_valid())
        self.assertEqual(good.cleaned_data["parsed_options"], [("A", True), ("B", False)])

    def test_poll_needs_two_options(self):
        self.assertFalse(SlideForm({"type": "poll", "question": "Q?", "options": "Only one"}).is_valid())

    def test_scale_validation(self):
        self.assertFalse(SlideForm({"type": "scale", "question": "Q?", "scale_min": 5, "scale_max": 3}).is_valid())
        self.assertTrue(SlideForm({"type": "scale", "question": "Q?", "scale_min": 0, "scale_max": 10}).is_valid())


class ViewTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.other = make_user("other")
        self.p = make_presentation(self.user)

    def test_dashboard_requires_login(self):
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/?next=/dashboard/")

    def test_password_is_hashed_and_login_works(self):
        user = User.objects.create_user("asha@example.com", email="asha@example.com", password="Tide!Canvas9084_Smoke")
        self.assertNotEqual(user.password, "Tide!Canvas9084_Smoke")
        response = self.client.post(reverse("login"), {"username": "asha@example.com", "password": "Tide!Canvas9084_Smoke"})
        self.assertRedirects(response, "/dashboard/")
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)

    def test_authenticated_workspace_sidebar_links(self):
        self.client.force_login(self.user)
        dashboard = self.client.get(reverse("dashboard"))
        self.assertContains(dashboard, reverse("presentation_create"))
        self.assertContains(dashboard, 'aria-current="page"')

        services.create_slide(
            self.p, slide_type=Slide.POLL, question="Ready?", options=[("Yes", False), ("No", False)]
        )
        editor = self.client.get(reverse("manage", args=[self.p.pk]))
        self.assertContains(editor, reverse("present", args=[self.p.pk]))
        self.assertContains(editor, reverse("export_csv", args=[self.p.pk]))
        self.assertContains(editor, reverse("export_pptx", args=[self.p.pk]))
        self.assertContains(editor, 'aria-label="Presentation sections"')

        presenter = self.client.get(reverse("present", args=[self.p.pk]))
        self.assertNotContains(presenter, 'class="workspace-sidebar"')

    def test_linen_is_the_app_shell_and_modern_business_is_the_new_presentation_default(self):
        response = self.client.get(reverse("home"))
        self.assertContains(response, 'data-theme="linen"')

        self.client.force_login(self.user)
        self.client.post(reverse("presentation_create"), {"title": "Business session"})
        presentation = Presentation.objects.get(title="Business session")
        self.assertEqual(presentation.theme, "modern_minimal")
        response = self.client.get(reverse("audience", args=[presentation.join_code]))
        # the page chrome stays on the app theme; only the slide canvas carries the presentation theme
        self.assertContains(response, '<body class="audience-page" data-theme="linen">')
        self.assertContains(response, 'data-slide-theme="modern_minimal"')

    def test_create_presentation_with_chosen_theme(self):
        self.client.force_login(self.user)
        self.client.post(reverse("presentation_create"), {"title": "Dark deck", "theme": "dark_executive"})
        self.assertEqual(Presentation.objects.get(title="Dark deck").theme, "dark_executive")
        self.client.post(reverse("presentation_create"), {"title": "Odd deck", "theme": "no-such-theme"})
        self.assertEqual(Presentation.objects.get(title="Odd deck").theme, "modern_minimal")

    def test_owner_only_access(self):
        self.client.force_login(self.other)
        for name in ("manage", "present", "qr", "export_csv", "export_pptx"):
            self.assertEqual(self.client.get(reverse(name, args=[self.p.pk])).status_code, 404, name)

    def test_join_with_spaces_and_wrong_code(self):
        good = self.client.post(reverse("join"), {"code": self.p.display_code})
        self.assertEqual(good["Location"], reverse("audience", args=[self.p.join_code]))
        bad = self.client.post(reverse("join"), {"code": "00000000"})
        self.assertEqual(bad["Location"], reverse("home"))

    def test_audience_page_creates_participant_id(self):
        response = self.client.get(reverse("audience", args=[self.p.join_code]))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.client.session["pid"])

    def test_add_quiz_question(self):
        self.client.force_login(self.user)
        self.client.post(
            reverse("manage", args=[self.p.pk]),
            {"type": "quiz", "question": "2+2?", "options": "3\n*4\n5"},
        )
        slide = self.p.slides.get()
        self.assertEqual(slide.type, Slide.QUIZ)
        self.assertEqual([o.text for o in slide.options.filter(is_correct=True)], ["4"])

    def test_settings_theme(self):
        self.client.force_login(self.user)
        url = reverse("presentation_settings", args=[self.p.pk])
        self.client.post(url, {"title": "New", "theme": "dark_executive", "max_per_ip": 3})
        self.p.refresh_from_db()
        self.assertEqual((self.p.title, self.p.theme, self.p.max_per_ip), ("New", "dark_executive", 3))
        self.client.post(url, {"title": "New", "theme": "not-a-theme", "max_per_ip": 0})
        self.p.refresh_from_db()
        self.assertEqual(self.p.theme, "dark_executive")

    def test_theme_is_applied_only_to_the_slide_canvas(self):
        self.p.theme = "creative_gradient"
        self.p.save()
        audience = self.client.get(reverse("audience", args=[self.p.join_code]))
        self.assertContains(audience, 'data-slide-theme="creative_gradient"')
        self.assertContains(audience, 'data-theme="linen"')
        self.assertNotContains(audience, 'data-theme="creative_gradient"')
        services.create_slide(self.p, slide_type=Slide.TEXT, question="Anything?")
        self.client.force_login(self.user)
        present = self.client.get(reverse("present", args=[self.p.pk])).content.decode()
        self.assertIn('data-theme="linen"', present)
        self.assertNotIn('data-theme="creative_gradient"', present)
        canvas_start = present.index('id="slide-canvas"')
        canvas_end = present.index("/slide-canvas")
        canvas = present[canvas_start:canvas_end]
        self.assertIn('data-slide-theme="creative_gradient"', present[canvas_start - 80:canvas_start + 80])
        # app controls must live OUTSIDE the themed canvas
        for control in ('id="timer-toggle-btn"', 'id="next"', 'id="prev"', 'class="big-code"', 'class="qr"',
                        'id="presenter-remote-btn"'):
            self.assertIn(control, present)
            self.assertNotIn(control, canvas, control)

    def test_legacy_theme_values_map_to_new_designs(self):
        from .models import normalize_theme

        self.assertEqual(normalize_theme("ocean"), "modern_minimal")
        self.assertEqual(normalize_theme("midnight_gold"), "dark_executive")
        self.assertEqual(normalize_theme("garbage"), "modern_minimal")
        self.p.theme = "coral_sunset"
        self.p.save()
        self.assertEqual(self.p.slide_theme, "creative_gradient")

    def test_theme_gallery_and_picker(self):
        self.client.force_login(self.user)
        gallery = self.client.get(reverse("theme_gallery"))
        self.assertEqual(gallery.status_code, 200)
        for label in ("Modern Business", "Creative Gradient", "Elegant Minimal", "Corporate Blue", "Dark Executive"):
            self.assertContains(gallery, label)
        for kind in ("title", "content", "mc", "scale", "quiz", "cloud", "results", "thanks"):
            self.assertContains(gallery, f'data-kind="{kind}"')
        self.client.force_login(self.user)
        new_form = self.client.get(reverse("presentation_create"))
        self.assertContains(new_form, 'name="theme"', count=5)
        self.assertContains(self.client.get(reverse("manage", args=[self.p.pk])), 'class="theme-picker"')

    def test_csv_export_neutralises_formulas(self):
        slide = services.create_slide(self.p, slide_type=Slide.TEXT, question="=HYPERLINK(1)")
        Response.objects.create(slide=slide, text="=1+1", participant_id="abcdef123456")
        self.client.force_login(self.user)
        response = self.client.get(reverse("export_csv", args=[self.p.pk]))
        self.assertEqual(response["Content-Type"], "text/csv")
        rows = list(csv.reader(io.StringIO(response.content.decode())))
        self.assertEqual(rows[0][3], "answer")
        self.assertEqual(rows[1][2], "'=HYPERLINK(1)")
        self.assertEqual(rows[1][3], "'=1+1")

    def test_qr_code_is_svg(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("qr", args=[self.p.pk]))
        self.assertEqual(response["Content-Type"], "image/svg+xml")
        self.assertIn(b"<svg", response.content)

    def test_reset_slide_view(self):
        slide = services.create_slide(self.p, slide_type=Slide.WORDCLOUD, question="Word?")
        Response.objects.create(slide=slide, text="hi", participant_id="u1")
        self.client.force_login(self.user)
        with patch("polls.views.services.broadcast") as broadcast:
            self.client.post(reverse("slide_reset", args=[slide.pk]))
        self.assertEqual(Response.objects.filter(slide=slide).count(), 0)
        broadcast.assert_called_once()

    def test_healthz(self):
        self.assertEqual(self.client.get(reverse("healthz")).content, b"ok")


class AITests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.p = make_presentation(self.user)
        self.client.force_login(self.user)

    def test_clean_questions_drops_invalid_items(self):
        raw = [
            {"type": "poll", "question": "Good", "options": [{"text": "A"}, {"text": "B"}]},
            {"type": "quiz", "question": "No correct", "options": [{"text": "A"}, {"text": "B"}]},
            {"type": "quiz", "question": "Ok", "options": [{"text": "A", "correct": True}, {"text": "B"}]},
            {"type": "scale", "question": "Bad range", "scale_min": 5, "scale_max": 2},
            {"type": "scale", "question": "Fine", "scale_min": 1, "scale_max": 5},
            {"type": "hacker", "question": "Unknown type"},
            {"type": "poll", "question": "", "options": []},
            "not a dict",
        ]
        kept = ai.clean_questions(raw)
        self.assertEqual([q["question"] for q in kept], ["Good", "Ok", "Fine"])
        self.assertEqual(kept[1]["options"], [("A", True), ("B", False)])

    def test_parse_json_handles_code_fences(self):
        self.assertEqual(ai._parse_json('```json\n{"a": [1, 2]}\n```'), {"a": [1, 2]})

    @override_settings(ANTHROPIC_API_KEY="")
    def test_ai_endpoints_report_missing_key(self):
        slide = services.create_slide(self.p, slide_type=Slide.TEXT, question="Why?")
        response = self.client.post(reverse("ai_group", args=[slide.pk]))
        self.assertEqual(response.status_code, 400)
        response = self.client.post(reverse("ai_summary", args=[self.p.pk]))
        self.assertEqual(response.status_code, 400)

    @override_settings(ANTHROPIC_API_KEY="test-key")
    def test_ai_group_saves_themes(self):
        slide = services.create_slide(self.p, slide_type=Slide.TEXT, question="Why?")
        first = Response.objects.create(slide=slide, text="too expensive", participant_id="u1")
        second = Response.objects.create(slide=slide, text="costs a lot", participant_id="u2")
        with patch("polls.views.ai.group_answers", return_value={first.id: "Price", second.id: "Price"}), \
                patch("polls.views.services.broadcast"):
            response = self.client.post(reverse("ai_group", args=[slide.pk]))
        self.assertEqual(response.json(), {"ok": True, "groups": 1})
        self.assertEqual(set(Response.objects.filter(slide=slide).values_list("group", flat=True)), {"Price"})

    @override_settings(ANTHROPIC_API_KEY="test-key")
    def test_ai_summary_is_cached(self):
        slide = services.create_slide(self.p, slide_type=Slide.TEXT, question="Why?")
        Response.objects.create(slide=slide, text="nice", participant_id="u1")
        with patch("polls.views.ai.summarize", return_value="All positive.") as summarize:
            url = reverse("ai_summary", args=[self.p.pk])
            first = self.client.post(url, {"slide_id": slide.pk}).json()
            second = self.client.post(url, {"slide_id": slide.pk}).json()
        self.assertEqual(first["summary"], "All positive.")
        self.assertTrue(second["cached"])
        self.assertEqual(summarize.call_count, 1)

    @override_settings(GEMINI_API_KEY="none", ANTHROPIC_API_KEY="none")
    def test_placeholder_keys_do_not_enable_ai(self):
        self.assertFalse(ai.ai_enabled())

    @override_settings(GEMINI_API_KEY="gem-test-key", ANTHROPIC_API_KEY="")
    def test_gemini_api_routes_ask_without_anthropic(self):
        self.assertTrue(ai.ai_enabled())
        fake_payload = json.dumps({
            "candidates": [{"content": {"parts": [{"text": '{"summary": "ok"}'}]}}]
        }).encode("utf-8")

        class _FakeResp:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return fake_payload

        with patch("urllib.request.urlopen", return_value=_FakeResp()) as mock_open:
            reply = ai._ask("sys", "usr", max_tokens=100, model="claude-haiku-5-5")
        self.assertEqual(reply, '{"summary": "ok"}')
        req_arg = mock_open.call_args[0][0]
        self.assertIn("gemini-2.5-flash:generateContent?key=gem-test-key", req_arg.full_url)


@override_settings(CHANNEL_LAYERS=IN_MEMORY_LAYER)
class ConsumerTests(TransactionTestCase):
    def setUp(self):
        self.user = make_user()
        self.p = make_presentation(self.user)
        self.slide = services.create_slide(
            self.p, slide_type=Slide.POLL, question="Fav?", options=[("A", False), ("B", False)]
        )
        self.option = self.slide.options.first()
        self.second = services.create_slide(
            self.p, slide_type=Slide.POLL, question="Next?", options=[("X", False), ("Y", False)]
        )

    def communicator(self, user=None, pid=None, code=None):
        code = code or self.p.join_code
        comm = WebsocketCommunicator(PollConsumer.as_asgi(), f"/ws/p/{code}/")
        comm.scope["url_route"] = {"kwargs": {"code": code}}
        comm.scope["user"] = user or AnonymousUser()
        comm.scope["session"] = {"pid": pid} if pid else {}
        return comm

    async def test_connect_sends_state(self):
        comm = self.communicator(pid="a")
        connected, _ = await comm.connect()
        self.assertTrue(connected)
        state = await comm.receive_json_from()
        self.assertEqual(state["type"], "state")
        self.assertEqual(state["slide"]["question"], "Fav?")
        await comm.disconnect()

    async def test_unknown_code_is_rejected(self):
        connected, _ = await self.communicator(code="00000000").connect()
        self.assertFalse(connected)

    async def test_vote_reaches_presenter(self):
        host, aud = self.communicator(user=self.user), self.communicator(pid="a")
        await host.connect()
        await aud.connect()
        await host.receive_json_from()
        await aud.receive_json_from()

        await aud.send_json_to(
            {"type": "answer", "slide_id": self.slide.id, "option_id": self.option.id}
        )
        self.assertEqual((await aud.receive_json_from())["type"], "answered")
        update = await host.receive_json_from()
        self.assertEqual(update["type"], "results")
        self.assertEqual(update["results"]["total"], 1)
        await host.disconnect()
        await aud.disconnect()

    async def test_only_presenter_can_change_slide(self):
        host, aud = self.communicator(user=self.user), self.communicator(pid="a")
        await host.connect()
        await aud.connect()
        await host.receive_json_from()
        await aud.receive_json_from()

        await aud.send_json_to({"type": "next"})
        self.assertTrue(await host.receive_nothing(timeout=0.5))

        await host.send_json_to({"type": "next"})
        host_state = await host.receive_json_from()
        audience_state = await aud.receive_json_from()
        self.assertEqual((host_state["type"], host_state["index"]), ("state", 1))
        self.assertIn("counts", host_state["slide"]["results"])
        self.assertNotIn("counts", audience_state["slide"]["results"])
        self.assertEqual(audience_state["slide"]["question"], "Next?")
        await host.disconnect()
        await aud.disconnect()

    async def test_message_flood_is_rate_limited(self):
        comm = self.communicator(pid="a")
        await comm.connect()
        await comm.receive_json_from()
        for _ in range(21):
            await comm.send_json_to({"type": "answer", "slide_id": 999999, "option_id": 1})
        codes = [(await comm.receive_json_from())["code"] for _ in range(21)]
        self.assertEqual(codes[:20], ["bad_request"] * 20)
        self.assertEqual(codes[20], "slow_down")
        await comm.disconnect()


class NewFeatureTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.p = make_presentation(self.user)
        self.client.force_login(self.user)

    def test_dynamic_multi_option_inputs_in_slide_form(self):
        from django.http import QueryDict
        qd = QueryDict(mutable=True)
        qd.update({
            "type": "quiz",
            "question": "What is 2+2?",
            "quiz_correct": "1",
        })
        qd.setlist("option_text", ["3", "4", "5"])
        form = SlideForm(qd)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["parsed_options"], [("3", False), ("4", True), ("5", False)])

    def test_slide_edit(self):
        slide = services.create_slide(
            self.p, slide_type=Slide.POLL, question="Old?", options=[("A", False), ("B", False)]
        )
        url = reverse("slide_edit", args=[slide.pk])
        # Test GET returns JSON
        get_res = self.client.get(url)
        self.assertEqual(get_res.status_code, 200)
        self.assertEqual(get_res.json()["question"], "Old?")

        # Test POST updates question
        post_res = self.client.post(url, {"type": "poll", "question": "Updated?", "option_text": ["X", "Y", "Z"]})
        self.assertRedirects(post_res, reverse("manage", args=[self.p.pk]))
        slide.refresh_from_db()
        self.assertEqual(slide.question, "Updated?")
        self.assertEqual(list(slide.options.values_list("text", flat=True)), ["X", "Y", "Z"])

    def test_slides_reorder(self):
        s1 = services.create_slide(self.p, slide_type=Slide.POLL, question="First", options=[("A", False), ("B", False)])
        s2 = services.create_slide(self.p, slide_type=Slide.POLL, question="Second", options=[("C", False), ("D", False)])
        url = reverse("slides_reorder", args=[self.p.pk])
        res = self.client.post(
            url,
            json.dumps({"order": [s2.id, s1.id]}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {"ok": True})
        s1.refresh_from_db()
        s2.refresh_from_db()
        self.assertGreater(s1.order, s2.order)

    def test_presentation_duplicate(self):
        services.create_slide(self.p, slide_type=Slide.POLL, question="Q?", options=[("A", False), ("B", False)])
        url = reverse("presentation_duplicate", args=[self.p.pk])
        res = self.client.post(url)
        self.assertRedirects(res, reverse("dashboard"))
        copies = Presentation.objects.filter(title="Demo (Copy)")
        self.assertTrue(copies.exists())
        self.assertEqual(copies.first().slides.count(), 1)

    def test_create_from_template(self):
        url = reverse("template_create", args=["trivia-quiz"])
        res = self.client.post(url)
        created = Presentation.objects.filter(title="Interactive Trivia Challenge").first()
        self.assertIsNotNone(created)
        self.assertRedirects(res, reverse("manage", args=[created.pk]))
        self.assertEqual(created.slides.count(), 4)


class AdvancedFeatureTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="prof", password="secretpassword123")
        self.client.force_login(self.user)
        self.p = Presentation.objects.create(owner=self.user, title="Advanced Session", session_status="live")

    def test_qa_slide_workflow(self):
        qa_slide = services.create_slide(self.p, slide_type=Slide.QA, question="Ask us anything!")
        # Participant 1 submits question
        res1 = answer(self.p, "u1", qa_slide, text="How is performance optimized?")
        self.assertTrue(res1["broadcast"])
        q_obj = Response.objects.filter(slide=qa_slide, text__startswith="qa:").first()
        self.assertIsNotNone(q_obj)

        # Participant 2 upvotes
        res2 = answer(self.p, "u2", qa_slide, qa_action="upvote", question_id=q_obj.id)
        self.assertTrue(res2["broadcast"])
        data = services.results_data(qa_slide)
        self.assertEqual(data["kind"], "qa")
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["questions"][0]["upvotes"], 1)

        # Participant 2 toggles upvote off
        answer(self.p, "u2", qa_slide, qa_action="upvote", question_id=q_obj.id)
        data_after = services.results_data(qa_slide)
        self.assertEqual(data_after["questions"][0]["upvotes"], 0)

        # Presenter moderates: marks answered
        services.qa_moderate(qa_slide, q_obj.id, "answered")
        q_obj.refresh_from_db()
        self.assertEqual(q_obj.group, "answered")

    def test_ranking_slide_borda(self):
        rank_slide = services.create_slide(
            self.p,
            slide_type=Slide.RANKING,
            question="Prioritize Features",
            options=[("Speed", False), ("Security", False), ("Design", False)],
        )
        o1, o2, o3 = list(rank_slide.options.all())
        # u1 ranks: Speed (1st), Security (2nd), Design (3rd) -> Speed=3, Security=2, Design=1
        res = answer(self.p, "u1", rank_slide, ranking=[o1.id, o2.id, o3.id])
        self.assertTrue(res["broadcast"])
        data = services.results_data(rank_slide)
        self.assertEqual(data["kind"], "ranking")
        self.assertEqual(data["scores"][str(o1.id)], 3)
        self.assertEqual(data["scores"][str(o2.id)], 2)
        self.assertEqual(data["scores"][str(o3.id)], 1)

    def test_content_slide_rejects_answer(self):
        content_slide = services.create_slide(self.p, slide_type=Slide.CONTENT, question="Agenda & Vision")
        res = answer(self.p, "u1", content_slide, text="Something")
        self.assertEqual(res, {"error": "closed"})

    def test_allow_vote_change(self):
        poll = services.create_slide(
            self.p, slide_type=Slide.POLL, question="Color?", options=[("Blue", False), ("Green", False)]
        )
        b, g = list(poll.options.all())
        # First vote
        answer(self.p, "u1", poll, option_id=b.id)
        self.assertEqual(services.results_data(poll)["counts"][str(b.id)], 1)

        # Change vote to Green with allow_change=True
        change_res = answer(self.p, "u1", poll, option_id=g.id, allow_change=True)
        self.assertTrue(change_res["broadcast"])
        counts = services.results_data(poll)["counts"]
        self.assertEqual(counts[str(b.id)], 0)
        self.assertEqual(counts[str(g.id)], 1)
        self.assertEqual(Response.objects.filter(slide=poll).count(), 1)

    def test_presentation_report_view(self):
        services.create_slide(
            self.p, slide_type=Slide.POLL, question="Team?", options=[("Dev", False), ("Design", False)]
        )
        url = reverse("presentation_report", args=[self.p.pk])
        res = self.client.get(url)
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Executive Report")
        self.assertContains(res, "TOTAL QUESTIONS")

    def test_profile_views(self):
        res_prof = self.client.get(reverse("profile"))
        self.assertEqual(res_prof.status_code, 200)
        self.assertContains(res_prof, "Account Settings")

        res_pwd = self.client.get(reverse("password_change"))
        self.assertEqual(res_pwd.status_code, 200)
        self.assertContains(res_pwd, "Change Your Password")

    def test_join_brute_force_limiter(self):
        # 5 failed joins
        for _ in range(5):
            self.client.post(reverse("join"), {"code": "00000000"})
        # 6th attempt should be blocked with rate limit message
        res = self.client.post(reverse("join"), {"code": "00000000"}, follow=True)
        self.assertContains(res, "Too many invalid join attempts")

    def test_presentation_ai_create(self):
        url = reverse("presentation_ai_create")
        res = self.client.post(
            url,
            {"topic": "Full-Stack Web Development Essentials", "count": 5, "theme": "ocean"},
        )
        created = Presentation.objects.filter(owner=self.user, title__icontains="Full-Stack").first()
        self.assertIsNotNone(created)
        self.assertRedirects(res, reverse("manage", args=[created.pk]))
        self.assertEqual(created.slides.count(), 5)
        self.assertEqual(created.theme, "modern_minimal")  # legacy "ocean" maps to Modern Business

    def test_presentation_ai_create_empty_topic(self):
        url = reverse("presentation_ai_create")
        res = self.client.post(url, {"topic": ""})
        self.assertRedirects(res, reverse("dashboard"))

    def test_remote_token_verification(self):
        token = services.get_remote_token(self.p)
        self.assertTrue(services.verify_remote_token(token, self.p.id))
        self.assertFalse(services.verify_remote_token("tampered-token", self.p.id))
        self.assertFalse(services.verify_remote_token(token, self.p.id + 999))

    def test_presenter_remote_view(self):
        services.create_slide(self.p, slide_type=Slide.POLL, question="Ready?", options=[("Yes", False), ("No", False)])
        token = services.get_remote_token(self.p)

        # 1. As logged-in owner
        res_owner = self.client.get(reverse("presenter_remote", args=[self.p.pk]))
        self.assertEqual(res_owner.status_code, 200)
        self.assertContains(res_owner, "REMOTE LIVE")

        # 2. Logged out, but with valid token in query params
        self.client.logout()
        res_token = self.client.get(f"{reverse('presenter_remote', args=[self.p.pk])}?token={token}")
        self.assertEqual(res_token.status_code, 200)
        self.assertContains(res_token, "REMOTE LIVE")

        # 3. Logged out with invalid token
        res_invalid = self.client.get(f"{reverse('presenter_remote', args=[self.p.pk])}?token=badtoken")
        self.assertRedirects(res_invalid, reverse("home"))

    def test_presenter_remote_qr_view(self):
        res = self.client.get(reverse("presenter_remote_qr", args=[self.p.pk]))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res["Content-Type"], "image/svg+xml")

    def test_pin_on_image_workflow(self):
        pin_slide = services.create_slide(
            self.p,
            slide_type=Slide.PIN,
            question="Where is the error in this diagram?",
            image_url="https://example.com/diagram.png",
        )
        self.assertEqual(pin_slide.effective_image_url, "https://example.com/diagram.png")

        # Participant submits pin coordinates
        res = answer(self.p, "p_pin_1", pin_slide, coords={"x": 35.5, "y": 70.2})
        self.assertTrue(res["broadcast"])

        data = services.results_data(pin_slide)
        self.assertEqual(data["kind"], "pins")
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["pins"][0], {"x": 35.5, "y": 70.2})

        # Change pin coordinates
        res_change = answer(self.p, "p_pin_1", pin_slide, coords={"x": 50.0, "y": 50.0}, allow_change=True)
        self.assertTrue(res_change["broadcast"])
        data_after = services.results_data(pin_slide)
        self.assertEqual(data_after["pins"][0], {"x": 50.0, "y": 50.0})

    def test_archive_session_workflow(self):
        slide = services.create_slide(self.p, slide_type=Slide.POLL, question="Q?", options=[("A", False), ("B", False)])
        answer(self.p, "p1", slide, option_id=slide.options.first().id)
        self.assertEqual(Response.objects.filter(slide=slide).count(), 1)

        # Archive session
        instance = services.archive_session(self.p, name="Sprint 42 Run")
        self.assertEqual(instance.name, "Sprint 42 Run")
        self.assertEqual(instance.total_responses, 1)

        # Active responses should be reset to 0
        self.assertEqual(Response.objects.filter(slide=slide).count(), 0)

        # Presentation sessions list view
        res = self.client.get(reverse("presentation_sessions", args=[self.p.pk]))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Sprint 42 Run")

    def test_platform_admin_views(self):
        # 1. Non-staff user denied
        res_denied = self.client.get(reverse("platform_admin"))
        self.assertRedirects(res_denied, reverse("dashboard"))

        # 2. Staff user permitted
        self.user.is_staff = True
        self.user.save()
        res_staff = self.client.get(reverse("platform_admin"))
        self.assertEqual(res_staff.status_code, 200)
        self.assertContains(res_staff, "Platform Overview & Health")

        # 3. Toggle user active state
        test_user = User.objects.create_user(username="baduser", password="pwd")
        self.assertTrue(test_user.is_active)
        toggle_res = self.client.post(reverse("platform_admin_toggle_user", args=[test_user.id]))
        self.assertRedirects(toggle_res, reverse("platform_admin"))
        test_user.refresh_from_db()
        self.assertFalse(test_user.is_active)

        # 4. Staff user cannot block a superuser
        super_u = User.objects.create_superuser(username="boss", email="boss@example.com", password="pwd")
        blocked_res = self.client.post(reverse("platform_admin_toggle_user", args=[super_u.id]))
        self.assertRedirects(blocked_res, reverse("platform_admin"))
        super_u.refresh_from_db()
        self.assertTrue(super_u.is_active)

    def test_no_email_based_password_reset(self):
        self.client.logout()
        self.assertEqual(self.client.get("/accounts/password_reset/").status_code, 404)
        self.assertNotContains(self.client.get(reverse("home")), "Forgot password")


class PptxExportTests(TestCase):
    def test_pptx_has_one_slide_per_question_plus_title_and_closing(self):
        import zipfile

        user = make_user("pptxhost")
        p = make_presentation(user)
        poll = services.create_slide(p, slide_type=Slide.POLL, question="Fav colour?", options=[("Red", False), ("Blue", False)])
        services.create_slide(p, slide_type=Slide.WORDCLOUD, question="One word?")
        services.create_slide(p, slide_type=Slide.SCALE, question="Rate it")
        services.create_slide(p, slide_type=Slide.QA, question="Ask away")
        services.create_slide(p, slide_type=Slide.CONTENT, question="Intro", options=[("Point one", False)])
        services.create_slide(p, slide_type=Slide.RANKING, question="Rank these", options=[("X", False), ("Y", False)])
        answer(p, "pid-1", poll, option_id=poll.options.first().id)
        self.client.force_login(user)
        response = self.client.get(reverse("export_pptx", args=[p.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertIn("presentationml", response["Content-Type"])
        names = zipfile.ZipFile(io.BytesIO(response.content)).namelist()
        self.assertEqual(len([n for n in names if n.startswith("ppt/slides/slide")]), 8)
        self.assertTrue(any(n.startswith("ppt/charts/") for n in names))

    def test_anonymous_is_redirected(self):
        p = make_presentation(make_user("pptxowner"))
        self.assertEqual(self.client.get(reverse("export_pptx", args=[p.pk])).status_code, 302)


class ProductionReadinessTests(TestCase):
    def test_google_login_is_gone(self):
        self.assertEqual(self.client.post("/auth/google/callback/", {"email": "a@b.com"}).status_code, 404)
        page = self.client.get(reverse("home")).content.decode().lower()
        self.assertNotIn("google", page)

    def test_login_locks_after_repeated_failures(self):
        make_user("lockme")
        from django.core.cache import cache

        cache.clear()
        for _ in range(5):
            self.assertEqual(
                self.client.post(reverse("login"), {"username": "lockme", "password": "wrong"}).status_code, 200)
        locked = self.client.post(reverse("login"), {"username": "lockme", "password": "pw-12345-xyz"})
        self.assertEqual(locked.status_code, 429)
        cache.clear()
        ok = self.client.post(reverse("login"), {"username": "lockme", "password": "pw-12345-xyz"})
        self.assertEqual(ok.status_code, 302)

    def test_custom_404_robots_and_security_headers(self):
        missing = self.client.get("/definitely/not/here/")
        self.assertEqual(missing.status_code, 404)
        self.assertContains(missing, "couldn't find that page", status_code=404)
        robots = self.client.get("/robots.txt")
        self.assertContains(robots, "Disallow: /admin/")
        home = self.client.get(reverse("home"))
        self.assertEqual(home["X-Frame-Options"], "DENY")
        self.assertEqual(home["X-Content-Type-Options"], "nosniff")


class FormHardeningTests(TestCase):
    def test_oversized_slide_image_rejected(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        import os as _os
        from PIL import Image

        buf = io.BytesIO()
        Image.frombytes("RGB", (1600, 1600), _os.urandom(1600 * 1600 * 3)).save(buf, "PNG")
        self.assertGreater(buf.tell(), 5 * 1024 * 1024)
        big = SimpleUploadedFile("big.png", buf.getvalue(), content_type="image/png")
        form = SlideForm({"type": Slide.POLL, "question": "Q", "option_text": ["a", "b"]}, {"image": big})
        self.assertFalse(form.is_valid())
        self.assertIn("too large", " ".join(form.errors["image"]))


class SelfPacedFormTests(TestCase):
    def setUp(self):
        from django.core.cache import cache

        cache.clear()
        self.owner = make_user("formowner")
        self.p = make_presentation(self.owner)
        self.name = services.create_slide(self.p, slide_type=Slide.TEXT, question="Your role?", required=True)
        self.email = services.create_slide(self.p, slide_type=Slide.EMAIL, question="Email?")
        self.phone = services.create_slide(self.p, slide_type=Slide.PHONE, question="Phone?")
        self.day = services.create_slide(self.p, slide_type=Slide.DATE, question="Date?")
        self.drop = services.create_slide(
            self.p, slide_type=Slide.DROPDOWN, question="City?", options=[("Paris", False), ("Rome", False)])
        self.multi = services.create_slide(
            self.p, slide_type=Slide.CHECKBOXES, question="Fruit?",
            options=[("Apple", False), ("Pear", False), ("Plum", False)])
        self.scale = services.create_slide(self.p, slide_type=Slide.SCALE, question="Rate", scale_min=0, scale_max=10)
        self.url = reverse("form_submit", args=[self.p.join_code])

    def post(self, **extra):
        data = {f"question_{self.name.id}": "Engineer"}
        data.update({k.replace("q_", "question_"): v for k, v in extra.items()})
        return self.client.post(self.url, data)

    def test_page_renders_every_field_type_and_custom_scale(self):
        page = self.client.get(reverse("form_view", args=[self.p.join_code])).content.decode()
        for needle in ('type="email"', 'type="tel"', 'type="date"', "<select", 'type="checkbox"', 'value="10"', 'value="0"'):
            self.assertIn(needle, page)
        self.assertNotIn("Live Auto-Sync", page)

    def test_valid_submission_saves_everything(self):
        opts = {o.text: o.id for o in self.multi.options.all()}
        r = self.client.post(self.url, {
            f"question_{self.name.id}": "Engineer", f"question_{self.email.id}": "a@b.com",
            f"question_{self.phone.id}": "+1 (555) 123-4567", f"question_{self.day.id}": "2026-12-01",
            f"question_{self.drop.id}": str(self.drop.options.first().id),
            f"question_{self.multi.id}": [str(opts["Apple"]), str(opts["Plum"])],
            f"question_{self.scale.id}": "7", "nickname": "Sam",
        })
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Response.objects.filter(slide__presentation=self.p).count(), 7)
        self.assertEqual(Response.objects.get(slide=self.multi).text, "Apple; Plum")
        self.assertEqual(Response.objects.get(slide=self.scale).value, 7)
        self.assertEqual(Participant.objects.get(presentation=self.p).nickname, "Sam")

    def test_required_and_empty_submissions_are_rejected(self):
        r = self.client.post(self.url, {f"question_{self.email.id}": "a@b.com"})
        self.assertContains(r, "This is a required question.")
        self.assertEqual(Response.objects.count(), 0)  # all or nothing
        r = self.client.post(self.url, {})
        self.assertContains(r, "required question")
        self.name.required = False
        self.name.save()
        self.assertContains(self.client.post(self.url, {}), "answer at least one question")

    def test_bad_values_are_rejected_and_input_is_kept(self):
        for field, bad in ((self.email, "not-an-email"), (self.phone, "abc"), (self.day, "2026-13-45"),
                           (self.scale, "11"), (self.drop, "99999")):
            r = self.post(**{f"q_{field.id}": bad})
            self.assertEqual(r.status_code, 200, field.type)
            self.assertContains(r, "form-field-error")
        r = self.post(**{f"q_{self.email.id}": "typo@@x"})
        self.assertContains(r, 'value="typo@@x"')  # what the person typed is not lost
        self.assertEqual(Response.objects.count(), 0)

    def test_honeypot_closed_and_rate_limit(self):
        self.client.post(self.url, {f"question_{self.name.id}": "x", "website": "http://spam"})
        self.assertEqual(Response.objects.count(), 0)
        with self.settings(FORM_SUBMIT_MAX_PER_10MIN=2):
            self.assertEqual(self.post().status_code, 302)
            self.assertEqual(self.post().status_code, 302)
            self.assertEqual(self.post().status_code, 429)
        self.p.accepting_responses = False
        self.p.save()
        before = Response.objects.count()
        self.post()
        self.assertEqual(Response.objects.count(), before)

    def test_builder_creates_typed_required_questions(self):
        self.client.force_login(self.owner)
        payload = json.dumps([
            {"id": 1, "type": "email", "question": "Your email", "required": True},
            {"id": 2, "type": "checkboxes", "question": "Pick", "options": ["a", "b", "c"]},
            {"id": 3, "type": "hack", "question": "<b>x</b>"},
        ])
        r = self.client.post(reverse("form_create"), {"title": "Reg", "questions_json": payload})
        self.assertEqual(r.status_code, 302)
        form = Presentation.objects.get(title="Reg")
        types = list(form.slides.values_list("type", "required"))
        self.assertEqual(types, [("email", True), ("checkboxes", False), ("text", False)])
        bad = json.dumps([{"id": 1, "type": "dropdown", "question": "Only one", "options": ["a"]}])
        r = self.client.post(reverse("form_create"), {"title": "Bad", "questions_json": bad})
        self.assertEqual(r.status_code, 400)
        self.assertFalse(Presentation.objects.filter(title="Bad").exists())

    def test_responses_dashboard_is_owner_only(self):
        self.post()
        url = reverse("presentation_responses", args=[self.p.pk])
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(make_user("intruder"))
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(url), "Your role?")


class GoogleFormsFullModuleTests(TestCase):
    def setUp(self):
        self.owner = make_user("form_owner")
        self.client.force_login(self.owner)

    def test_presentation_themes_list(self):
        from .models import PRESENTATION_THEMES
        theme_keys = [k for k, _ in PRESENTATION_THEMES]
        self.assertIn("modern_minimal", theme_keys)
        self.assertIn("corporate_professional", theme_keys)
        self.assertIn("creative_gradient", theme_keys)
        self.assertIn("elegant_light", theme_keys)
        self.assertIn("dark_executive", theme_keys)

    def test_forms_dashboard_and_create_blank(self):
        url = reverse("forms_dashboard")
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)

        # Create blank form
        create_url = reverse("form_create_blank")
        r_create = self.client.get(create_url)
        self.assertEqual(r_create.status_code, 302)
        from .form_models import Form
        form = Form.objects.filter(owner=self.owner).first()
        self.assertIsNotNone(form)
        self.assertEqual(form.sections.count(), 1)

    def test_form_create_from_template(self):
        url = reverse("form_create_from_template")
        resp = self.client.post(url, {"template_id": "feedback"})
        self.assertEqual(resp.status_code, 302)
        from .form_models import Form
        form = Form.objects.filter(owner=self.owner, title__contains="Feedback").first()
        self.assertIsNotNone(form)
        self.assertTrue(form.questions.count() >= 2)

    def test_form_autosave_api_and_public_submission(self):
        from .form_models import Form, FormSection, FormQuestion, FormOption
        form = Form.objects.create(owner=self.owner, title="Quarterly Survey", status="published")
        sec = FormSection.objects.create(form=form, title="Main Section", order=0)
        q1 = FormQuestion.objects.create(form=form, section=sec, title="Your department", question_type="multiple_choice", required=True, order=0)
        opt1 = FormOption.objects.create(question=q1, text="Engineering", order=0)
        opt2 = FormOption.objects.create(question=q1, text="Marketing", order=1)

        # Test autosave API
        autosave_url = reverse("form_autosave_api", args=[form.pk])
        payload = {
            "title": "Updated Quarterly Survey",
            "description": "Please give honest feedback",
            "sections": [
                {
                    "id": sec.pk,
                    "title": "Main Section",
                    "order": 0,
                    "questions": [
                        {
                            "id": q1.pk,
                            "title": "Your exact department",
                            "question_type": "multiple_choice",
                            "is_required": True,
                            "order": 0,
                            "options": [
                                {"id": opt1.pk, "text": "Product Engineering", "order": 0},
                                {"id": opt2.pk, "text": "Growth Marketing", "order": 1}
                            ]
                        }
                    ]
                }
            ]
        }
        r_auto = self.client.post(autosave_url, json.dumps(payload), content_type="application/json")
        self.assertEqual(r_auto.status_code, 200)
        form.refresh_from_db()
        self.assertEqual(form.title, "Updated Quarterly Survey")

        # Public respondent view
        pub_url = reverse("public_form_view", args=[form.share_code])
        r_pub = self.client.get(pub_url)
        self.assertEqual(r_pub.status_code, 200)
        self.assertContains(r_pub, "Updated Quarterly Survey")

        # Public submission
        submit_url = reverse("public_form_submit", args=[form.share_code])
        sub_data = {
            f"q_{q1.pk}": opt1.pk
        }
        r_sub = self.client.post(submit_url, sub_data)
        self.assertEqual(r_sub.status_code, 200)
        self.assertEqual(form.responses.count(), 1)

    def test_form_responses_view_and_export_csv(self):
        from .form_models import Form, FormSection, FormQuestion, FormOption, FormResponse, QuestionResponse
        form = Form.objects.create(owner=self.owner, title="Feedback Test")
        sec = FormSection.objects.create(form=form, title="Section 1", order=0)
        q = FormQuestion.objects.create(form=form, section=sec, title="Role", question_type="short_answer", order=0)
        resp_obj = FormResponse.objects.create(form=form, respondent_email="test@example.com")
        QuestionResponse.objects.create(response=resp_obj, question=q, answer_text="Tech Lead")

        # View responses
        resp_view_url = reverse("form_responses_view", args=[form.pk])
        r_view = self.client.get(resp_view_url)
        self.assertEqual(r_view.status_code, 200)
        self.assertContains(r_view, "Tech Lead")

        # Export CSV
        export_url = reverse("form_export_csv", args=[form.pk])
        r_exp = self.client.get(export_url)
        self.assertEqual(r_exp.status_code, 200)
        self.assertEqual(r_exp["Content-Type"], "text/csv")
        self.assertIn("Tech Lead", r_exp.content.decode("utf-8"))

    def test_form_publish_toggle_and_radio_buttons(self):
        from .form_models import Form, FormSection, FormQuestion, FormOption
        form = Form.objects.create(owner=self.owner, title="Product Pulse", status="draft")
        sec = FormSection.objects.create(form=form, title="Main", order=0)
        q = FormQuestion.objects.create(form=form, section=sec, title="Rate feature", question_type="multiple_choice", order=0)
        FormOption.objects.create(question=q, text="Option A", order=0)
        FormOption.objects.create(question=q, text="Option B", order=1)

        # 1. API Toggle to published
        api_pub_url = reverse("form_toggle_publish_api", args=[form.pk])
        res1 = self.client.post(api_pub_url, content_type="application/json")
        self.assertEqual(res1.status_code, 200)
        data1 = res1.json()
        self.assertEqual(data1["status"], "ok")
        self.assertEqual(data1["form_status"], "published")
        form.refresh_from_db()
        self.assertEqual(form.status, "published")
        self.assertTrue(form.accepting_responses)

        # 2. API Toggle back to draft
        res2 = self.client.post(api_pub_url, content_type="application/json")
        self.assertEqual(res2.status_code, 200)
        data2 = res2.json()
        self.assertEqual(data2["form_status"], "draft")
        form.refresh_from_db()
        self.assertEqual(form.status, "draft")

        # 3. Standard POST toggle
        std_pub_url = reverse("form_toggle_publish", args=[form.pk])
        res3 = self.client.post(std_pub_url)
        self.assertEqual(res3.status_code, 302)
        form.refresh_from_db()
        self.assertEqual(form.status, "published")

        # 4. Check respondent view renders radio inputs for multiple choice
        pub_url = reverse("public_form_view", args=[form.share_code])
        r_pub = self.client.get(pub_url)
        self.assertEqual(r_pub.status_code, 200)
        self.assertContains(r_pub, 'type="radio"')
        self.assertContains(r_pub, 'Option A')


class ThemedPptxTests(TestCase):
    def setUp(self):
        self.user = make_user("themehost")
        self.p = make_presentation(self.user)
        services.create_slide(self.p, slide_type=Slide.POLL, question="Pick one", options=[("A", False), ("B", False)])
        services.create_slide(self.p, slide_type=Slide.SCALE, question="Rate")
        services.create_slide(self.p, slide_type=Slide.QUIZ, question="Capital?", options=[("Paris", True), ("Rome", False)])
        services.create_slide(self.p, slide_type=Slide.WORDCLOUD, question="One word?")
        services.create_slide(self.p, slide_type=Slide.CONTENT, question="Intro", options=[("Point", False)])
        services.create_slide(self.p, slide_type=Slide.RANKING, question="Rank", options=[("X", False), ("Y", False)])

    def _slides(self, data):
        from pptx import Presentation as Deck

        return list(Deck(io.BytesIO(data)).slides)

    def test_every_theme_builds_the_eight_sample_designs(self):
        from .pptx_export import THEMES, build_sample_pptx

        for key in THEMES:
            slides = self._slides(build_sample_pptx(key))
            self.assertEqual(len(slides), 8, key)

    def test_themes_are_visibly_different_decks(self):
        from .pptx_export import THEMES, build_sample_pptx

        def layout(data):
            return [tuple((sh.shape_type, sh.left, sh.top, sh.width, sh.height) for sh in s.shapes)
                    for s in self._slides(data)]

        decks = {k: layout(build_sample_pptx(k)) for k in THEMES}
        keys = list(THEMES)
        for i, a in enumerate(keys):
            for b in keys[i + 1:]:
                same = sum(1 for x, y in zip(decks[a], decks[b]) if x == y)
                self.assertEqual(same, 0, f"{a} and {b} share a slide layout (a recolour, not a design)")

    def test_real_presentation_uses_its_theme_and_override(self):
        from .pptx_export import build_pptx

        self.p.theme = "dark_executive"
        self.p.save()
        self.client.force_login(self.user)
        r = self.client.get(reverse("export_pptx", args=[self.p.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(self._slides(r.content)), 8)  # title + 6 questions + thank-you
        a = build_pptx(self.p)
        b = build_pptx(self.p, theme="creative_gradient")
        self.assertNotEqual(a, b)
        override = self.client.get(reverse("export_pptx", args=[self.p.pk]) + "?theme=elegant_light")
        self.assertEqual(override.status_code, 200)

    def test_sample_download_endpoint(self):
        self.client.force_login(self.user)
        r = self.client.get(reverse("theme_sample_pptx", args=["corporate_professional"]))
        self.assertEqual(r.status_code, 200)
        self.assertIn("presentationml", r["Content-Type"])
        self.assertEqual(self.client.get(reverse("theme_sample_pptx", args=["nope"])).status_code, 404)


class FeatureExpansionTests(TestCase):
    """100-points questions, self-paced mode, branding and PowerPoint import."""

    def setUp(self):
        self.user = make_user()
        self.p = make_presentation(self.user, self_paced=True)

    def _points_slide(self):
        s = services.create_slide(self.p, slide_type=Slide.POINTS100, question="Budget?",
                                  options=[("A", False), ("B", False), ("C", False)])
        return s, list(s.options.all())

    def _sp(self, pid, slide, **fields):
        return services.save_answer(self.p.id, pid, {"slide_id": slide.id, **fields}, self_paced=True)

    def test_points100_requires_total_of_100(self):
        s, o = self._points_slide()
        self.assertEqual(self._sp("u1", s, allocation={str(o[0].id): 50, str(o[1].id): 20}), {"error": "bad_total"})
        ok = self._sp("u1", s, allocation={str(o[0].id): 70, str(o[1].id): 30})
        self.assertEqual(ok["slide_id"], s.id)
        self._sp("u2", s, allocation={str(o[0].id): 10, str(o[2].id): 90})
        r = services.results_data(s)
        self.assertEqual(r["kind"], "allocation")
        self.assertEqual(r["total"], 2)
        self.assertEqual(r["averages"][str(o[0].id)], 40.0)
        self.assertEqual(r["averages"][str(o[2].id)], 45.0)

    def test_points100_rejects_foreign_option_and_negative(self):
        s, o = self._points_slide()
        self.assertEqual(self._sp("u", s, allocation={"99999": 100})["error"], "bad_request")
        self.assertEqual(self._sp("u", s, allocation={str(o[0].id): 150, str(o[1].id): -50})["error"], "bad_request")

    def test_points100_resubmit_replaces(self):
        s, o = self._points_slide()
        for a, b in ((60, 40), (20, 80)):
            self._sp("u", s, allocation={str(o[0].id): a, str(o[1].id): b})
        self.assertEqual(Response.objects.filter(slide=s).count(), 1)
        self.assertEqual(services.results_data(s)["averages"][str(o[1].id)], 80.0)

    def test_points100_live_answer_must_be_current_slide(self):
        s, o = self._points_slide()
        live = make_presentation(self.user)
        s2 = services.create_slide(live, slide_type=Slide.POINTS100, question="x",
                                   options=[("A", False), ("B", False)])
        ids = [str(x.id) for x in s2.options.all()]
        res = services.save_answer(live.id, "u", {"slide_id": s2.id, "allocation": {ids[0]: 40, ids[1]: 60}})
        self.assertEqual(res["slide_id"], s2.id)

    def test_points100_form_validation(self):
        f = SlideForm({"type": "points100", "question": "x", "options": "only one"})
        self.assertFalse(f.is_valid())
        f = SlideForm({"type": "points100", "question": "x", "options": "a\nb\nc"})
        self.assertTrue(f.is_valid(), f.errors)

    def test_self_paced_page_and_answer(self):
        s = services.create_slide(self.p, slide_type=Slide.POLL, question="Pick",
                                  options=[("Yes", False), ("No", False)])
        url = reverse("self_paced", args=[self.p.join_code])
        self.assertEqual(self.client.get(url).status_code, 200)
        opt = s.options.first()
        resp = self.client.post(reverse("self_paced_answer", args=[self.p.join_code]),
                                data=json.dumps({"slide_id": s.id, "option_id": opt.id}),
                                content_type="application/json")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["ok"])
        self.assertEqual(Response.objects.filter(slide=s).count(), 1)

    def test_self_paced_page_sets_csrf_cookie_and_post_needs_it(self):
        from django.test import Client
        c = Client(enforce_csrf_checks=True)
        s = services.create_slide(self.p, slide_type=Slide.SCALE, question="r")
        url = reverse("self_paced_answer", args=[self.p.join_code])
        body = json.dumps({"slide_id": s.id, "value": 3})
        self.assertEqual(c.post(url, data=body, content_type="application/json").status_code, 403)
        page = c.get(reverse("self_paced", args=[self.p.join_code]))
        token = page.cookies["csrftoken"].value
        ok = c.post(url, data=body, content_type="application/json", HTTP_X_CSRFTOKEN=token)
        self.assertEqual(ok.status_code, 200)

    def test_self_paced_off_means_404_and_no_answers(self):
        q = make_presentation(self.user)
        self.assertEqual(self.client.get(reverse("self_paced", args=[q.join_code])).status_code, 404)
        s = services.create_slide(q, slide_type=Slide.SCALE, question="r")
        resp = self.client.post(reverse("self_paced_answer", args=[q.join_code]),
                                data=json.dumps({"slide_id": s.id, "value": 3}), content_type="application/json")
        self.assertEqual(resp.status_code, 404)

    def test_self_paced_respects_closed_and_bad_json(self):
        s = services.create_slide(self.p, slide_type=Slide.SCALE, question="r")
        url = reverse("self_paced_answer", args=[self.p.join_code])
        self.assertEqual(self.client.post(url, data="not json", content_type="application/json").status_code, 400)
        self.p.accepting_responses = False
        self.p.save()
        resp = self.client.post(url, data=json.dumps({"slide_id": s.id, "value": 3}), content_type="application/json")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"], "closed")

    def test_self_paced_quiz_reveals_after_answer(self):
        s = services.create_slide(self.p, slide_type=Slide.QUIZ, question="2+2",
                                  options=[("3", False), ("4", True)])
        right = s.options.get(is_correct=True)
        resp = self.client.post(reverse("self_paced_answer", args=[self.p.join_code]),
                                data=json.dumps({"slide_id": s.id, "option_id": right.id}),
                                content_type="application/json")
        j = resp.json()
        self.assertEqual(j["correct_option_id"], right.id)
        self.assertGreaterEqual(j["mine"]["points"], 100)

    def test_self_paced_page_never_leaks_quiz_answer(self):
        s = services.create_slide(self.p, slide_type=Slide.QUIZ, question="2+2",
                                  options=[("3", False), ("4", True)])
        html = self.client.get(reverse("self_paced", args=[self.p.join_code])).content.decode()
        self.assertNotIn("correct_option_id", html)
        self.assertNotIn("is_correct", html)

    def test_branding_applies_to_canvas_only(self):
        self.client.force_login(self.user)
        resp = self.client.post(reverse("presentation_settings", args=[self.p.pk]),
                                {"title": "Demo", "theme": "modern_minimal", "max_per_ip": 0,
                                 "brand_color": "#ff0066", "self_paced": "on"})
        self.assertEqual(resp.status_code, 302)
        self.p.refresh_from_db()
        self.assertEqual(self.p.brand_color, "#FF0066")
        self.assertIn("--primary:#FF0066", self.p.brand_style)
        services.create_slide(self.p, slide_type=Slide.POLL, question="q", options=[("a", False), ("b", False)])
        page = self.client.get(reverse("present", args=[self.p.pk])).content.decode()
        cut = page.index('id="slide-canvas"')
        self.assertIn("--primary:#FF0066", page[cut:cut + 300])
        self.assertNotIn("--primary:#FF0066", page[:cut])

    def test_branding_rejects_bad_color(self):
        self.client.force_login(self.user)
        self.client.post(reverse("presentation_settings", args=[self.p.pk]),
                         {"title": "Demo", "theme": "modern_minimal", "max_per_ip": 0, "brand_color": "red;}"})
        self.p.refresh_from_db()
        self.assertEqual(self.p.brand_color, "")
        self.assertEqual(self.p.brand_style, "")

    def test_branded_pptx_still_builds(self):
        from . import pptx_export
        self.p.brand_color = "#FF0066"
        self.p.save()
        services.create_slide(self.p, slide_type=Slide.POLL, question="q", options=[("a", False), ("b", False)])
        self.assertEqual(pptx_export.build_pptx(self.p)[:2], b"PK")

    def test_pptx_export_includes_points100(self):
        from . import pptx_export
        self._points_slide()
        self.assertEqual(pptx_export.build_pptx(self.p)[:2], b"PK")

    def test_rtl_flag_renders_dir(self):
        self.p.rtl = True
        self.p.save()
        services.create_slide(self.p, slide_type=Slide.CONTENT, question="q", options=[("a", False)])
        self.assertIn('dir="rtl"', self.client.get(reverse("self_paced", args=[self.p.join_code])).content.decode())

    def test_pptx_import(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from pptx import Presentation as Deck
        deck = Deck()
        s1 = deck.slides.add_slide(deck.slide_layouts[1])
        s1.shapes.title.text = "Welcome"
        s1.placeholders[1].text = "Point one\nPoint two"
        s2 = deck.slides.add_slide(deck.slide_layouts[5])
        s2.shapes.title.text = "Second"
        buf = io.BytesIO()
        deck.save(buf)
        self.client.force_login(self.user)
        resp = self.client.post(reverse("presentation_import"),
                                {"file": SimpleUploadedFile("My Deck.pptx", buf.getvalue())})
        self.assertEqual(resp.status_code, 302)
        imp = Presentation.objects.exclude(pk=self.p.pk).get()
        self.assertEqual(imp.owner, self.user)
        self.assertEqual(imp.title, "My Deck")
        slides = list(imp.slides.all())
        self.assertEqual([x.question for x in slides], ["Welcome", "Second"])
        self.assertEqual([o.text for o in slides[0].options.all()], ["Point one", "Point two"])

    def test_pptx_import_rejects_garbage_and_requires_login(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        up = SimpleUploadedFile("x.pptx", b"not a zip")
        self.assertEqual(self.client.post(reverse("presentation_import"), {"file": up}).status_code, 302)
        self.assertEqual(Presentation.objects.count(), 1)
        self.client.force_login(self.user)
        resp = self.client.post(reverse("presentation_import"),
                                {"file": SimpleUploadedFile("x.pptx", b"not a zip")}, follow=True)
        self.assertEqual(Presentation.objects.count(), 1)
        self.assertContains(resp, "could not read")


class SessionLifecycleTests(TransactionTestCase):
    """Lobby -> live -> ended is saved on the server, so a refresh never reopens an ended session."""

    def setUp(self):
        self.user = make_user()
        self.p = make_presentation(self.user, session_status="lobby")
        self.slide = services.create_slide(self.p, slide_type=Slide.POLL, question="Fav?",
                                           options=[("A", False), ("B", False)])

    def communicator(self, user=None, pid=None):
        code = self.p.join_code
        comm = WebsocketCommunicator(PollConsumer.as_asgi(), f"/ws/p/{code}/")
        comm.scope["url_route"] = {"kwargs": {"code": code}}
        comm.scope["user"] = user or AnonymousUser()
        comm.scope["session"] = {"pid": pid} if pid else {}
        return comm

    async def test_audience_waits_in_lobby_but_presenter_sees_the_slide(self):
        host, aud = self.communicator(user=self.user), self.communicator(pid="a")
        await host.connect()
        await aud.connect()
        host_state = await host.receive_json_from()
        aud_state = await aud.receive_json_from()
        self.assertEqual(host_state["status"], "lobby")
        self.assertEqual(host_state["slide"]["question"], "Fav?")
        self.assertIsNone(aud_state["slide"])
        self.assertTrue(aud_state["waiting"])
        await host.disconnect()
        await aud.disconnect()

    async def test_start_releases_the_audience_and_is_presenter_only(self):
        host, aud = self.communicator(user=self.user), self.communicator(pid="a")
        await host.connect()
        await aud.connect()
        await host.receive_json_from()
        await aud.receive_json_from()
        await aud.send_json_to({"type": "start"})
        self.assertTrue(await host.receive_nothing(timeout=0.5))
        await host.send_json_to({"type": "start"})
        await host.receive_json_from()
        started = await aud.receive_json_from()
        self.assertEqual(started["status"], "live")
        self.assertEqual(started["slide"]["question"], "Fav?")
        await host.disconnect()
        await aud.disconnect()

    async def test_ended_state_is_saved_for_late_joiners(self):
        host = self.communicator(user=self.user)
        await host.connect()
        await host.receive_json_from()
        await host.send_json_to({"type": "start"})
        await host.receive_json_from()
        await host.send_json_to({"type": "end_presentation"})
        ended = await host.receive_json_from()
        self.assertTrue(ended["ended"])
        late = self.communicator(pid="late")
        await late.connect()
        state = await late.receive_json_from()
        self.assertTrue(state["ended"])
        self.assertEqual(state["status"], "ended")
        await host.disconnect()
        await late.disconnect()

    async def test_presenter_can_ask_for_the_joined_count(self):
        host, aud = self.communicator(user=self.user), self.communicator(pid="a")
        await host.connect()
        await aud.connect()
        await host.receive_json_from()
        await aud.receive_json_from()
        await host.send_json_to({"type": "presence"})
        msg = await host.receive_json_from()
        self.assertEqual((msg["type"], msg["count"]), ("presence", 2))
        await host.disconnect()
        await aud.disconnect()


class NavigationCleanupTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.p = make_presentation(self.user)
        self.s = services.create_slide(self.p, slide_type=Slide.POLL, question="Q?",
                                       options=[("Yes", False), ("No", False)])
        self.client.force_login(self.user)

    def test_new_run_after_ending_opens_the_ready_screen(self):
        self.p.session_status = "ended"
        self.p.save()
        page = self.client.get(reverse("present", args=[self.p.pk]))
        self.assertContains(page, 'id="ready-overlay"')
        self.p.refresh_from_db()
        self.assertEqual(self.p.session_status, "lobby")

    def test_presenter_page_is_decluttered_and_self_hosts_chartjs(self):
        html = self.client.get(reverse("present", args=[self.p.pk])).content.decode()
        self.assertIn("polls/js/vendor/chart.umd.min.js", html)
        self.assertNotIn("cdn.jsdelivr.net", html)
        self.assertNotIn("join-banner", html)
        self.assertNotIn("share-whatsapp", html)
        # secondary actions live in the More menu, not in the control dock
        dock = html[html.index('presenter-control-dock'):]
        self.assertNotIn("presenter-reset-votes", dock[:dock.index("</nav>")])
        self.assertIn('id="more-menu"', html)
        self.assertIn('id="stage-timer-strip" hidden', html)

    def test_presentation_pages_share_a_tab_bar(self):
        for name in ("manage", "presentation_responses", "presentation_report", "presentation_sessions"):
            html = self.client.get(reverse(name, args=[self.p.pk])).content.decode()
            self.assertIn('aria-label="Presentation sections"', html, name)

    def test_sidebar_is_flat_and_global(self):
        html = self.client.get(reverse("presentations_list")).content.decode()
        side = html[html.index('class="workspace-sidebar"'):html.index("</aside>")]
        self.assertIn(reverse("presentations_list"), side)
        self.assertIn(reverse("forms_dashboard"), side)
        self.assertNotIn(reverse("theme_gallery"), side)
        self.assertNotIn("THIS PRESENTATION", side)
        self.assertNotIn("export.csv", side)

    def test_legacy_form_buttons_are_gone_from_livepoll_pages(self):
        for url in (reverse("presentations_list"), reverse("manage", args=[self.p.pk])):
            html = self.client.get(url).content.decode()
            self.assertNotIn(reverse("form_view", args=[self.p.join_code]), html)
            self.assertNotIn(reverse("form_create"), html)

    def test_dashboard_labels_are_honest(self):
        html = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn("Audience reached", html)
        self.assertNotIn("Live participants", html)

    def test_duplicate_slide_copies_options_after_the_original(self):
        later = services.create_slide(self.p, slide_type=Slide.SCALE, question="Later")
        resp = self.client.post(reverse("slide_duplicate", args=[self.s.pk]))
        self.assertEqual(resp.status_code, 302)
        order = [s.question for s in self.p.slides.all()]
        self.assertEqual(order, ["Q?", "Q?", "Later"])
        copy = self.p.slides.all()[1]
        self.assertEqual([o.text for o in copy.options.all()], ["Yes", "No"])
        self.assertEqual(copy.responses.count(), 0)
        later.refresh_from_db()
        self.assertEqual(later.order, 2)

    def test_duplicate_slide_is_owner_only_and_post_only(self):
        self.assertEqual(self.client.get(reverse("slide_duplicate", args=[self.s.pk])).status_code, 405)
        other = make_user("other")
        self.client.force_login(other)
        self.assertEqual(self.client.post(reverse("slide_duplicate", args=[self.s.pk])).status_code, 404)

    def test_archiving_returns_the_session_to_the_lobby(self):
        services.archive_session(self.p, "Run 1")
        self.p.refresh_from_db()
        self.assertEqual(self.p.session_status, "lobby")


class PhaseTwoTests(TestCase):
    """Editor thumbnails and drag handle, archived-run detail and export, quiz podium and rank."""

    def setUp(self):
        self.user = make_user()
        self.p = make_presentation(self.user)
        self.poll = services.create_slide(self.p, slide_type=Slide.POLL, question="Colour?",
                                          options=[("Red", False), ("Blue", False)])
        self.quiz = services.create_slide(self.p, slide_type=Slide.QUIZ, question="2+2?",
                                          options=[("3", False), ("4", True)])
        self.client.force_login(self.user)

    def _vote(self, pid, slide, option):
        services.save_answer(self.p.id, pid, {"slide_id": slide.id, "option_id": option.id})

    def _play(self):
        # the quiz must be the slide on screen for answers to count
        self.p.current_index = 1
        self.p.save()
        right = self.quiz.options.get(is_correct=True)
        wrong = self.quiz.options.get(is_correct=False)
        self._vote("a", self.quiz, right)
        self._vote("b", self.quiz, wrong)
        self._vote("c", self.quiz, right)

    def test_editor_cards_have_thumbnail_and_drag_handle(self):
        html = self.client.get(reverse("manage", args=[self.p.pk])).content.decode()
        self.assertEqual(html.count('class="drag-handle"'), 2)
        self.assertEqual(html.count("slide-thumb slide-canvas"), 2)
        self.assertIn("Colour?", html[html.index("slide-thumb"):])

    def test_rank_for(self):
        self._play()
        rank_a, players = services.rank_for(self.p.id, "a")
        self.assertEqual(players, 2)  # b answered wrong and scored nothing
        self.assertIn(rank_a, (1, 2))
        self.assertEqual(services.rank_for(self.p.id, "b")[0], None)
        self.assertEqual(services.rank_for(self.p.id, "nobody")[0], None)

    def test_podium_only_for_ended_quiz_sessions(self):
        self._play()
        self.assertNotIn("podium", services.build_state(self.p))
        self.p.session_status = "ended"
        self.p.save()
        state = services.build_state(self.p)
        self.assertEqual(len(state["podium"]), 2)
        self.assertGreaterEqual(state["podium"][0]["points"], state["podium"][1]["points"])

    def test_no_podium_without_a_quiz(self):
        q = make_presentation(self.user, session_status="ended")
        services.create_slide(q, slide_type=Slide.POLL, question="x", options=[("a", False), ("b", False)])
        self.assertNotIn("podium", services.build_state(q))

    def test_session_detail_and_csv(self):
        self._vote("a", self.poll, self.poll.options.first())
        self._vote("b", self.poll, self.poll.options.first())
        run = services.archive_session(self.p, "Morning, run =1")
        page = self.client.get(reverse("presentation_session_detail", args=[self.p.pk, run.pk]))
        self.assertContains(page, "Morning, run =1")
        self.assertContains(page, "Colour?")
        self.assertContains(page, "Red")
        csv_resp = self.client.get(reverse("presentation_session_export", args=[self.p.pk, run.pk]))
        self.assertEqual(csv_resp["Content-Type"], "text/csv")
        rows = list(csv.reader(io.StringIO(csv_resp.content.decode())))
        red = next(r for r in rows if r[3] == "Red")
        self.assertEqual((red[2], red[4], red[5]), ("Colour?", "2", "100"))

    def test_archive_keeps_the_leaderboard(self):
        self._play()
        run = services.archive_session(self.p, "Quiz night")
        board = run.data_snapshot["leaderboard"]
        self.assertEqual(len(board), 2)
        page = self.client.get(reverse("presentation_session_detail", args=[self.p.pk, run.pk]))
        self.assertContains(page, "Quiz leaderboard")

    def test_removed_option_does_not_break_the_history_page(self):
        self._vote("a", self.poll, self.poll.options.first())
        run = services.archive_session(self.p, "Old")
        self.poll.options.all().delete()
        page = self.client.get(reverse("presentation_session_detail", args=[self.p.pk, run.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "(option removed)")

    def test_history_pages_are_owner_only(self):
        run = services.archive_session(self.p, "Mine")
        self.client.force_login(make_user("intruder"))
        for name in ("presentation_session_detail", "presentation_session_export"):
            self.assertEqual(self.client.get(reverse(name, args=[self.p.pk, run.pk])).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("presentation_session_detail", args=[self.p.pk, run.pk])).status_code, 302)

    def test_sessions_list_links_to_detail_and_csv(self):
        run = services.archive_session(self.p, "Linked")
        html = self.client.get(reverse("presentation_sessions", args=[self.p.pk])).content.decode()
        self.assertIn(reverse("presentation_session_detail", args=[self.p.pk, run.pk]), html)
        self.assertIn(reverse("presentation_session_export", args=[self.p.pk, run.pk]), html)


class PhaseThreeTests(TestCase):
    """Presenter notes, background picture, delete-with-undo markup."""

    def setUp(self):
        self.user = make_user()
        self.p = make_presentation(self.user)
        self.client.force_login(self.user)

    def test_notes_are_saved_and_returned_to_the_editor(self):
        resp = self.client.post(reverse("manage", args=[self.p.pk]), {
            "type": "poll", "question": "Q?", "notes": "Say hello first", "option_text": ["a", "b"], "quiz_correct": "0"})
        self.assertEqual(resp.status_code, 302)
        s = self.p.slides.get()
        self.assertEqual(s.notes, "Say hello first")
        data = self.client.get(reverse("slide_edit", args=[s.pk])).json()
        self.assertEqual(data["notes"], "Say hello first")
        self.client.post(reverse("slide_edit", args=[s.pk]), {
            "type": "poll", "question": "Q2?", "notes": "Changed", "option_text": ["a", "b"], "quiz_correct": "0"})
        s.refresh_from_db()
        self.assertEqual((s.question, s.notes), ("Q2?", "Changed"))

    def test_notes_only_in_presenter_state(self):
        s = services.create_slide(self.p, slide_type=Slide.CONTENT, question="Hi", options=[("x", False)], notes="secret")
        self.assertEqual(services.build_state(self.p, is_presenter=True)["slide"]["notes"], "secret")
        self.assertEqual(services.build_state(self.p)["slide"]["notes"], "")
        # even a presenter-built state is stripped before an audience member sees it
        shown = services.audience_view(services.build_state(self.p, is_presenter=True))
        self.assertEqual(shown["slide"]["notes"], "")

    def test_notes_never_reach_the_audience_page_or_self_paced_page(self):
        services.create_slide(self.p, slide_type=Slide.CONTENT, question="Hi", options=[("x", False)], notes="TOPSECRET")
        self.p.self_paced = True
        self.p.save()
        self.client.logout()
        self.assertNotContains(self.client.get(reverse("audience", args=[self.p.join_code])), "TOPSECRET")
        self.assertNotContains(self.client.get(reverse("self_paced", args=[self.p.join_code])), "TOPSECRET")

    def test_duplicate_keeps_notes(self):
        s = services.create_slide(self.p, slide_type=Slide.POLL, question="Q", options=[("a", False), ("b", False)], notes="keep me")
        copy = services.duplicate_slide(s)
        self.assertEqual(copy.notes, "keep me")

    def test_ranking_and_points_slides_can_be_edited(self):
        for kind, opts in (("ranking", "a\nb\nc"), ("points100", "a\nb\nc"), ("truefalse", "True\nFalse")):
            f = SlideForm({"type": kind, "question": "x", "options": opts})
            self.assertTrue(f.is_valid(), (kind, f.errors))

    def test_background_style_is_safe_and_canvas_only(self):
        from unittest.mock import PropertyMock, patch
        evil = '/media/a").evil{x:y};(1).png'
        with patch.object(Presentation, "background_url", new_callable=PropertyMock, return_value=evil):
            style = self.p.canvas_style
        self.assertTrue(style.startswith("--bg-image:url(\""))
        inner = style[len('--bg-image:url("'):-len('");')]
        for bad in ('"', ")", "(", ";", " "):
            self.assertNotIn(bad, inner)

    def test_background_upload_applies_to_the_canvas_only(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (20, 12), "#336699").save(buf, "PNG")
        resp = self.client.post(reverse("presentation_settings", args=[self.p.pk]), {
            "title": "Demo", "theme": "modern_minimal", "max_per_ip": 0,
            "background_image": SimpleUploadedFile("bg.png", buf.getvalue(), content_type="image/png")})
        self.assertEqual(resp.status_code, 302)
        self.p.refresh_from_db()
        self.assertTrue(self.p.background_url)
        services.create_slide(self.p, slide_type=Slide.POLL, question="q", options=[("a", False), ("b", False)])
        page = self.client.get(reverse("present", args=[self.p.pk])).content.decode()
        cut = page.index('id="slide-canvas"')
        self.assertIn("--bg-image", page[cut:cut + 400])
        self.assertIn("data-bg", page[cut:cut + 400])
        self.assertNotIn("--bg-image", page[:cut])
        # remove it again
        self.client.post(reverse("presentation_settings", args=[self.p.pk]), {
            "title": "Demo", "theme": "modern_minimal", "max_per_ip": 0, "remove_background": "on"})
        self.p.refresh_from_db()
        self.assertEqual(self.p.background_url, "")
        self.p.background_image.delete(save=False)

    def test_non_image_background_is_rejected(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.client.post(reverse("presentation_settings", args=[self.p.pk]), {
            "title": "Demo", "theme": "modern_minimal", "max_per_ip": 0,
            "background_image": SimpleUploadedFile("evil.png", b"<script>alert(1)</script>", content_type="image/png")})
        self.p.refresh_from_db()
        self.assertEqual(self.p.background_url, "")

    def test_delete_form_uses_the_undo_flow(self):
        services.create_slide(self.p, slide_type=Slide.POLL, question="Q", options=[("a", False), ("b", False)])
        html = self.client.get(reverse("manage", args=[self.p.pk])).content.decode()
        self.assertIn('class="js-delete-slide"', html)
        self.assertNotIn("Delete this question and its answers?", html)


class RemoteStartTests(TransactionTestCase):
    async def test_phone_remote_can_start_the_session(self):
        user = await database_sync_to_async(make_user)()
        p = await database_sync_to_async(make_presentation)(user, session_status="lobby")
        await database_sync_to_async(services.create_slide)(
            p, slide_type=Slide.POLL, question="Q?", options=[("a", False), ("b", False)])
        token = services.get_remote_token(p)
        remote = WebsocketCommunicator(PollConsumer.as_asgi(), f"/ws/p/{p.join_code}/?token={token}")
        remote.scope["url_route"] = {"kwargs": {"code": p.join_code}}
        remote.scope["user"] = AnonymousUser()
        remote.scope["session"] = {}
        remote.scope["query_string"] = f"token={token}".encode()
        await remote.connect()
        first = await remote.receive_json_from()
        self.assertEqual(first["status"], "lobby")
        self.assertEqual(first["slide"]["question"], "Q?")  # the remote is a presenter: it sees the slide
        await remote.send_json_to({"type": "start"})
        started = await remote.receive_json_from()
        self.assertEqual(started["status"], "live")
        await remote.disconnect()

    async def test_bad_token_cannot_start(self):
        user = await database_sync_to_async(make_user)("h2")
        p = await database_sync_to_async(make_presentation)(user, session_status="lobby")
        await database_sync_to_async(services.create_slide)(
            p, slide_type=Slide.POLL, question="Q?", options=[("a", False), ("b", False)])
        fake = WebsocketCommunicator(PollConsumer.as_asgi(), f"/ws/p/{p.join_code}/")
        fake.scope["url_route"] = {"kwargs": {"code": p.join_code}}
        fake.scope["user"] = AnonymousUser()
        fake.scope["session"] = {"pid": "x"}
        fake.scope["query_string"] = b"token=forged"
        await fake.connect()
        await fake.receive_json_from()
        await fake.send_json_to({"type": "start"})
        self.assertTrue(await fake.receive_nothing(timeout=0.5))
        await fake.disconnect()


class InternalLoginTests(TestCase):
    """No public registration. Login card on the home page, e-mail + password, safe redirects."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.user = User.objects.create_user("asha@example.com", email="asha@example.com",
                                             password="Tide-Canvas-9084", first_name="Asha")

    # --- the three checks asked for
    def test_unauthenticated_dashboard_redirects_to_home(self):
        resp = self.client.get("/dashboard/")
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], "/?next=/dashboard/")

    def test_valid_login_redirects_to_dashboard(self):
        resp = self.client.post("/login/", {"username": "asha@example.com", "password": "Tide-Canvas-9084"})
        self.assertRedirects(resp, "/dashboard/")
        self.assertEqual(self.client.get("/dashboard/").status_code, 200)

    def test_signup_is_gone(self):
        self.assertEqual(self.client.get("/signup/").status_code, 404)
        self.assertEqual(self.client.post("/signup/", {"username": "x", "password1": "y", "password2": "y"}).status_code, 404)

    # --- home page
    def test_home_has_login_card_join_box_and_no_registration_links(self):
        html = self.client.get("/").content.decode()
        self.assertIn('id="login-card"', html)
        self.assertIn('name="code"', html)            # the public join box stays
        self.assertIn('id="login-email"', html)
        self.assertIn('id="login-password"', html)
        low = html.lower()
        for word in ("sign up", "signup", "create free account", "create account", "register"):
            self.assertNotIn(word, low, word)

    def test_authenticated_home_redirects_to_dashboard(self):
        self.client.force_login(self.user)
        resp = self.client.get("/")
        self.assertRedirects(resp, "/dashboard/", fetch_redirect_response=False)

    def test_login_page_is_the_home_page(self):
        self.assertRedirects(self.client.get("/login/"), "/", fetch_redirect_response=False)
        self.assertRedirects(self.client.get("/accounts/login/"), "/", fetch_redirect_response=False)

    # --- login behaviour
    def test_wrong_password_rerenders_home_with_inline_error(self):
        resp = self.client.post("/login/", {"username": "asha@example.com", "password": "nope"})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "do not match")
        self.assertContains(resp, 'id="login-card"')
        self.assertContains(resp, "data-has-error")
        self.assertContains(resp, 'value="asha@example.com"')   # the email is kept, the password is not
        self.assertNotContains(resp, "Tide-Canvas-9084")
        # the error page keeps the full home navbar (it is answered from /login/)
        self.assertContains(resp, 'id="home-primary-nav"')
        self.assertContains(resp, 'href="#faq"')

    def test_blank_fields_show_field_errors(self):
        resp = self.client.post("/login/", {"username": "", "password": ""})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "required")

    def test_email_is_case_insensitive_and_username_still_works(self):
        resp = self.client.post("/login/", {"username": "  ASHA@Example.com ", "password": "Tide-Canvas-9084"})
        self.assertRedirects(resp, "/dashboard/")
        self.client.logout()
        User.objects.create_user("old_user", email="", password="pw-12345-xyz")
        resp = self.client.post("/login/", {"username": "old_user", "password": "pw-12345-xyz"})
        self.assertRedirects(resp, "/dashboard/")

    def test_login_by_a_separate_email_field(self):
        User.objects.create_user("jdoe", email="jane@example.com", password="pw-12345-xyz")
        resp = self.client.post("/login/", {"username": "Jane@Example.com", "password": "pw-12345-xyz"})
        self.assertRedirects(resp, "/dashboard/")

    def test_inactive_account_cannot_log_in(self):
        self.user.is_active = False
        self.user.save()
        resp = self.client.post("/login/", {"username": "asha@example.com", "password": "Tide-Canvas-9084"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self.client.get("/dashboard/").status_code, 302)

    def test_next_is_followed_only_when_it_stays_on_this_site(self):
        ok = self.client.post("/login/", {"username": "asha@example.com", "password": "Tide-Canvas-9084",
                                          "next": "/presentations/"})
        self.assertRedirects(ok, "/presentations/")
        self.client.logout()
        for evil in ("https://evil.example/steal", "//evil.example/x", "javascript:alert(1)"):
            resp = self.client.post("/login/", {"username": "asha@example.com", "password": "Tide-Canvas-9084", "next": evil})
            self.assertRedirects(resp, "/dashboard/", fetch_redirect_response=False)
            self.client.logout()

    def test_next_from_a_protected_page_reaches_the_login_card(self):
        html = self.client.get("/?next=/presentations/").content.decode()
        self.assertIn('name="next" value="/presentations/"', html)
        html = self.client.get("/?next=https://evil.example/").content.decode()
        self.assertNotIn("evil.example", html)

    def test_login_card_has_csrf_and_cookies_are_http_only(self):
        from django.conf import settings
        from django.test import Client
        c = Client(enforce_csrf_checks=True)
        self.assertEqual(c.post("/login/", {"username": "asha@example.com", "password": "Tide-Canvas-9084"}).status_code, 403)
        self.assertContains(c.get("/"), "csrfmiddlewaretoken")
        self.assertTrue(settings.SESSION_COOKIE_HTTPONLY)

    def test_five_failures_lock_the_account_for_the_lockout_period(self):
        for _ in range(5):
            self.assertEqual(self.client.post("/login/", {"username": "asha@example.com", "password": "bad"}).status_code, 200)
        locked = self.client.post("/login/", {"username": "asha@example.com", "password": "Tide-Canvas-9084"})
        self.assertEqual(locked.status_code, 429)
        self.assertContains(locked, "Too many failed attempts", status_code=429)
        self.assertEqual(self.client.get("/dashboard/").status_code, 302)

    def test_production_cookie_flags(self):
        import importlib, os
        from unittest import mock
        env = {"DEBUG": "0", "SECRET_KEY": "x" * 60, "ALLOWED_HOSTS": "example.com"}
        with mock.patch.dict(os.environ, env):
            import config.settings as s
            s = importlib.reload(s)
            self.assertTrue(s.SESSION_COOKIE_SECURE)
            self.assertTrue(s.CSRF_COOKIE_SECURE)
            self.assertTrue(s.SESSION_COOKIE_HTTPONLY)
            self.assertEqual(s.LOGIN_URL, "/")
            self.assertEqual(s.LOGIN_REDIRECT_URL, "/dashboard/")
        importlib.reload(s)

    # --- logout
    def test_logout_is_post_only_and_goes_home(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get("/logout/").status_code, 405)
        resp = self.client.post("/logout/")
        self.assertRedirects(resp, "/", fetch_redirect_response=False)
        self.assertEqual(self.client.get("/dashboard/").status_code, 302)

    # --- what stays public / what is protected
    def test_audience_routes_stay_public_and_internal_pages_need_login(self):
        p = make_presentation(self.user)
        self.assertEqual(self.client.get(reverse("audience", args=[p.join_code])).status_code, 200)
        self.assertEqual(self.client.post("/join/", {"code": p.join_code}).status_code, 302)
        for url in (f"/presentations/{p.pk}/", f"/presentations/{p.pk}/present/", f"/presentations/{p.pk}/report/",
                    f"/presentations/{p.pk}/responses/", "/presentations/", "/forms/", "/themes/", "/profile/",
                    f"/presentations/{p.pk}/remote/qr.svg"):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 302, url)
            self.assertTrue(resp["Location"].startswith("/?next="), url)

    def test_remote_qr_is_owner_only(self):
        p = make_presentation(self.user)
        self.client.force_login(make_user("intruder"))
        self.assertEqual(self.client.get(f"/presentations/{p.pk}/remote/qr.svg").status_code, 404)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(f"/presentations/{p.pk}/remote/qr.svg").status_code, 200)


class CreatePresenterCommandTests(TestCase):
    def run_cmd(self, *args):
        from django.core.management import call_command
        out = io.StringIO()
        call_command("create_presenter", *args, stdout=out)
        return out.getvalue()

    def test_creates_a_non_staff_user_with_a_random_password_that_works(self):
        out = self.run_cmd("Sam@Example.com", "Sam", "Rivera")
        user = User.objects.get(username="sam@example.com")
        self.assertEqual((user.email, user.first_name, user.last_name), ("sam@example.com", "Sam", "Rivera"))
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        password = re.search(r"Temporary password: (\S+)", out).group(1)
        self.assertGreaterEqual(len(password), 12)
        self.assertTrue(user.check_password(password))
        resp = self.client.post("/login/", {"username": "sam@example.com", "password": password})
        self.assertRedirects(resp, "/dashboard/")

    def test_each_run_makes_a_different_password(self):
        a = re.search(r"Temporary password: (\S+)", self.run_cmd("a@example.com", "A")).group(1)
        b = re.search(r"Temporary password: (\S+)", self.run_cmd("b@example.com", "B")).group(1)
        self.assertNotEqual(a, b)

    def test_rejects_bad_or_duplicate_email(self):
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):
            self.run_cmd("not-an-email", "X")
        self.run_cmd("dup@example.com", "Dup")
        with self.assertRaises(CommandError):
            self.run_cmd("DUP@example.com", "Dup Again")
        self.assertEqual(User.objects.filter(email="dup@example.com").count(), 1)


class AdminCreatesUsersTests(TestCase):
    def test_admin_add_user_form_has_email_and_staff_off_by_default(self):
        admin_user = User.objects.create_superuser("boss", "boss@example.com", "pw-boss-12345")
        self.client.force_login(admin_user)
        resp = self.client.get("/admin/auth/user/add/")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'name="email"')
        self.client.post("/admin/auth/user/add/", {
            "username": "new@example.com", "email": "new@example.com", "first_name": "New",
            "password1": "Tide-Canvas-9084", "password2": "Tide-Canvas-9084"})
        created = User.objects.get(username="new@example.com")
        self.assertFalse(created.is_staff)
        self.client.logout()
        self.assertRedirects(self.client.post("/login/", {"username": "new@example.com", "password": "Tide-Canvas-9084"}), "/dashboard/")


class QuizExtrasTests(TestCase):
    """Explanations, the live leaderboard, self-paced results and the quiz bank."""

    def setUp(self):
        self.user = make_user()
        self.p = make_presentation(self.user)
        self.q1 = services.create_slide(self.p, slide_type=Slide.QUIZ, question="Q1?", explanation="Because 4.",
                                        options=[("3", False), ("4", True)])
        self.q2 = services.create_slide(self.p, slide_type=Slide.QUIZ, question="Q2?", explanation="Because 9.",
                                        options=[("8", False), ("9", True)])
        for pid, name in (("a", "Asha"), ("b", "Ben"), ("c", "Chen")):
            Participant.objects.create(presentation=self.p, pid=pid, nickname=name)
        self.client.force_login(self.user)

    def _answer(self, pid, slide, correct):
        opt = slide.options.get(is_correct=correct)
        services.save_answer(self.p.id, pid, {"slide_id": slide.id, "option_id": opt.id})

    def _goto(self, slide, voting_open=True):
        self.p.current_index = list(self.p.slides.all()).index(slide)
        self.p.save()
        slide.voting_open = voting_open
        slide.save()

    # ---- explanation
    def test_explanation_is_saved_from_the_editor_and_offered_for_editing(self):
        self.client.post(reverse("manage", args=[self.p.pk]), {
            "type": "quiz", "question": "Q3?", "explanation": "Because reasons", "option_text": ["x", "y"], "quiz_correct": "1"})
        s = self.p.slides.get(question="Q3?")
        self.assertEqual(s.explanation, "Because reasons")
        self.assertEqual(self.client.get(reverse("slide_edit", args=[s.pk])).json()["explanation"], "Because reasons")

    def test_explanation_reaches_the_audience_only_with_the_reveal(self):
        self._goto(self.q1, voting_open=True)
        raw = services.build_state(self.p, is_presenter=True)
        self.assertEqual(raw["slide"]["explanation"], "Because 4.")           # the presenter always has it
        hidden = services.audience_view(raw)
        self.assertEqual(hidden["slide"]["explanation"], "")
        self.assertIsNone(hidden["slide"]["correct_option_id"])
        self._goto(self.q1, voting_open=False)
        shown = services.audience_view(services.build_state(self.p))
        self.assertEqual(shown["slide"]["explanation"], "Because 4.")

    def test_duplicate_keeps_the_explanation(self):
        self.assertEqual(services.duplicate_slide(self.q1).explanation, "Because 4.")

    # ---- live leaderboard
    def test_board_before_the_reveal_never_shows_this_questions_points(self):
        self._goto(self.q1)
        self._answer("a", self.q1, True)
        board = services.quiz_board(self.p, self.q1, revealed=False)
        self.assertEqual(board, [])  # nobody has points from earlier questions, and Q1 is not counted yet
        shown = services.audience_view(services.build_state(self.p, is_presenter=True))
        self.assertIsNone(shown["slide"]["leaderboard"])

    def test_board_after_the_reveal_and_movement(self):
        # round 1: Asha right, Ben right (a bit later), Chen wrong
        self._goto(self.q1)
        self._answer("a", self.q1, True)
        self._answer("b", self.q1, True)
        self._answer("c", self.q1, False)
        # round 2: only Chen is right
        self._goto(self.q2)
        before = services.quiz_board(self.p, self.q2, revealed=False)
        self.assertEqual([e["name"] for e in before], ["Asha", "Ben"] if before[0]["points"] >= before[1]["points"] else ["Ben", "Asha"])
        self._answer("c", self.q2, True)
        self._answer("a", self.q2, False)
        self._answer("b", self.q2, False)
        after = services.quiz_board(self.p, self.q2, revealed=True)
        self.assertEqual(after[0]["rank"], 1)
        self.assertEqual(len(after), 3)
        chen = next(e for e in after if e["name"] == "Chen")
        self.assertIsNone(chen["delta"])                      # new on the board
        asha = next(e for e in after if e["name"] == "Asha")
        self.assertIn(asha["delta"], (0, -1, -2))             # she cannot have moved up

    def test_state_marks_the_board_live_until_locked(self):
        self._goto(self.q1)
        self.assertTrue(services.build_state(self.p, is_presenter=True)["slide"]["leaderboard_live"])
        self._goto(self.q1, voting_open=False)
        self.assertFalse(services.build_state(self.p, is_presenter=True)["slide"]["leaderboard_live"])

    def test_rank_info_reports_places_gained(self):
        self._goto(self.q1)
        self._answer("a", self.q1, True)
        self._answer("b", self.q1, False)
        self._goto(self.q2)
        self._answer("b", self.q2, True)
        self._answer("a", self.q2, False)
        rank_b, players, moved_b = services.rank_info(self.p.id, "b", exclude_slide_id=self.q2.id)
        self.assertEqual((rank_b, players), (1, 2))
        self.assertEqual(moved_b, None)  # Ben had no points before round 2
        rank_a, _, moved_a = services.rank_info(self.p.id, "a", exclude_slide_id=self.q2.id)
        self.assertEqual(moved_a, 1 - rank_a)  # she was 1st before round 2, so any drop is negative
        self.assertEqual(services.rank_info(self.p.id, "nobody")[0], None)

    # ---- self-paced
    def _sp(self):
        self.p.self_paced = True
        self.p.save()
        self.client.logout()

    def test_self_paced_explanation_only_after_answering(self):
        self._sp()
        html = self.client.get(reverse("self_paced", args=[self.p.join_code])).content.decode()
        self.assertNotIn("Because 4.", html)
        right = self.q1.options.get(is_correct=True)
        j = self.client.post(reverse("self_paced_answer", args=[self.p.join_code]),
                             data=json.dumps({"slide_id": self.q1.id, "option_id": right.id}),
                             content_type="application/json").json()
        self.assertEqual(j["explanation"], "Because 4.")
        html = self.client.get(reverse("self_paced", args=[self.p.join_code])).content.decode()
        self.assertIn("Because 4.", html)       # now answered, so it may appear
        self.assertNotIn("Because 9.", html)    # the unanswered question stays secret

    def test_self_paced_restart_deletes_only_my_answers(self):
        self._sp()
        url = reverse("self_paced", args=[self.p.join_code])
        self.client.get(url)
        pid = self.client.session["pid"]
        right = self.q1.options.get(is_correct=True)
        self.client.post(reverse("self_paced_answer", args=[self.p.join_code]),
                         data=json.dumps({"slide_id": self.q1.id, "option_id": right.id}), content_type="application/json")
        self._answer("b", self.q1, True)  # someone else
        self.assertEqual(Response.objects.filter(slide=self.q1).count(), 2)
        resp = self.client.post(reverse("self_paced_restart", args=[self.p.join_code]))
        self.assertEqual(resp.json(), {"ok": True})
        self.assertFalse(Response.objects.filter(participant_id=pid).exists())
        self.assertEqual(Response.objects.filter(slide=self.q1, participant_id="b").count(), 1)
        self.assertEqual(self.client.get(reverse("self_paced_restart", args=[self.p.join_code])).status_code, 405)

    def test_restart_needs_self_paced_mode(self):
        self.client.logout()
        self.assertEqual(self.client.post(reverse("self_paced_restart", args=[self.p.join_code])).status_code, 404)

    def test_shuffle_and_limit_are_saved_and_passed_to_the_page(self):
        resp = self.client.post(reverse("presentation_settings", args=[self.p.pk]), {
            "title": "Demo", "theme": "modern_minimal", "max_per_ip": 0, "self_paced": "on",
            "shuffle_options": "on", "question_limit": "1"})
        self.assertEqual(resp.status_code, 302)
        self.p.refresh_from_db()
        self.assertTrue(self.p.shuffle_options)
        self.assertEqual(self.p.question_limit, 1)
        self.client.logout()
        html = self.client.get(reverse("self_paced", args=[self.p.join_code])).content.decode()
        self.assertIn("window.SP_SHUFFLE = true", html)
        self.assertIn("window.SP_LIMIT = 1", html)

    # ---- audience phone gets rank + board on the reveal
    def test_audience_view_strips_board_while_voting(self):
        self._goto(self.q1)
        state = services.audience_view(services.build_state(self.p, is_presenter=True))
        self.assertIsNone(state["slide"]["leaderboard"])
        self.assertEqual(state["slide"]["explanation"], "")


class QuizBankCommandTests(TestCase):
    def run_cmd(self, *args):
        from django.core.management import call_command
        out = io.StringIO()
        call_command("load_quiz_bank", *args, stdout=out)
        return out.getvalue()

    def setUp(self):
        self.user = User.objects.create_user("t@example.com", email="t@example.com", password="pw-12345-xyz")

    def test_creates_one_deck_per_unit_plus_a_grand_challenge(self):
        out = self.run_cmd("t@example.com")
        decks = Presentation.objects.filter(owner=self.user)
        self.assertEqual(decks.count(), 6)
        self.assertIn("6 deck(s) created", out)
        total = sum(d.slides.count() for d in decks)
        self.assertEqual(total, 65 * 2)  # every question once in its unit and once in the grand challenge
        grand = decks.get(title__contains="Grand Challenge")
        self.assertEqual(grand.slides.count(), 65)
        self.assertEqual(grand.question_limit, 15)
        self.assertTrue(all(d.self_paced and d.shuffle_options for d in decks))

    def test_every_question_has_one_correct_option_and_an_explanation(self):
        self.run_cmd("t@example.com")
        for s in Slide.objects.filter(presentation__owner=self.user):
            self.assertEqual(s.type, Slide.QUIZ)
            self.assertEqual(s.options.filter(is_correct=True).count(), 1, s.question)
            self.assertEqual(s.options.count(), 4)
            self.assertTrue(s.explanation, s.question)

    def test_known_answers_are_correct(self):
        self.run_cmd("t@example.com")
        def right(text):
            s = Slide.objects.filter(presentation__owner=self.user, question__startswith=text).first()
            return s.options.get(is_correct=True).text
        self.assertEqual(right("Using the IQR rule"), "23.75")
        self.assertEqual(right("1,000 bills: 200 bread"), "50%")
        self.assertEqual(right("For the same data, the lift"), "3.33")
        self.assertEqual(right("TP = 40, FN = 10"), "80%")
        self.assertEqual(right("Using Sales = 0.7"), "₹13.3 lakh")

    def test_running_twice_does_not_duplicate(self):
        self.run_cmd("t@example.com")
        out = self.run_cmd("t@example.com")
        self.assertIn("0 deck(s) created, 6 already existed", out)
        self.assertEqual(Presentation.objects.filter(owner=self.user).count(), 6)

    def test_unknown_owner_is_an_error(self):
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):
            self.run_cmd("nobody@example.com")


class QuestionLimitFieldTests(TestCase):
    def test_limit_is_optional_and_capped(self):
        user = make_user()
        p = make_presentation(user)
        self.client.force_login(user)
        url = reverse("presentation_settings", args=[p.pk])
        base = {"title": "Demo", "theme": "modern_minimal", "max_per_ip": 0}
        self.client.post(url, base)
        p.refresh_from_db()
        self.assertEqual(p.question_limit, 0)
        self.client.post(url, {**base, "question_limit": "9999"})
        p.refresh_from_db()
        self.assertEqual(p.question_limit, 200)


class SlideStyleAndVariantTests(TestCase):
    """Text formatting saved per slide, plus the Heading / Text / Image content slides."""

    def setUp(self):
        self.user = make_user()
        self.other = make_user("other")
        self.p = make_presentation(self.user)
        self.client.login(username="host", password="pw-12345-xyz")
        self.slide = services.create_slide(
            self.p, slide_type=Slide.POLL, question="Pick one", options=[("A", False), ("B", False)]
        )

    def edit(self, style, client=None):
        return (client or self.client).post(
            reverse("slide_edit", args=[self.slide.pk]),
            {"type": "poll", "question": "Pick one", "option_text": ["A", "B"], "style": json.dumps(style), "ajax": "1"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

    def test_clean_style_keeps_only_safe_values(self):
        self.assertEqual(
            services.clean_style({"size": "xl", "bold": True, "align": "right", "color": "#B42318", "evil": "x"}),
            {"size": "xl", "bold": True, "align": "right", "color": "#b42318"},
        )
        self.assertEqual(services.clean_style({"color": "red;background:url(x)", "size": "huge", "align": "up", "bold": "yes"}), {})
        self.assertEqual(services.clean_style("not json"), {})

    def test_style_is_saved_and_returned(self):
        res = self.edit({"size": "lg", "italic": True, "color": "#0f7b5f"})
        self.assertEqual(res.json()["style"], {"size": "lg", "italic": True, "color": "#0f7b5f"})
        self.slide.refresh_from_db()
        self.assertEqual(self.slide.style["size"], "lg")
        data = self.client.get(reverse("slide_edit", args=[self.slide.pk])).json()
        self.assertEqual(data["style"]["color"], "#0f7b5f")

    def test_unsafe_style_is_dropped_on_save(self):
        res = self.edit({"color": "red;x", "size": "huge", "variant": "heading"})
        self.assertEqual(res.json()["style"], {})  # a normal slide cannot be turned into a variant this way

    def test_style_reaches_the_audience_state_and_duplicates(self):
        self.edit({"align": "center", "bold": True})
        state = services.build_state(self.p)
        self.assertEqual(state["slide"]["style"], {"align": "center", "bold": True})
        self.slide.refresh_from_db()
        copy = services.duplicate_slide(self.slide)
        self.assertEqual(copy.style, {"align": "center", "bold": True})

    def test_other_users_cannot_change_a_slides_style(self):
        c = self.client_class()
        c.login(username="other", password="pw-12345-xyz")
        res = self.edit({"size": "xl"}, client=c)
        self.assertEqual(res.status_code, 404)
        self.slide.refresh_from_db()
        self.assertEqual(self.slide.style, {})

    def test_heading_and_text_slides_are_created_without_extra_bullets(self):
        url = reverse("slide_create", args=[self.p.pk])
        heading = self.client.post(url, {"type": "content", "variant": "heading", "ajax": "1"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest").json()
        self.assertEqual(heading["options"], [])
        self.assertEqual(heading["style"], {"variant": "heading"})
        text = self.client.post(url, {"type": "content", "variant": "text", "ajax": "1"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest").json()
        self.assertEqual(len(text["options"]), 1)

    def test_editing_a_heading_slide_keeps_its_variant(self):
        url = reverse("slide_create", args=[self.p.pk])
        sid = self.client.post(url, {"type": "content", "variant": "heading", "ajax": "1"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest").json()["id"]
        res = self.client.post(
            reverse("slide_edit", args=[sid]),
            {"type": "content", "question": "Welcome", "style": json.dumps({"size": "xl"}), "ajax": "1"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res.json()["style"], {"size": "xl", "variant": "heading"})

    def test_image_slide_needs_a_real_image(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        url = reverse("slide_create", args=[self.p.pk])
        before = self.p.slides.count()
        self.client.post(url, {"type": "content", "variant": "image"})
        self.assertEqual(self.p.slides.count(), before)  # no file -> nothing created
        fake = SimpleUploadedFile("x.txt", b"not an image", content_type="text/plain")
        self.client.post(url, {"type": "content", "variant": "image", "image": fake})
        self.assertEqual(self.p.slides.count(), before)  # not an image -> nothing created

    def test_response_count_on_the_responses_tab(self):
        answer(self.p, "u1", self.slide, option_id=self.slide.options.first().id)
        self.assertEqual(self.p.response_count, 1)
        page = self.client.get(reverse("manage", args=[self.p.pk]))
        self.assertContains(page, 'pres-tab-count">1<')


class FormSectionBranchingTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="branch_owner", password="pw-branch-123")
        self.client.login(username="branch_owner", password="pw-branch-123")
        from .form_models import Form
        self.form = Form.objects.create(
            owner=self.user,
            title="Segmented Form",
            status="published",
            accepting_responses=True,
        )

    def test_autosave_forward_branching_and_section_actions(self):
        payload = {
            "title": "Segmented Form",
            "description": "Role-based branching",
            "sections": [
                {
                    "id": None,
                    "temp_id": "sec_1",
                    "title": "Screening",
                    "after_section_action": "goto",
                    "goto_section": "sec_3",
                    "questions": [
                        {
                            "id": None,
                            "temp_id": "q_1",
                            "title": "Select track",
                            "question_type": "multiple_choice",
                            "is_required": True,
                            "options": [
                                {"text": "Track A", "go_to_section_id": "sec_2"},
                                {"text": "Track B", "go_to_section_id": "sec_3"},
                            ],
                        }
                    ],
                },
                {
                    "id": None,
                    "temp_id": "sec_2",
                    "title": "Track A Details",
                    "after_section_action": "submit",
                    "questions": [
                        {
                            "id": None,
                            "temp_id": "q_2",
                            "title": "Track A Question",
                            "question_type": "short_answer",
                            "is_required": True,
                        }
                    ],
                },
                {
                    "id": None,
                    "temp_id": "sec_3",
                    "title": "Track B Details",
                    "after_section_action": "next",
                    "questions": [
                        {
                            "id": None,
                            "temp_id": "q_3",
                            "title": "Track B Question",
                            "question_type": "short_answer",
                            "is_required": True,
                        }
                    ],
                },
            ],
        }
        res = self.client.post(
            reverse("form_autosave_api", args=[self.form.pk]),
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["status"], "ok")
        self.assertIn("sec_1", body["section_id_map"])
        self.assertIn("sec_2", body["section_id_map"])
        self.assertIn("sec_3", body["section_id_map"])
        self.assertIn("q_1", body["question_id_map"])

        sections = list(self.form.sections.order_by("order"))
        self.assertEqual(len(sections), 3)
        self.assertEqual(sections[0].after_section_action, "goto")
        self.assertEqual(sections[0].goto_section_id, sections[2].pk)
        self.assertEqual(sections[1].after_section_action, "submit")

        opts = list(sections[0].questions.first().options.order_by("order"))
        self.assertEqual(opts[0].go_to_section_id, sections[1].pk)
        self.assertEqual(opts[1].go_to_section_id, sections[2].pk)

        # Public view should render submit button on Section 2 (not just last section)
        pub_res = self.client.get(reverse("public_form_view", args=[self.form.share_code]))
        self.assertEqual(pub_res.status_code, 200)
        self.assertContains(pub_res, 'name="visited_sections"')
        self.assertContains(pub_res, 'data-after-action="submit"')

        # Submitting Track A (sections 1 & 2) should succeed even though Section 3 has a required question
        q1 = sections[0].questions.first()
        q2 = sections[1].questions.first()
        submit_res = self.client.post(
            reverse("public_form_submit", args=[self.form.share_code]),
            {
                "visited_sections": f"{sections[0].pk},{sections[1].pk}",
                f"q_{q1.pk}": str(opts[0].pk),
                f"q_{q2.pk}": "My Track A Answer",
            },
        )
        self.assertEqual(submit_res.status_code, 200)
        self.assertEqual(self.form.responses.count(), 1)
        resp = self.form.responses.first()
        self.assertEqual(resp.answers.count(), 2)

        # Missing required question in a VISITED section must still fail cleanly (redirect with error)
        fail_res = self.client.post(
            reverse("public_form_submit", args=[self.form.share_code]),
            {
                "visited_sections": f"{sections[0].pk},{sections[1].pk}",
                f"q_{q1.pk}": str(opts[0].pk),
            },
        )
        self.assertEqual(fail_res.status_code, 302)
        self.assertEqual(self.form.responses.count(), 1)

    def test_form_templates_create_expected_structures(self):
        from .form_models import Form
        # Branched template (Event RSVP) via template_id
        res_rsvp = self.client.post(
            reverse("form_create_from_template"),
            {"template_id": "rsvp"},
        )
        self.assertEqual(res_rsvp.status_code, 302)
        rsvp_form = Form.objects.order_by("-id").first()
        self.assertEqual(rsvp_form.title, "Event RSVP")
        self.assertEqual(rsvp_form.sections.count(), 3)
        secs = list(rsvp_form.sections.order_by("order"))
        self.assertEqual(secs[1].after_section_action, "submit")
        opts = list(secs[0].questions.order_by("order")[1].options.order_by("order"))
        self.assertEqual(opts[0].go_to_section_id, secs[1].pk)
        self.assertEqual(opts[1].go_to_section_id, secs[2].pk)

        # Quiz template via template_id
        res_quiz = self.client.post(
            reverse("form_create_from_template"),
            {"template_id": "quiz"},
        )
        self.assertEqual(res_quiz.status_code, 302)
        quiz_form = Form.objects.order_by("-id").first()
        self.assertEqual(quiz_form.title, "General Knowledge Assessment Quiz")
        self.assertTrue(quiz_form.is_quiz)
        self.assertEqual(quiz_form.total_points, 35)


class FormsQAFixTests(TestCase):
    """Regression tests for the forms QA pass (data loss, settings, grids, validation, editing, security)."""

    def setUp(self):
        from .form_models import Form, FormSection, FormQuestion, FormOption
        self.owner = make_user("forms_qa_owner")
        self.client.force_login(self.owner)
        self.form = Form.objects.create(owner=self.owner, title="QA form", status="published")
        self.sec = FormSection.objects.create(form=self.form, title="", order=0)
        self.mc = FormQuestion.objects.create(form=self.form, section=self.sec, title="Pick", question_type="multiple_choice", order=0)
        self.a = FormOption.objects.create(question=self.mc, text="A", order=0)
        self.b = FormOption.objects.create(question=self.mc, text="B", order=1)

    def submit(self, data, client=None, share=None):
        from django.test import Client
        c = client or Client()
        return c.post(reverse("public_form_submit", args=[share or self.form.share_code]), data)

    def structure(self):
        page = self.client.get(reverse("form_editor", args=[self.form.pk])).content.decode()
        raw = re.search(r'<script id="form-structure-data" type="application/json">(.*?)</script>', page, re.S).group(1)
        return json.loads(raw)

    def autosave(self, payload):
        return self.client.post(reverse("form_autosave_api", args=[self.form.pk]), json.dumps(payload), content_type="application/json")

    def test_editing_form_keeps_existing_answers(self):
        from .form_models import QuestionResponse
        self.assertEqual(self.submit({f"q_{self.mc.pk}": str(self.a.pk)}).status_code, 200)
        struct = self.structure()
        struct["title"] = "Renamed"
        struct["sections"][0]["questions"][0]["options"][0]["text"] = "A (edited)"
        self.assertEqual(self.autosave(struct).status_code, 200)
        ans = QuestionResponse.objects.get(question=self.mc)
        self.assertEqual([o.pk for o in ans.selected_options.all()], [self.a.pk])
        self.a.refresh_from_db()
        self.assertEqual(self.a.text, "A (edited)")

    def test_autosave_returns_option_id_map_and_removes_deleted_options(self):
        struct = self.structure()
        opts = struct["sections"][0]["questions"][0]["options"]
        struct["sections"][0]["questions"][0]["options"] = [opts[0], {"id": None, "temp_id": "opt_x", "text": "C"}]
        body = self.autosave(struct).json()
        self.assertIn("opt_x", body["option_id_map"])
        self.assertEqual(list(self.mc.options.values_list("text", flat=True)), ["A", "C"])

    def test_saving_settings_keeps_form_open_and_saves_close_date(self):
        r = self.client.post(reverse("form_update_settings_api", args=[self.form.pk]), json.dumps({
            "is_quiz": False, "accepting_responses": True, "collect_emails": False, "limit_one_response": False,
            "release_scores_immediately": True, "show_submit_another": True, "max_responses": "",
            "close_date": "2099-01-01T10:00", "confirmation_message": "Thanks!",
        }), content_type="application/json")
        self.assertEqual(r.status_code, 200)
        self.form.refresh_from_db()
        self.assertTrue(self.form.is_accepting)
        self.assertTrue(self.form.show_submit_another)
        self.assertEqual(self.form.close_date.year, 2099)
        self.assertEqual(self.form.max_responses, 0)
        page = self.client.get(reverse("form_editor", args=[self.form.pk])).content.decode()
        self.assertRegex(page, r'name="accepting_responses" checked')
        bad = self.client.post(reverse("form_update_settings_api", args=[self.form.pk]), json.dumps({"close_date": "soon"}), content_type="application/json")
        self.assertEqual(bad.status_code, 400)

    def test_grid_alias_and_answers_are_saved(self):
        from .form_models import FormQuestion, QuestionResponse
        struct = self.structure()
        struct["sections"][0]["questions"].append({
            "id": None, "temp_id": "q_grid", "title": "Grid", "question_type": "multiple_choice_grid", "is_required": True,
            "rows": [{"text": "R1"}, {"text": "R2"}], "columns": [{"text": "C1"}, {"text": "C2"}],
        })
        self.autosave(struct)
        grid = FormQuestion.objects.get(title="Grid")
        self.assertEqual(grid.question_type, "mc_grid")
        r1, r2 = grid.grid_rows.all()
        c1, c2 = grid.grid_columns.all()
        page = self.client.get(reverse("public_form_view", args=[self.form.share_code]))
        self.assertContains(page, f'name="q_{grid.pk}_row_{r1.pk}"')
        self.assertEqual(self.submit({f"q_{grid.pk}_row_{r1.pk}": str(c1.pk), f"q_{grid.pk}_row_{r2.pk}": str(c2.pk)}).status_code, 200)
        self.assertEqual(QuestionResponse.objects.get(question=grid).grid_data, {str(r1.pk): str(c1.pk), str(r2.pk): str(c2.pk)})
        missing = self.submit({f"q_{grid.pk}_row_{r1.pk}": str(c1.pk)})
        self.assertEqual(missing.status_code, 302)

    def test_import_questions_via_ajax(self):
        from .form_models import Form, FormSection, FormQuestion
        src = Form.objects.create(owner=self.owner, title="Source")
        s = FormSection.objects.create(form=src, order=0)
        FormQuestion.objects.create(form=src, section=s, title="Imported Q", question_type="email", order=0)
        r = self.client.post(reverse("form_import_questions_api", args=[self.form.pk]), {"source_form_id": src.pk}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(r.json()["status"], "ok")
        self.assertTrue(self.form.questions.filter(title="Imported Q", question_type="email").exists())
        other = make_user("forms_qa_other")
        foreign = Form.objects.create(owner=other, title="Not yours")
        self.assertEqual(self.client.post(reverse("form_import_questions_api", args=[self.form.pk]), {"source_form_id": foreign.pk}).status_code, 404)

    def test_theme_and_font_are_saved_and_validated(self):
        self.autosave({"theme_preset": "purple_creative", "font_style": "serif", "header_color": "red;}"})
        self.form.refresh_from_db()
        self.assertEqual((self.form.theme_preset, self.form.font_style, self.form.header_color), ("purple_creative", "serif", "#14213D"))
        self.autosave({"theme": "not-a-theme"})
        self.form.refresh_from_db()
        self.assertEqual(self.form.theme_preset, "purple_creative")

    def test_email_and_phone_questions_render_and_validate(self):
        from .form_models import FormQuestion
        email = FormQuestion.objects.create(form=self.form, section=self.sec, title="Email", question_type="email", order=1)
        phone = FormQuestion.objects.create(form=self.form, section=self.sec, title="Phone", question_type="phone", order=2)
        legacy = FormQuestion.objects.create(form=self.form, section=self.sec, title="Mail", question_type="short_answer", validation_type="email", order=3)
        page = self.client.get(reverse("public_form_view", args=[self.form.share_code]))
        self.assertContains(page, f'type="email" name="q_{email.pk}"')
        self.assertContains(page, f'type="tel" name="q_{phone.pk}"')
        self.assertContains(page, f'type="email" name="q_{legacy.pk}"')
        base = {f"q_{self.mc.pk}": str(self.a.pk)}
        self.assertEqual(self.submit({**base, f"q_{email.pk}": "not-an-email"}).status_code, 302)
        self.assertEqual(self.submit({**base, f"q_{phone.pk}": "abc"}).status_code, 302)
        self.assertEqual(self.submit({**base, f"q_{legacy.pk}": "nope"}).status_code, 302)
        self.assertEqual(self.form.responses.count(), 0)
        ok = self.submit({**base, f"q_{email.pk}": "a@b.co", f"q_{phone.pk}": "+91 98765 43210", f"q_{legacy.pk}": "x@y.org"})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(self.form.responses.count(), 1)

    def test_templates_use_email_and_phone_types(self):
        from .form_models import Form
        self.client.post(reverse("form_create_from_template"), {"template_id": "event_reg"})
        f = Form.objects.filter(owner=self.owner).order_by("-id").first()
        self.assertTrue(f.questions.filter(title="Email Address", question_type="email").exists())

    def test_limit_one_response_applies_to_anonymous_browser(self):
        from django.test import Client
        self.form.limit_one_response = True
        self.form.save()
        c = Client()
        self.assertEqual(self.submit({f"q_{self.mc.pk}": str(self.a.pk)}, client=c).status_code, 200)
        self.assertEqual(self.submit({f"q_{self.mc.pk}": str(self.b.pk)}, client=c).status_code, 302)
        self.assertContains(c.get(reverse("public_form_view", args=[self.form.share_code])), "already responded")
        self.assertEqual(self.form.responses.count(), 1)

    def test_respondent_can_edit_response_with_link(self):
        from django.test import Client
        from .form_models import FormResponse
        self.form.allow_response_editing = True
        self.form.save()
        c = Client()
        done = self.submit({f"q_{self.mc.pk}": str(self.a.pk)}, client=c)
        resp = FormResponse.objects.get(form=self.form)
        self.assertContains(done, f"?edit={resp.edit_token}")
        page = c.get(reverse("public_form_view", args=[self.form.share_code]) + f"?edit={resp.edit_token}")
        self.assertContains(page, "Editing your response")
        self.assertRegex(page.content.decode(), rf'value="{self.a.pk}"[^>]*checked')
        self.submit({f"q_{self.mc.pk}": str(self.b.pk), "edit_token": resp.edit_token}, client=c)
        self.assertEqual(FormResponse.objects.filter(form=self.form).count(), 1)
        resp.refresh_from_db()
        self.assertIsNotNone(resp.edited_at)
        self.assertEqual([o.pk for o in resp.answers.get().selected_options.all()], [self.b.pk])
        self.form.allow_response_editing = False
        self.form.save()
        self.assertEqual(self.submit({f"q_{self.mc.pk}": str(self.a.pk), "edit_token": resp.edit_token}, client=c).status_code, 302)

    def test_qr_present_and_live_feed_are_owner_only(self):
        from django.test import Client
        anon = Client()
        for name in ("form_qr_code", "form_present", "form_live_data"):
            self.assertEqual(self.client.get(reverse(name, args=[self.form.pk])).status_code, 200, name)
            self.assertEqual(anon.get(reverse(name, args=[self.form.pk])).status_code, 302, name)
        stranger = Client()
        stranger.force_login(make_user("forms_qa_stranger"))
        self.assertEqual(stranger.get(reverse("form_qr_code", args=[self.form.pk])).status_code, 404)
        self.submit({f"q_{self.mc.pk}": str(self.a.pk)})
        data = self.client.get(reverse("form_live_data", args=[self.form.pk])).json()
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["questions"][0]["bars"][0]["count"], 1)

    def test_preview_bypass_needs_owner_and_does_not_save(self):
        from django.test import Client
        self.form.status = "draft"
        self.form.save()
        anon = Client()
        self.assertContains(anon.get(reverse("public_form_view", args=[self.form.share_code]) + "?preview=1"), "no longer accepting")
        r = self.submit({f"q_{self.mc.pk}": str(self.a.pk), "is_preview": "1"}, client=anon)
        self.assertEqual(r.status_code, 403)
        own = self.submit({f"q_{self.mc.pk}": str(self.a.pk), "is_preview": "1"}, client=self.client)
        self.assertContains(own, "not saved")
        self.assertEqual(self.form.responses.count(), 0)

    def test_branch_path_is_computed_on_the_server(self):
        from .form_models import FormSection, FormQuestion, FormOption
        s2 = FormSection.objects.create(form=self.form, title="Faculty", order=1, after_section_action="submit")
        s3 = FormSection.objects.create(form=self.form, title="Student", order=2)
        fq = FormQuestion.objects.create(form=self.form, section=s2, title="Dept", question_type="short_answer", required=True, order=0)
        sq = FormQuestion.objects.create(form=self.form, section=s3, title="Roll", question_type="short_answer", required=True, order=0)
        self.a.go_to_section = s2
        self.a.save()
        self.b.go_to_section = s3
        self.b.save()
        # Student path: Faculty's required question is skipped even without visited_sections
        self.assertEqual(self.submit({f"q_{self.mc.pk}": str(self.b.pk), f"q_{sq.pk}": "42"}).status_code, 200)
        # Claiming only section 1 was visited cannot skip the Student section's required question
        self.assertEqual(self.submit({f"q_{self.mc.pk}": str(self.b.pk), "visited_sections": str(self.sec.pk)}).status_code, 302)
        # Dropdown branching works too
        self.mc.question_type = "dropdown"
        self.mc.save()
        self.assertEqual(self.submit({f"q_{self.mc.pk}": str(self.a.pk), f"q_{fq.pk}": "Physics"}).status_code, 200)
        self.assertEqual(self.form.responses.count(), 2)

    def test_duplicate_keeps_branching_and_validation(self):
        from .form_models import Form, FormSection
        s2 = FormSection.objects.create(form=self.form, title="Next", order=1)
        self.a.go_to_section = s2
        self.a.save()
        self.mc.has_other_option = True
        self.mc.save()
        self.client.post(reverse("form_duplicate", args=[self.form.pk]))
        dup = Form.objects.filter(owner=self.owner, title="Copy of QA form").get()
        q = dup.questions.get(title="Pick")
        self.assertTrue(q.has_other_option)
        self.assertEqual(q.options.get(text="A").go_to_section.form_id, dup.pk)

    def test_other_option_checkbox_limits_and_responses_page(self):
        from .form_models import FormQuestion, FormOption
        cb = FormQuestion.objects.create(form=self.form, section=self.sec, title="Langs", question_type="checkboxes", order=1, has_other_option=True, max_selections=2)
        x = FormOption.objects.create(question=cb, text="Python", order=0)
        y = FormOption.objects.create(question=cb, text="Go", order=1)
        base = {f"q_{self.mc.pk}": str(self.a.pk)}
        self.assertEqual(self.submit({**base, f"q_{cb.pk}": [str(x.pk), str(y.pk), "__other__"], f"q_{cb.pk}_other": "Rust"}).status_code, 302)
        self.assertEqual(self.submit({**base, f"q_{cb.pk}": [str(x.pk), "__other__"], f"q_{cb.pk}_other": "Rust"}).status_code, 200)
        page = self.client.get(reverse("form_responses_view", args=[self.form.pk])).content.decode()
        self.assertIn("Python", page)
        self.assertIn("Other: Rust", page)
        self.assertIn("100%", page)
        csv_text = self.client.get(reverse("form_export_csv", args=[self.form.pk])).content.decode()
        self.assertIn("Python; Other: Rust", csv_text)

    def test_quiz_unanswered_question_counts_toward_possible_score(self):
        from .form_models import FormQuestion, FormOption
        self.form.is_quiz = True
        self.form.save()
        self.mc.points = 5
        self.mc.save()
        self.a.is_correct = True
        self.a.save()
        q2 = FormQuestion.objects.create(form=self.form, section=self.sec, title="Q2", question_type="multiple_choice", order=1, points=5)
        FormOption.objects.create(question=q2, text="yes", order=0, is_correct=True)
        done = self.submit({f"q_{self.mc.pk}": str(self.a.pk)})
        self.assertContains(done, "50% correct")
        resp = self.form.responses.get()
        self.assertEqual((resp.score, resp.total_possible_score), (5.0, 10.0))

    def test_publish_api_rejects_get(self):
        self.assertEqual(self.client.get(reverse("form_toggle_publish_api", args=[self.form.pk])).status_code, 405)

    def test_publish_redirect_ignores_external_next(self):
        r = self.client.post(reverse("form_toggle_publish", args=[self.form.pk]), {"next": "https://evil.example/"})
        self.assertEqual(r["Location"], reverse("forms_dashboard"))


class FormReorderTests(TestCase):
    def setUp(self):
        from .form_models import Form, FormSection, FormQuestion, FormOption
        self.owner = make_user("reorderowner")
        self.other = make_user("reorderother")
        self.client.force_login(self.owner)
        self.form = Form.objects.create(owner=self.owner, title="Reorder Form")
        self.s1 = FormSection.objects.create(form=self.form, title="Role", order=0)
        self.s2 = FormSection.objects.create(form=self.form, title="Student", order=1)
        self.s3 = FormSection.objects.create(form=self.form, title="Faculty", order=2)
        self.q1 = FormQuestion.objects.create(form=self.form, section=self.s1, title="Your Role", question_type="multiple_choice", order=0)
        self.q2 = FormQuestion.objects.create(form=self.form, section=self.s1, title="Email", question_type="short_answer", order=1)
        self.q3 = FormQuestion.objects.create(form=self.form, section=self.s2, title="Grade", question_type="short_answer", order=0)
        self.opt_fac = FormOption.objects.create(question=self.q1, text="Faculty", order=0, go_to_section=self.s3)

    def test_reorder_sections_and_move_questions_persists_and_preserves_branching(self):
        url = reverse("form_reorder_api", args=[self.form.pk])
        payload = {
            "sections": [
                {"id": self.s3.pk, "question_ids": [self.q2.pk]},
                {"id": self.s1.pk, "question_ids": [self.q1.pk]},
                {"id": self.s2.pk, "question_ids": [self.q3.pk]},
            ]
        }
        res = self.client.post(url, data=json.dumps(payload), content_type="application/json")
        self.assertEqual(res.status_code, 200)
        self.s1.refresh_from_db()
        self.s2.refresh_from_db()
        self.s3.refresh_from_db()
        self.q2.refresh_from_db()
        self.opt_fac.refresh_from_db()
        self.assertEqual((self.s3.order, self.s1.order, self.s2.order), (0, 1, 2))
        self.assertEqual((self.q2.section_id, self.q2.order), (self.s3.pk, 0))
        # Branching still targets Faculty section by ID after reorder
        self.assertEqual(self.opt_fac.go_to_section_id, self.s3.pk)

    def test_reorder_denied_for_non_owner(self):
        self.client.force_login(self.other)
        res = self.client.post(
            reverse("form_reorder_api", args=[self.form.pk]),
            data=json.dumps({"sections": []}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 404)


class FormExcelImportTests(TestCase):
    def setUp(self):
        from .form_models import Form, FormSection
        self.owner = make_user("impowner")
        self.other = make_user("impother")
        self.client.force_login(self.owner)
        self.form = Form.objects.create(owner=self.owner, title="Import Form")
        self.sec = FormSection.objects.create(form=self.form, title="General", order=0)

    def _make_xlsx(self, rows):
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        for r in rows:
            ws.append(r)
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        return buf.getvalue()

    def test_template_download(self):
        res = self.client.get(reverse("form_import_excel_template", args=[self.form.pk]))
        self.assertEqual(res.status_code, 200)
        self.assertIn("spreadsheetml", res["Content-Type"])

    def test_preview_validation_and_confirm_saves_valid_rows_in_order(self):
        import tempfile
        from pathlib import Path
        from django.core.files.uploadedfile import SimpleUploadedFile
        from django.test import override_settings

        data = self._make_xlsx([
            ["Section", "Question", "Type", "Options", "Required", "Go To Section"],
            ["Role", "Your role?", "multiple_choice", "Faculty, Student", "yes", "Faculty -> Faculty Info"],
            ["Faculty Info", "Department", "dropdown", "CSE; ECE", "no", ""],
            ["General", "", "short_answer", "", "no", ""],  # error: empty question
            ["General", "Bad type Q", "unknown_kind", "", "no", ""],  # error: unknown type
            ["General", "Missing opts Q", "checkbox", "", "no", ""],  # error: missing options
            ["General", "Bad branch Q", "multiple_choice", "A, B", "no", "A -> NonExistentSection"],  # error: invalid section
        ])
        with tempfile.TemporaryDirectory() as tmp:
            with override_settings(MEDIA_ROOT=tmp):
                up = SimpleUploadedFile("questions.xlsx", data, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                prev = self.client.post(reverse("form_import_excel_preview", args=[self.form.pk]), {"file": up})
                self.assertEqual(prev.status_code, 200)
                body = prev.json()
                self.assertEqual(body["valid_count"], 2)
                self.assertEqual(body["error_count"], 4)
                # Uploaded file stored in MEDIA_ROOT/imports/
                imports_files = list((Path(tmp) / "imports").glob("*.xlsx"))
                self.assertEqual(len(imports_files), 1)
                # Confirm only valid rows
                conf = self.client.post(
                    reverse("form_import_excel_confirm", args=[self.form.pk]),
                    data=json.dumps({"token": body["token"]}),
                    content_type="application/json",
                )
                self.assertEqual(conf.status_code, 200)
                self.assertEqual(conf.json()["imported"], 2)
                q_role = self.form.questions.get(title="Your role?")
                fac_sec = self.form.sections.get(title="Faculty Info")
                self.assertEqual(q_role.options.get(text="Faculty").go_to_section_id, fac_sec.pk)
                self.assertFalse(self.form.questions.filter(title="Bad type Q").exists())

    def test_rejects_bad_extension_empty_and_oversized_file(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        bad_ext = SimpleUploadedFile("bad.csv", b"a,b,c", content_type="text/csv")
        r1 = self.client.post(reverse("form_import_excel_preview", args=[self.form.pk]), {"file": bad_ext})
        self.assertEqual(r1.status_code, 400)
        empty = SimpleUploadedFile("empty.xlsx", b"", content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        r2 = self.client.post(reverse("form_import_excel_preview", args=[self.form.pk]), {"file": empty})
        self.assertEqual(r2.status_code, 400)
        big = SimpleUploadedFile("big.xlsx", b"x" * (5 * 1024 * 1024 + 10), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        r3 = self.client.post(reverse("form_import_excel_preview", args=[self.form.pk]), {"file": big})
        self.assertEqual(r3.status_code, 400)


class FormExcelExportTests(TestCase):
    def setUp(self):
        from .form_models import Form, FormSection, FormQuestion, FormOption, FormResponse, QuestionResponse
        self.owner = make_user("expowner")
        self.other = make_user("expother")
        self.client.force_login(self.owner)
        self.form = Form.objects.create(owner=self.owner, title="Export Form")
        self.s1 = FormSection.objects.create(form=self.form, title="Sec 1", order=0)
        self.s2 = FormSection.objects.create(form=self.form, title="Sec 2", order=1)
        self.q_cb = FormQuestion.objects.create(form=self.form, section=self.s1, title="Skills", question_type="checkboxes", order=0)
        self.o1 = FormOption.objects.create(question=self.q_cb, text="Python", order=0)
        self.o2 = FormOption.objects.create(question=self.q_cb, text="Django", order=1)
        self.q_txt = FormQuestion.objects.create(form=self.form, section=self.s2, title="Notes", question_type="short_answer", order=0)

        self.resp = FormResponse.objects.create(form=self.form, respondent_id="r1", respondent_email="alice@example.com", is_complete=True)
        a1 = QuestionResponse.objects.create(response=self.resp, question=self.q_cb)
        a1.selected_options.add(self.o1, self.o2)
        QuestionResponse.objects.create(response=self.resp, question=self.q_txt, text_value="Hello")

    def test_export_xlsx_content_summary_filters_and_history(self):
        import tempfile
        from pathlib import Path
        import openpyxl
        from django.test import override_settings
        from .form_models import ExportFile

        with tempfile.TemporaryDirectory() as tmp:
            with override_settings(MEDIA_ROOT=tmp):
                res = self.client.get(reverse("form_export_excel", args=[self.form.pk]))
                self.assertEqual(res.status_code, 200)
                self.assertIn("spreadsheetml", res["Content-Type"])
                wb = openpyxl.load_workbook(io.BytesIO(res.content))
                self.assertEqual(wb.sheetnames, ["Responses", "Summary"])
                rows = list(wb["Responses"].iter_rows(values_only=True))
                self.assertEqual(rows[0], ("Timestamp", "Respondent", "Skills", "Notes"))
                self.assertEqual(rows[1][1], "alice@example.com")
                self.assertEqual(rows[1][2], "Python, Django")
                self.assertEqual(rows[1][3], "Hello")
                sum_rows = list(wb["Summary"].iter_rows(values_only=True))
                self.assertTrue(any(r[2] == "Python" and r[3] == 1 for r in sum_rows))

                # Saved in MEDIA_ROOT/exports/<form_id>/ and ExportFile recorded
                exp = ExportFile.objects.get(form=self.form)
                self.assertTrue((Path(tmp) / exp.file_path).is_file())
                dl = self.client.get(reverse("form_export_download", args=[self.form.pk, exp.pk]))
                self.assertEqual(dl.status_code, 200)
                dl.close()

                # Section filter excludes Notes from Sec 2
                res_s1 = self.client.get(reverse("form_export_excel", args=[self.form.pk]), {"section_id": self.s1.pk})
                wb_s1 = openpyxl.load_workbook(io.BytesIO(res_s1.content))
                self.assertEqual(list(wb_s1["Responses"].iter_rows(values_only=True))[0], ("Timestamp", "Respondent", "Skills"))

                # Non-owner denied
                self.client.force_login(self.other)
                self.assertEqual(self.client.get(reverse("form_export_excel", args=[self.form.pk])).status_code, 404)
                self.assertEqual(self.client.get(reverse("form_export_download", args=[self.form.pk, exp.pk])).status_code, 404)

    def test_export_reuses_identical_file_and_csv_respects_filters_and_delete(self):
        import tempfile
        from pathlib import Path
        from django.test import override_settings
        from .form_models import ExportFile

        with tempfile.TemporaryDirectory() as tmp:
            with override_settings(MEDIA_ROOT=tmp):
                self.client.get(reverse("form_export_excel", args=[self.form.pk]))
                self.client.get(reverse("form_export_excel", args=[self.form.pk]))
                self.assertEqual(ExportFile.objects.filter(form=self.form).count(), 1)

                # CSV section filter excludes Notes from Sec 2
                csv_s1 = self.client.get(reverse("form_export_csv", args=[self.form.pk]), {"section_id": self.s1.pk}).content.decode()
                self.assertIn("Skills", csv_s1)
                self.assertNotIn("Notes", csv_s1)

                # Delete export removes record and file
                exp = ExportFile.objects.get(form=self.form)
                fpath = Path(tmp) / exp.file_path
                self.assertTrue(fpath.is_file())
                del_res = self.client.post(reverse("form_export_delete", args=[self.form.pk, exp.pk]))
                self.assertEqual(del_res.status_code, 302)
                self.assertFalse(ExportFile.objects.filter(pk=exp.pk).exists())
                self.assertFalse(fpath.exists())

    def test_autosave_blocks_unconfirmed_delete_of_question_with_answers(self):
        payload = {
            "title": self.form.title,
            "description": "",
            "sections": [
                {"id": self.s1.pk, "title": self.s1.title, "questions": []},
                {"id": self.s2.pk, "title": self.s2.title, "questions": [{"id": self.q_txt.pk, "title": "Notes", "question_type": "short_answer"}]},
            ],
        }
        res = self.client.post(reverse("form_autosave_api", args=[self.form.pk]), data=json.dumps(payload), content_type="application/json")
        self.assertEqual(res.status_code, 409)
        self.assertTrue(self.form.questions.filter(pk=self.q_cb.pk).exists())


class SecurityRegressionTests(TestCase):
    """Media exposure, dashboard XSS, leaderboard ownership, form-submit rate limit and one-response constraint."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.owner = make_user("sec_owner")
        self.intruder = make_user("sec_intruder")

    # ---- 1. private media is not public ------------------------------------------------
    def test_private_media_folders_are_not_served_without_login(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp, override_settings(MEDIA_ROOT=tmp):
            for rel in ("exports/1/a.xlsx", "imports/b.xlsx", "form_uploads/2026/12/c.pdf", "slides/2026/12/ok.png"):
                f = Path(tmp) / rel
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_bytes(b"secret")
            for rel in ("exports/1/a.xlsx", "imports/b.xlsx", "form_uploads/2026/12/c.pdf",
                        "slides/../exports/1/a.xlsx", "slides/..%2Fexports/1/a.xlsx", "EXPORTS/1/a.xlsx",
                        "slides\\..\\exports\\1\\a.xlsx"):
                self.assertEqual(self.client.get("/media/" + rel).status_code, 404, rel)
            ok = self.client.get("/media/slides/2026/12/ok.png")  # public images still work
            self.assertEqual(ok.status_code, 200)
            ok.close()  # release the file handle (needed on Windows before the folder is removed)

    def test_respondent_upload_download_is_owner_only(self):
        import tempfile
        from django.core.files.uploadedfile import SimpleUploadedFile
        from .form_models import Form, FormSection, FormQuestion, FormResponse, QuestionResponse
        with tempfile.TemporaryDirectory() as tmp, override_settings(MEDIA_ROOT=tmp):
            form = Form.objects.create(owner=self.owner, title="Uploads")
            sec = FormSection.objects.create(form=form, title="", order=0)
            q = FormQuestion.objects.create(form=form, section=sec, question_type="file_upload", title="CV", order=0)
            resp = FormResponse.objects.create(form=form, respondent_id="r1")
            ans = QuestionResponse.objects.create(response=resp, question=q, file=SimpleUploadedFile("cv.pdf", b"%PDF-private"))
            url = reverse("form_upload_download", args=[form.pk, ans.pk])
            self.assertEqual(self.client.get(url).status_code, 302)  # anonymous: sent to login
            self.client.force_login(self.intruder)
            self.assertEqual(self.client.get(url).status_code, 404)
            self.client.force_login(self.owner)
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200)
            self.assertIn("attachment", r["Content-Disposition"])
            self.assertEqual(b"".join(r.streaming_content), b"%PDF-private")
            r.close()
            self.assertEqual(self.client.get("/media/" + ans.file.name).status_code, 404)
            page = self.client.get(reverse("form_responses_view", args=[form.pk])).content.decode()
            self.assertIn(url, page)
            self.assertNotIn("/media/form_uploads", page)

    # ---- 2. dashboard XSS ----------------------------------------------------------------
    def test_responses_dashboard_cannot_be_broken_out_of_by_audience_text(self):
        p = make_presentation(self.owner)
        s = Slide.objects.create(presentation=p, type=Slide.TEXT, question="Say something", order=0)
        evil = "</script><img src=x onerror=alert(1)>"
        Participant.objects.create(presentation=p, pid="p1", nickname="x")
        Response.objects.create(slide=s, participant_id="p1", text=evil)
        self.client.force_login(self.owner)
        page = self.client.get(reverse("presentation_responses", args=[p.pk])).content.decode()
        self.assertNotIn(evil, page)
        self.assertNotIn("<img src=x onerror", page)
        raw = re.search(r'<script id="individual-data-json" type="application/json">(.*?)</script>', page, re.S).group(1)
        data = json.loads(raw)  # still valid JSON, and the text survives intact
        self.assertIn(evil, [a for row in data for a in row["answers"].values()])

    # ---- 3. leaderboard owner check -------------------------------------------------------
    def test_leaderboard_json_is_owner_only(self):
        p = make_presentation(self.owner)
        url = reverse("presentation_leaderboard_json", args=[p.pk])
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.intruder)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.owner)
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200)
        self.assertIn("leaderboard", r.json())

    # ---- 4a. rate limit ---------------------------------------------------------------------
    def _open_form(self, **kw):
        from .form_models import Form, FormSection, FormQuestion
        form = Form.objects.create(owner=self.owner, title="Open", status="published", **kw)
        sec = FormSection.objects.create(form=form, title="", order=0)
        q = FormQuestion.objects.create(form=form, section=sec, question_type="short_answer", title="Name", order=0)
        return form, q

    @override_settings(FORM_SUBMIT_MAX_PER_10MIN=3)
    def test_public_form_submit_is_rate_limited_per_address(self):
        from django.test import Client
        from .form_models import FormResponse
        form, q = self._open_form()
        url = reverse("public_form_submit", args=[form.share_code])
        for i in range(3):
            self.assertEqual(Client().post(url, {f"question_{q.pk}": f"n{i}"}).status_code, 200)
        r = Client().post(url, {f"question_{q.pk}": "spam"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(r.status_code, 429)
        self.assertEqual(FormResponse.objects.filter(form=form).count(), 3)
        # another address and another form are not affected
        self.assertEqual(Client().post(url, {f"question_{q.pk}": "ok"}, REMOTE_ADDR="10.9.9.9").status_code, 200)
        form2, q2 = self._open_form()
        self.assertEqual(Client().post(reverse("public_form_submit", args=[form2.share_code]), {f"question_{q2.pk}": "ok"}).status_code, 200)

    @override_settings(FORM_SUBMIT_MAX_PER_10MIN=1)
    def test_rate_limit_does_not_block_owner_preview(self):
        from .form_models import FormResponse
        form, q = self._open_form()
        url = reverse("public_form_submit", args=[form.share_code])
        self.client.force_login(self.owner)
        for _ in range(3):
            r = self.client.post(url, {f"question_{q.pk}": "x", "is_preview": "1"})
            self.assertEqual(r.status_code, 200)
        self.assertEqual(FormResponse.objects.filter(form=form).count(), 0)

    # ---- 4b. one response per person is enforced by the database ----------------------------
    def test_database_refuses_a_second_response_for_the_same_respondent(self):
        from django.db import IntegrityError, transaction
        from .form_models import FormResponse
        form, _ = self._open_form(limit_one_response=True)
        FormResponse.objects.create(form=form, respondent_id="same", unique_key="psame")
        with self.assertRaises(IntegrityError), transaction.atomic():
            FormResponse.objects.create(form=form, respondent_id="same", unique_key="psame")
        # rows without a key (forms that allow many responses) never collide
        FormResponse.objects.create(form=form, respondent_id="same")
        FormResponse.objects.create(form=form, respondent_id="same")

    def test_simultaneous_duplicate_submit_is_stopped_by_the_constraint(self):
        from django.test import Client
        from .form_models import FormResponse
        form, q = self._open_form(limit_one_response=True)
        url = reverse("public_form_submit", args=[form.share_code])
        c = Client()
        self.assertEqual(c.post(url, {f"question_{q.pk}": "first"}).status_code, 200)
        # Simulate the race: the "already submitted?" pre-check misses, the database must still refuse.
        with patch("polls.forms_views._existing_response", return_value=None):
            r = c.post(url, {f"question_{q.pk}": "second"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(r.status_code, 400)
        self.assertIn("already submitted", r.json()["message"])
        self.assertEqual(FormResponse.objects.filter(form=form).count(), 1)

    def test_forms_that_allow_many_responses_still_accept_them(self):
        from django.test import Client
        from .form_models import FormResponse
        form, q = self._open_form()
        url = reverse("public_form_submit", args=[form.share_code])
        c = Client()
        for i in range(3):
            self.assertEqual(c.post(url, {f"question_{q.pk}": f"v{i}"}).status_code, 200)
        self.assertEqual(FormResponse.objects.filter(form=form).count(), 3)
