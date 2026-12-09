import csv
import json
import datetime
import logging
import re
import uuid
from io import BytesIO

import qrcode
import qrcode.image.svg
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.utils.http import url_has_allowed_host_and_scheme
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Count
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_POST

from . import ai, services
from .forms import LoginForm, PresentationForm, PresentationSettingsForm, SlideForm
from .models import DEFAULT_THEME, Option, Participant, Presentation, Response, Slide, normalize_theme

logger = logging.getLogger(__name__)


def ensure_participant(request):
    """Give every browser an anonymous id, stored in the session cookie."""
    if "pid" not in request.session:
        request.session["pid"] = uuid.uuid4().hex


# ------------------------------------------------------------------ public
def _safe_next(request, value):
    """A ?next= value is used only if it stays on this site."""
    if value and url_has_allowed_host_and_scheme(
        value, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return value
    return ""


def _render_home(request, form=None, status=200):
    # A failed login is answered from /login/ but must look exactly like the home page (navbar, footer, drawer).
    if request.resolver_match:
        request.resolver_match.url_name = "home"
    return render(request, "polls/home.html", {
        "login_form": form or LoginForm(request),
        "next": _safe_next(request, request.POST.get("next") or request.GET.get("next")),
    }, status=status)


def home(request):
    if request.user.is_authenticated:
        return redirect(_safe_next(request, request.GET.get("next")) or settings.LOGIN_REDIRECT_URL)
    return _render_home(request)


def sw_js(request):
    """Minimal no-op service worker so browser PWA probes don't 404."""
    js = (
        "self.addEventListener('install', () => self.skipWaiting());\n"
        "self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));\n"
    )
    resp = HttpResponse(js, content_type="application/javascript")
    resp["Cache-Control"] = "no-cache"
    return resp


def favicon_ico(request):
    """Serve the brand icon at /favicon.ico to prevent browser 404s."""
    from pathlib import Path
    icon_path = Path(settings.BASE_DIR) / "polls" / "static" / "polls" / "img" / "agenticx-logo.jpg"
    if icon_path.exists():
        return FileResponse(open(icon_path, "rb"), content_type="image/jpeg")
    return HttpResponse(status=204)


def join(request):
    if request.method != "POST":
        q_code = "".join(ch for ch in request.GET.get("code", "") if ch.isdigit())
        if q_code and Presentation.objects.filter(join_code=q_code).exists():
            return redirect("audience", code=q_code)
        return redirect("home")

    import time
    now = time.time()
    fails = request.session.get("join_fails", 0)
    last_fail = request.session.get("join_last_fail", 0)
    if fails >= 5 and (now - last_fail) < 60:
        messages.error(request, "Too many invalid join attempts. Please wait 1 minute before trying again.")
        return redirect("home")

    code = "".join(ch for ch in request.POST.get("code", "") if ch.isdigit())
    if Presentation.objects.filter(join_code=code).exists():
        request.session["join_fails"] = 0
        return redirect("audience", code=code)

    request.session["join_fails"] = fails + 1
    request.session["join_last_fail"] = now
    messages.error(request, "We couldn't find a presentation with that code.")
    return redirect("home")


def audience(request, code):
    presentation = get_object_or_404(Presentation, join_code=code)
    ensure_participant(request)
    return render(request, "polls/audience.html", {"presentation": presentation})


# ------------------------------------------------------------- self-paced mode
SELF_PACED_TYPES = {
    Slide.CONTENT, Slide.POLL, Slide.TRUEFALSE, Slide.QUIZ, Slide.SCALE, Slide.TEXT,
    Slide.WORDCLOUD, Slide.QA, Slide.POINTS100, Slide.RANKING, Slide.PIN,
}


@ensure_csrf_cookie
def self_paced_view(request, code):
    """One page with every question: people answer in their own time, no presenter needed."""
    presentation = get_object_or_404(Presentation, join_code=code, self_paced=True)
    ensure_participant(request)
    pid = request.session["pid"]
    slides = []
    for s in presentation.slides.prefetch_related("options"):
        if s.type not in SELF_PACED_TYPES:
            continue
        mine = services.mine_for(presentation.id, pid, s.id)
        item = {
            "id": s.id, "type": s.type, "question": s.question,
            "image_url": s.effective_image_url,
            "options": [{"id": o.id, "text": o.text} for o in s.options.all()],
            "bullets": [o.text for o in s.options.all()] if s.type == Slide.CONTENT else [],
            "scale": {"min": s.scale_min, "max": s.scale_max,
                      "min_label": s.scale_min_label, "max_label": s.scale_max_label},
            "answered": bool(mine["count"]),
            "vote": mine["vote"],
            "points": mine["points"],
        }
        if s.type == Slide.QUIZ and mine["count"]:
            item["correct_option_id"] = next((o.id for o in s.options.all() if o.is_correct), None)
            item["explanation"] = s.explanation  # revealed only once this person has answered
        slides.append(item)
    return render(request, "polls/self_paced.html", {
        "presentation": presentation,
        "slides_json": slides,
        "open": presentation.accepting_responses,
    })


@require_POST
def self_paced_restart(request, code):
    """Play again: forget this browser's own answers (nobody else's) so the questions can be answered anew."""
    presentation = get_object_or_404(Presentation, join_code=code, self_paced=True)
    pid = request.session.get("pid")
    if pid:
        Response.objects.filter(slide__presentation=presentation, participant_id=pid).delete()
    return JsonResponse({"ok": True})


@require_POST
def self_paced_answer(request, code):
    from django.core.cache import cache

    presentation = get_object_or_404(Presentation, join_code=code, self_paced=True)
    ensure_participant(request)
    pid = request.session["pid"]
    try:
        content = json.loads(request.body.decode("utf-8") or "{}")
        if not isinstance(content, dict):
            raise ValueError
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "bad_request"}, status=400)

    key = f"sp:{presentation.id}:{pid}"
    cache.add(key, 0, 600)
    try:
        used = cache.incr(key)
    except ValueError:
        used = 1
    if used > 200:
        return JsonResponse({"error": "slow_down"}, status=429)

    ip_hash = services.hash_ip(_request_ip(request))
    result = services.save_answer(presentation.id, pid, content, ip_hash, self_paced=True)
    if "error" in result:
        return JsonResponse({"error": result["error"]}, status=400)
    slide = Slide.objects.prefetch_related("options").get(id=result["slide_id"])
    payload = {"ok": True, "mine": services.mine_for(presentation.id, pid, slide.id)}
    if slide.type == Slide.QUIZ:
        payload["correct_option_id"] = next((o.id for o in slide.options.all() if o.is_correct), None)
        payload["explanation"] = slide.explanation
    if result.get("broadcast"):
        try:
            services.broadcast(presentation.id, {
                "type": "results", "slide_id": slide.id, "results": services.results_data(slide)})
        except Exception:
            logger.warning("self-paced broadcast failed", exc_info=True)
    return JsonResponse(payload)


# Folders under MEDIA_ROOT that hold private data (exports, import uploads, respondent files).
# They are never served from /media/; owners get them through login-protected views instead.
PRIVATE_MEDIA_DIRS = {"exports", "imports", "form_uploads"}


def media_serve(request, path):
    """Serve public media (slide images, logos, backgrounds) but never the private folders."""
    import posixpath
    from django.views.static import serve as static_serve

    clean = posixpath.normpath(str(path).replace("\\", "/")).lstrip("/")
    if clean.split("/", 1)[0].lower() in PRIVATE_MEDIA_DIRS:
        raise Http404
    return static_serve(request, path, document_root=settings.MEDIA_ROOT)


def _request_ip(request):
    ip = request.META.get("REMOTE_ADDR", "")
    if settings.TRUST_PROXY_HEADERS:
        forwarded = [p.strip() for p in request.META.get("HTTP_X_FORWARDED_FOR", "").split(",") if p.strip()]
        if forwarded:
            ip = forwarded[-1]  # the entry added by our own proxy
    return ip


def _login_key(request, username):
    return "login-fail:" + services.hash_ip(f"{_request_ip(request)}|{(username or '').strip().lower()}")


def login_view(request):
    """POST /login/ : sign in, or show the home page again with the error under the form."""
    from django.core.cache import cache

    if request.method != "POST":
        return redirect("home")
    if request.user.is_authenticated:
        return redirect(settings.LOGIN_REDIRECT_URL)
    form = LoginForm(request, data=request.POST)
    key = _login_key(request, request.POST.get("username"))
    if cache.get(key, 0) >= settings.LOGIN_MAX_FAILURES:
        form.is_valid()
        form.errors.clear()
        form.add_error(None, "Too many failed attempts. Please wait a few minutes and try again.")
        return _render_home(request, form, status=429)
    if form.is_valid():
        cache.delete(key)
        login(request, form.get_user())
        return redirect(_safe_next(request, request.POST.get("next")) or settings.LOGIN_REDIRECT_URL)
    cache.set(key, cache.get(key, 0) + 1, settings.LOGIN_LOCKOUT_SECONDS)
    return _render_home(request, form)


def robots_txt(request):
    body = "\n".join([
        "User-agent: *", "Allow: /", "Disallow: /admin/", "Disallow: /presentations/", "Disallow: /platform-admin/", "",
    ])
    return HttpResponse(body, content_type="text/plain")


def error_404(request, exception=None):
    return render(request, "404.html", status=404)


def error_500(request):
    return render(request, "500.html", status=500)


# --------------------------------------------------------------- presenter
@login_required
def dashboard(request):
    """Workspace dashboard: totals plus recent presentations and forms."""
    from .form_models import Form, FormResponse

    presentations = request.user.presentations.all()
    forms = Form.objects.filter(owner=request.user).exclude(status="archived")
    live_responses = Response.objects.filter(slide__presentation__owner=request.user)
    form_responses = FormResponse.objects.filter(form__owner=request.user).count()
    participants = live_responses.values("participant_id").distinct().count()
    return render(
        request,
        "polls/workspace.html",
        {
            "stats": {
                "presentations": presentations.count(),
                "forms": forms.count(),
                "responses": live_responses.count() + form_responses,
                "participants": participants,
            },
            "recent_presentations": presentations.prefetch_related("slides")[:4],
            "recent_forms": forms.annotate(response_total=Count("responses")).order_by("-updated_at")[:4],
        },
    )


@login_required
def presentations_list(request):
    """Presentations dashboard: search, templates, AI generator and all presentations."""
    q = request.GET.get("q", "").strip()
    presentations = request.user.presentations.all()
    if q:
        presentations = presentations.filter(title__icontains=q)
    all_mine = request.user.presentations.all()
    status_counts = {
        "total": all_mine.count(),
        "lobby": all_mine.filter(session_status="lobby").count(),
        "live": all_mine.filter(session_status="live").count(),
        "ended": all_mine.filter(session_status="ended").count(),
    }
    return render(
        request,
        "polls/presentations.html",
        {
            "presentations": presentations.annotate(
                response_total=Count("slides__responses", distinct=True)
            ).prefetch_related("slides"),
            "status_counts": status_counts,
            "search_query": q,
            "templates": services.get_templates(),
        },
    )


@login_required
@require_POST
def template_create(request, template_id):
    try:
        presentation = services.create_from_template(request.user, template_id)
        messages.success(request, f"Created presentation from template: {presentation.title}")
        return redirect("manage", pk=presentation.pk)
    except ValueError:
        messages.error(request, "Unknown template selected.")
        return redirect("dashboard")


@login_required
@require_POST
def presentation_duplicate(request, pk):
    presentation = get_object_or_404(Presentation, pk=pk, owner=request.user)
    clone = services.duplicate_presentation(presentation, request.user)
    messages.success(request, f"Duplicated presentation as '{clone.title}'.")
    return redirect("dashboard")


@login_required
def form_create(request):
    """Create or AI-generate a clean, interactive Google Forms-style survey."""
    if request.method == "POST":
        title = request.POST.get("title", "").strip() or "Untitled Form"
        description = request.POST.get("form_description", "").strip()
        ai_topic = request.POST.get("ai_topic", "").strip()
        questions_json = request.POST.get("questions_json", "").strip()

        if ai_topic:
            try:
                count = int(request.POST.get("count", 4))
            except (ValueError, TypeError):
                count = 4
            try:
                presentation = services.generate_full_presentation(
                    user=request.user,
                    topic=ai_topic,
                    count=count,
                    theme=DEFAULT_THEME,
                    audience_type="General",
                )
                if title and title != "Untitled Form":
                    presentation.title = title[:200]
                if description:
                    presentation.form_description = description
                presentation.save(update_fields=["title", "form_description"])
                messages.success(request, f"✨ Form '{presentation.title}' generated successfully with {presentation.slides.count()} questions!")
                return redirect("manage", pk=presentation.pk)
            except Exception as e:
                logger.warning("AI form generation failed, creating blank form: %s", e)

        # Custom questions built via the visual form builder
        if questions_json:
            try:
                q_list = json.loads(questions_json)
            except (ValueError, TypeError) as e:
                logger.warning("Invalid questions_json in form_create: %s", e)
                q_list = None
            if isinstance(q_list, list) and q_list:
                q_list = q_list[:50]
                allowed = {"poll", "scale", "text", "paragraph", "email", "phone", "date", "dropdown", "checkboxes"}
                option_types = {"poll", "dropdown", "checkboxes"}
                clean = []
                for idx, q_data in enumerate(q_list):
                    if not isinstance(q_data, dict):
                        continue
                    q_type = q_data.get("type") if q_data.get("type") in allowed else "text"
                    options = []
                    if q_type in option_types:
                        options = [str(o).strip()[:200] for o in (q_data.get("options") or []) if str(o).strip()][:20]
                        if len(options) < 2:
                            messages.error(
                                request,
                                f"Question {idx + 1} needs at least 2 options. Please add them and try again.",
                            )
                            return render(request, "polls/form_create.html", status=400)
                    clean.append((q_type, str(q_data.get("question", "")).strip()[:300] or f"Question {idx + 1}",
                                  options, bool(q_data.get("required")),
                                  str(q_data.get("min_label", "1 - Low"))[:60], str(q_data.get("max_label", "5 - High"))[:60]))
                with transaction.atomic():
                    presentation = Presentation.objects.create(
                        owner=request.user,
                        title=title[:200],
                        form_description=description,
                        theme=DEFAULT_THEME,
                        accepting_responses=True,
                    )
                    for idx, (q_type, q_text, options, required, min_label, max_label) in enumerate(clean):
                        slide = Slide.objects.create(
                            presentation=presentation, type=q_type, question=q_text, order=idx,
                            required=required, scale_min_label=min_label, scale_max_label=max_label,
                        )
                        Option.objects.bulk_create(
                            [Option(slide=slide, text=o, order=i) for i, o in enumerate(options)]
                        )
                messages.success(request, f"Form '{presentation.title}' created with {len(clean)} questions!")
                return redirect("manage", pk=presentation.pk)

        presentation = Presentation.objects.create(
            owner=request.user,
            title=title[:200],
            form_description=description,
            theme=DEFAULT_THEME,
            accepting_responses=True,
        )
        # Create 1 starter multiple-choice question
        default_slide = Slide.objects.create(
            presentation=presentation,
            type="poll",
            question="What is your overall feedback?",
            order=0,
        )
        Option.objects.create(slide=default_slide, text="Exceeded expectations", order=0)
        Option.objects.create(slide=default_slide, text="Met expectations", order=1)
        Option.objects.create(slide=default_slide, text="Needs improvement", order=2)

        messages.success(request, f"Form '{presentation.title}' created! Customize your questions or share your public form.")
        return redirect("manage", pk=presentation.pk)

    return render(request, "polls/form_create.html")


@login_required
def presentation_create(request):
    if request.GET.get("direct") == "1" or request.GET.get("skip") == "1":
        title = (request.GET.get("title") or "").strip() or "Untitled Presentation"
        theme = request.GET.get("theme", "modern_minimal")
        presentation = Presentation.objects.create(
            owner=request.user,
            title=title,
            theme=theme,
        )
        return redirect("manage", pk=presentation.pk)

    form = PresentationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        presentation = form.save(commit=False)
        presentation.owner = request.user
        presentation.save()
        return redirect("manage", pk=presentation.pk)
    return render(request, "polls/presentation_form.html", {"form": form})


@login_required
@require_POST
def presentation_import(request):
    """Create a presentation from an uploaded PowerPoint file."""
    upload = request.FILES.get("file")
    if upload is None:
        messages.error(request, "Choose a .pptx file to import.")
        return redirect("presentations_list")
    try:
        presentation = services.import_pptx(request.user, upload)
    except services.ImportError_ as exc:
        messages.error(request, str(exc))
        return redirect("presentations_list")
    messages.success(
        request,
        f"Imported {presentation.slides.count()} slides. Add interactive questions between them in the editor.",
    )
    return redirect("manage", pk=presentation.pk)


@login_required
@require_POST
def presentation_ai_create(request):
    """Generate a full interactive presentation in seconds using AI or smart fallback."""
    topic = request.POST.get("topic", "").strip()
    if not topic:
        messages.error(request, "Please enter a topic or description for your presentation.")
        return redirect("dashboard")
    try:
        count = int(request.POST.get("count", 5))
    except (ValueError, TypeError):
        count = 5
    theme = normalize_theme(request.POST.get("theme", DEFAULT_THEME))
    audience = request.POST.get("audience_type", "General")

    try:
        presentation = services.generate_full_presentation(
            user=request.user,
            topic=topic,
            count=count,
            theme=theme,
            audience_type=audience,
        )
        messages.success(
            request,
            f"✨ Generated presentation '{presentation.title}' with {presentation.slides.count()} interactive slides!",
        )
        return redirect("manage", pk=presentation.pk)
    except Exception:
        logger.exception("Failed to generate presentation with AI")
        messages.error(request, "Could not generate presentation. Please try again.")
        return redirect("dashboard")


@login_required
def manage(request, pk):
    presentation = get_object_or_404(Presentation, pk=pk, owner=request.user)
    form = SlideForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        services.create_slide(
            presentation,
            slide_type=d["type"],
            question=d["question"],
            options=d["parsed_options"],
            scale_min=1 if d.get("scale_min") is None else d["scale_min"],
            scale_max=5 if d.get("scale_max") is None else d["scale_max"],
            min_label=d.get("scale_min_label", ""),
            max_label=d.get("scale_max_label", ""),
            image=d.get("image"),
            image_url=d.get("image_url", ""),
            required=d.get("required", False),
            notes=d.get("notes", ""),
            explanation=d.get("explanation", ""),
        )
        return redirect("manage", pk=presentation.pk)
    return render(
        request,
        "polls/manage.html",
        {
            "presentation": presentation,
            "slides": presentation.slides.prefetch_related("options"),
            "form": form,
            "settings_form": PresentationSettingsForm(instance=presentation),
            "ai_enabled": ai.ai_enabled(),
        },
    )


@login_required
@require_POST
def presentation_settings(request, pk):
    presentation = get_object_or_404(Presentation, pk=pk, owner=request.user)
    form = PresentationSettingsForm(request.POST, request.FILES, instance=presentation)
    if form.is_valid():
        form.save()
        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse({"success": True})
        messages.success(request, "Settings saved.")
    else:
        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse({"success": False, "errors": form.errors}, status=400)
        messages.error(request, "Please check the settings and try again.")
    return redirect("manage", pk=pk)


@login_required
@require_POST
def slide_create(request, pk):
    presentation = get_object_or_404(Presentation, pk=pk, owner=request.user)
    slide_type = request.POST.get("type", "poll")

    defaults = {
        "poll": ("Which option do you prefer?", [("Option 1", False), ("Option 2", False), ("Option 3", False)]),
        "wordcloud": ("Describe this in one word", []),
        "scale": ("How would you rate this?", []),
        "quiz": ("Which of these is the correct answer?", [("Option A", True), ("Option B", False), ("Option C", False)]),
        "text": ("Share your thoughts or ideas", []),
        "qa": ("Audience Q&A - Ask questions & upvote", []),
        "ranking": ("Rank these items in priority order", [("Priority 1", False), ("Priority 2", False), ("Priority 3", False)]),
        "content": ("Key Takeaways", [("Point 1", False), ("Point 2", False)]),
        "truefalse": ("Is this statement true or false?", [("True", True), ("False", False)]),
        "pin": ("Click on the image to place your pin", []),
        "points100": ("Distribute 100 points across these options", [("Item 1", False), ("Item 2", False), ("Item 3", False)]),
    }

    def_q, def_opts = defaults.get(slide_type, ("What is your question?", [("Option 1", False), ("Option 2", False)]))
    variant = request.POST.get("variant", "")
    if slide_type == "content" and variant == "heading":
        def_q, def_opts = "Your heading", []
    elif slide_type == "content" and variant == "text":
        def_q, def_opts = "Section title", [("Write your text here.", False)]
    elif slide_type == "content" and variant == "image":
        def_q, def_opts = "Image slide", []
    else:
        variant = ""
    question = request.POST.get("question") or def_q
    upload = request.FILES.get("image") if variant == "image" else None
    if upload is not None:
        from django.conf import settings as dj_settings
        if upload.size > dj_settings.MAX_IMAGE_MB * 1024 * 1024 or not (upload.content_type or "").startswith("image/"):
            messages.error(request, "Please choose an image file under %s MB." % dj_settings.MAX_IMAGE_MB)
            return redirect("manage", pk=presentation.pk)
    if variant == "image" and upload is None:
        messages.error(request, "Choose an image for the image slide.")
        return redirect("manage", pk=presentation.pk)

    opts_raw = request.POST.get("options")
    if opts_raw:
        opts = []
        for line in opts_raw.strip().splitlines():
            line = line.strip()
            if not line:
                continue
            is_c = line.startswith("*")
            t = line[1:].strip() if is_c else line
            if t:
                opts.append((t, is_c))
    else:
        opts = def_opts

    slide = services.create_slide(
        presentation,
        slide_type=slide_type,
        question=question,
        options=opts,
        scale_min=int(request.POST.get("scale_min", 1)),
        scale_max=int(request.POST.get("scale_max", 5)),
        min_label=request.POST.get("scale_min_label", "1 - Low" if slide_type == "scale" else ""),
        max_label=request.POST.get("scale_max_label", "5 - High" if slide_type == "scale" else ""),
        image=upload,
        style={"variant": variant} if variant else None,
    )

    is_ajax = request.headers.get("x-requested-with") == "XMLHttpRequest" or request.POST.get("ajax") == "1"
    if is_ajax:
        return JsonResponse({
            "success": True,
            "id": slide.id,
            "type": slide.type,
            "type_display": slide.get_type_display(),
            "question": slide.question,
            "scale_min": slide.scale_min,
            "scale_max": slide.scale_max,
            "scale_min_label": slide.scale_min_label,
            "scale_max_label": slide.scale_max_label,
            "options": [{"id": o.id, "text": o.text, "is_correct": o.is_correct} for o in slide.options.all()],
            "style": slide.style,
            "manage_url": reverse("manage", args=[presentation.pk]),
        })

    return redirect("manage", pk=presentation.pk)


@login_required
@require_POST
def presentation_update_title(request, pk):
    presentation = get_object_or_404(Presentation, pk=pk, owner=request.user)
    title = request.POST.get("title", "").strip()
    if title:
        presentation.title = title[:200]
        presentation.save(update_fields=["title"])
        return JsonResponse({"success": True, "title": presentation.title})
    return JsonResponse({"error": "Title cannot be empty"}, status=400)


@login_required
@require_POST
def presentation_update_theme(request, pk):
    presentation = get_object_or_404(Presentation, pk=pk, owner=request.user)
    theme = request.POST.get("theme", "").strip()
    if theme in dict(models.THEME_CHOICES):
        presentation.theme = theme
        presentation.save(update_fields=["theme"])
        services.broadcast(presentation.pk, services.build_state(presentation, is_presenter=True))
        return JsonResponse({
            "success": True,
            "theme": presentation.theme,
            "slide_theme": presentation.slide_theme,
        })
    return JsonResponse({"error": "Invalid theme"}, status=400)


@login_required
@require_POST
def slide_duplicate(request, pk):
    slide = get_object_or_404(Slide, pk=pk, presentation__owner=request.user)
    services.duplicate_slide(slide)
    messages.success(request, "Question duplicated.")
    return redirect("manage", pk=slide.presentation_id)


@login_required
@require_POST
def slide_reset(request, pk):
    """Clear all answers of one question, e.g. after a test run."""
    slide = get_object_or_404(Slide, pk=pk, presentation__owner=request.user)
    services.reset_slide(slide)
    services.broadcast(slide.presentation_id, services.build_state(slide.presentation))
    messages.success(request, "Answers for that question were cleared.")
    return redirect("manage", pk=slide.presentation_id)


def healthz(request):
    """Used by the hosting platform to check the app is alive."""
    try:
        Presentation.objects.exists()
    except Exception:
        return HttpResponse("database unavailable", status=503, content_type="text/plain")
    return HttpResponse("ok", content_type="text/plain")


@login_required
def present(request, pk):
    presentation = get_object_or_404(Presentation, pk=pk, owner=request.user)
    slide, _, _ = services.current_slide(presentation)
    if slide is None:
        messages.error(request, "Add at least one question before presenting.")
        return redirect("manage", pk=presentation.pk)
    if slide.opened_at is None:
        slide.opened_at = timezone.now()
        slide.save(update_fields=["opened_at"])
    if presentation.session_status == Presentation.ENDED:  # opening an ended session again = a new run
        presentation.session_status = Presentation.LOBBY
        presentation.save(update_fields=["session_status"])
    remote_token = services.get_remote_token(presentation)
    return render(
        request,
        "polls/present.html",
        {
            "presentation": presentation,
            "ai_enabled": ai.ai_enabled(),
            "remote_token": remote_token,
        },
    )


def presenter_remote(request, pk):
    """Mobile-first smartphone remote controller for walking around the stage."""
    presentation = get_object_or_404(Presentation, pk=pk)
    token = request.GET.get("token") or request.session.get(f"remote_token_{pk}")

    is_owner = request.user.is_authenticated and request.user.id == presentation.owner_id
    is_valid_token = bool(token and services.verify_remote_token(token, presentation.id))

    if not (is_owner or is_valid_token):
        messages.error(request, "Invalid or expired remote controller token.")
        return redirect("home")

    if is_valid_token:
        request.session[f"remote_token_{pk}"] = token

    remote_token = token or services.get_remote_token(presentation)
    return render(
        request,
        "polls/presenter_remote.html",
        {
            "presentation": presentation,
            "remote_token": remote_token,
        },
    )


@login_required
def presenter_remote_qr(request, pk):
    """SVG QR code of the phone-remote link. Only the owner may ask for it: the link carries the control token."""
    presentation = get_object_or_404(Presentation, pk=pk, owner=request.user)
    token = request.GET.get("token") or services.get_remote_token(presentation)
    url = request.build_absolute_uri(f"/presentations/{pk}/remote/?token={token}")

    import io
    import qrcode
    from qrcode.image.svg import SvgPathImage

    img = qrcode.make(url, image_factory=SvgPathImage, box_size=10, border=1)
    buf = io.BytesIO()
    img.save(buf)
    return HttpResponse(buf.getvalue(), content_type="image/svg+xml")


@login_required
def slide_edit(request, pk):
    slide = get_object_or_404(
        Slide.objects.prefetch_related("options"),
        pk=pk,
        presentation__owner=request.user,
    )
    if request.method == "POST":
        form = SlideForm(request.POST, request.FILES)
        if form.is_valid():
            d = form.cleaned_data
            services.update_slide(
                slide,
                question=d["question"],
                options=d["parsed_options"],
                scale_min=1 if d.get("scale_min") is None else d["scale_min"],
                scale_max=5 if d.get("scale_max") is None else d["scale_max"],
                min_label=d.get("scale_min_label", ""),
                max_label=d.get("scale_max_label", ""),
                image=d.get("image"),
                image_url=d.get("image_url", ""),
                required=d.get("required", False),
                notes=d.get("notes", ""),
                explanation=d.get("explanation", ""),
            )
            if "style" in request.POST:
                slide.style = services.clean_style(request.POST.get("style"), keep_variant=(slide.style or {}).get("variant", ""))
                slide.save(update_fields=["style"])
            services.broadcast(
                slide.presentation_id,
                services.build_state(slide.presentation, is_presenter=True),
            )
            is_ajax = request.headers.get("x-requested-with") == "XMLHttpRequest" or request.POST.get("ajax") == "1"
            if is_ajax:
                return JsonResponse({
                    "success": True,
                    "id": slide.id,
                    "question": slide.question,
                    "type": slide.type,
                    "style": slide.style,
                    "options": [{"id": o.id, "text": o.text, "is_correct": o.is_correct} for o in slide.options.all()],
                })
            messages.success(request, "Question updated successfully.")
            return redirect("manage", pk=slide.presentation_id)
        else:
            is_ajax = request.headers.get("x-requested-with") == "XMLHttpRequest" or request.POST.get("ajax") == "1"
            if is_ajax:
                return JsonResponse({"success": False, "errors": form.errors}, status=400)
            messages.error(request, "Please check the question errors and try again.")
            return redirect("manage", pk=slide.presentation_id)

    # For GET / AJAX: return current slide data
    return JsonResponse({
        "id": slide.id,
        "type": slide.type,
        "question": slide.question,
        "scale_min": slide.scale_min,
        "scale_max": slide.scale_max,
        "scale_min_label": slide.scale_min_label,
        "scale_max_label": slide.scale_max_label,
        "required": slide.required,
        "notes": slide.notes,
        "explanation": slide.explanation,
        "style": slide.style or {},
        "image_url": slide.effective_image_url,
        "options": [{"id": o.id, "text": o.text, "is_correct": o.is_correct} for o in slide.options.all()],
    })


@login_required
@require_POST
def slides_reorder(request, pk):
    presentation = get_object_or_404(Presentation, pk=pk, owner=request.user)
    try:
        import json
        data = json.loads(request.body.decode("utf-8")) if request.content_type == "application/json" else request.POST
        order_raw = data.get("order", [])
        if isinstance(order_raw, str):
            order_raw = order_raw.split(",")
        order_ids = [int(i) for i in order_raw if str(i).isdigit()]
        if order_ids:
            services.reorder_slides(presentation, order_ids)
            services.broadcast(
                presentation.id,
                services.build_state(presentation, is_presenter=True),
            )
        return JsonResponse({"ok": True})
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=400)


@login_required
@require_POST
def slide_delete(request, pk):
    slide = get_object_or_404(Slide, pk=pk, presentation__owner=request.user)
    presentation = slide.presentation
    slide.delete()
    count = presentation.slides.count()
    if presentation.current_index >= count:
        presentation.current_index = max(count - 1, 0)
        presentation.save(update_fields=["current_index"])
    return redirect("manage", pk=presentation.pk)


@login_required
@require_POST
def presentation_delete(request, pk):
    get_object_or_404(Presentation, pk=pk, owner=request.user).delete()
    return redirect("dashboard")


# ------------------------------------------------------ Phase 2: QR + export
@login_required
def qr_code(request, pk):
    presentation = get_object_or_404(Presentation, pk=pk, owner=request.user)
    url = request.build_absolute_uri(reverse("audience", args=[presentation.join_code]))
    image = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, border=1)
    buffer = BytesIO()
    image.save(buffer)
    response = HttpResponse(buffer.getvalue(), content_type="image/svg+xml")
    if request.GET.get("download") == "1":
        slug = slugify(presentation.title) or "presentation"
        response["Content-Disposition"] = f'attachment; filename="{slug}-qr.svg"'
    return response


def _csv_safe(value):
    """Stop spreadsheet programs from running answers that start like formulas."""
    text = str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


@login_required
def export_csv(request, pk):
    presentation = get_object_or_404(Presentation, pk=pk, owner=request.user)
    names = dict(
        Participant.objects.filter(presentation=presentation).values_list("pid", "nickname")
    )
    filename = slugify(presentation.title) or "presentation"
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = f'attachment; filename="{filename}-results.csv"'
    writer = csv.writer(response)
    writer.writerow(
        ["question_no", "type", "question", "answer", "correct", "participant", "points",
         "theme", "hidden", "submitted_at_utc"]
    )
    for number, slide in enumerate(presentation.slides.all(), start=1):
        rows = Response.objects.filter(slide=slide).select_related("option").order_by("id")
        for r in rows:
            if r.option_id:
                answer = r.option.text
            elif r.value is not None:
                answer = r.value
            else:
                answer = r.text
            correct = r.option.is_correct if (r.option_id and slide.type == Slide.QUIZ) else ""
            writer.writerow(
                [number, slide.type, _csv_safe(slide.question), _csv_safe(answer), correct,
                 _csv_safe(names.get(r.participant_id, r.participant_id[:8])), r.points,
                 _csv_safe(r.group), "yes" if r.is_hidden else "", r.created_at.strftime("%Y-%m-%d %H:%M:%S")]
            )
    return response


SLIDE_KINDS = [
    ("title", "Title slide"), ("content", "Content slide"), ("mc", "Multiple choice"), ("scale", "Rating scale"),
    ("quiz", "Quiz"), ("cloud", "Word cloud"), ("results", "Results chart"), ("thanks", "Thank-you slide"),
]


@login_required
def theme_gallery(request):
    """Preview of every slide theme with all eight slide designs."""
    return render(request, "polls/theme_gallery.html", {"slide_kinds": SLIDE_KINDS})


@login_required
def theme_sample_pptx(request, key):
    """Download a sample .pptx that shows the eight slide designs of one theme."""
    from .models import PRESENTATION_THEMES

    if key not in dict(PRESENTATION_THEMES):
        raise Http404("Unknown theme")
    try:
        from .pptx_export import build_sample_pptx

        data = build_sample_pptx(key)
    except ImportError:
        return HttpResponse("PowerPoint export needs python-pptx (pip install python-pptx).", status=503)
    response = HttpResponse(
        data, content_type="application/vnd.openxmlformats-officedocument.presentationml.presentation"
    )
    response["Content-Disposition"] = f'attachment; filename="agenticx-theme-{key}.pptx"'
    return response


@login_required
def export_pptx(request, pk):
    presentation = get_object_or_404(Presentation, pk=pk, owner=request.user)
    try:
        from .pptx_export import build_pptx
        data = build_pptx(presentation, theme=request.GET.get("theme"))
    except ImportError:
        return HttpResponse("PowerPoint export needs python-pptx (pip install python-pptx).", status=503)
    filename = slugify(presentation.title) or "presentation"
    response = HttpResponse(
        data,
        content_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}.pptx"'
    return response


# ------------------------------------------------- Phase 3: AI + moderation
def _ai_unavailable():
    return JsonResponse({"error": "AI is not configured (set ANTHROPIC_API_KEY)."}, status=400)


@login_required
@require_POST
def ai_generate(request, pk):
    presentation = get_object_or_404(Presentation, pk=pk, owner=request.user)
    if not ai.ai_enabled():
        messages.error(request, "AI is not configured. Set ANTHROPIC_API_KEY in your .env file.")
        return redirect("manage", pk=pk)
    topic = request.POST.get("topic", "").strip()
    try:
        count = min(max(int(request.POST.get("count", 5)), 1), 8)
    except ValueError:
        count = 5
    if not topic:
        messages.error(request, "Please describe your topic.")
        return redirect("manage", pk=pk)
    try:
        questions = ai.generate_questions(topic, count)
    except Exception:
        logger.exception("AI question generation failed")
        messages.error(request, "The AI request failed. Please try again.")
        return redirect("manage", pk=pk)
    for q in questions:
        services.create_slide(presentation, **q)
    if questions:
        messages.success(request, f"Added {len(questions)} AI-generated question(s). Review them below.")
    else:
        messages.error(request, "The AI did not return usable questions. Try rephrasing the topic.")
    return redirect("manage", pk=pk)


@login_required
@require_POST
def ai_group(request, pk):
    """Cluster open answers into themes / merge near-duplicate words, then update everyone."""
    if not ai.ai_enabled():
        return _ai_unavailable()
    slide = get_object_or_404(Slide, pk=pk, presentation__owner=request.user)
    if slide.type not in (Slide.WORDCLOUD, Slide.TEXT):
        return JsonResponse({"error": "Grouping only works on word cloud and open text questions."}, status=400)
    entries = list(
        Response.objects.filter(slide=slide, is_hidden=False).order_by("-id").values_list("id", "text")[:200]
    )
    if len(entries) < 2:
        return JsonResponse({"error": "Not enough answers yet."}, status=400)
    try:
        mapping = ai.group_answers(slide.type, slide.question, entries)
    except Exception:
        logger.exception("AI grouping failed")
        return JsonResponse({"error": "The AI request failed. Please try again."}, status=502)
    by_group = {}
    for response_id, name in mapping.items():
        by_group.setdefault(name, []).append(response_id)
    for name, ids in by_group.items():
        Response.objects.filter(slide=slide, id__in=ids).update(group=name)
    services.broadcast(
        slide.presentation_id,
        {"type": "results", "slide_id": slide.id, "results": services.results_data(slide)},
    )
    return JsonResponse({"ok": True, "groups": len(by_group)})


@login_required
@require_POST
def ai_summary(request, pk):
    """Summarise one slide (slide_id given) or the whole presentation."""
    if not ai.ai_enabled():
        return _ai_unavailable()
    presentation = get_object_or_404(Presentation, pk=pk, owner=request.user)
    slide_id = request.POST.get("slide_id")
    try:
        if slide_id:
            slide = get_object_or_404(Slide, pk=slide_id, presentation=presentation)
            total = services.results_data(slide)["total"]
            if total == 0:
                return JsonResponse({"error": "No answers yet."}, status=400)
            if slide.ai_summary and slide.ai_summary_count == total:  # reuse, no new API cost
                return JsonResponse({"summary": slide.ai_summary, "cached": True})
            summary = ai.summarize(services.describe_slide(slide))
            slide.ai_summary, slide.ai_summary_count = summary, total
            slide.save(update_fields=["ai_summary", "ai_summary_count"])
            return JsonResponse({"summary": summary})
        description = "\n\n".join(
            services.describe_slide(s) for s in presentation.slides.prefetch_related("options")
        )
        return JsonResponse({"summary": ai.summarize(description, whole_presentation=True)})
    except Exception:
        logger.exception("AI summary failed")
        return JsonResponse({"error": "The AI request failed. Please try again."}, status=502)


@login_required
@require_POST
def response_hide(request, pk):
    """Presenter hides one open-text / word-cloud answer from the screen."""
    response = get_object_or_404(
        Response.objects.select_related("slide"), pk=pk, slide__presentation__owner=request.user
    )
    response.is_hidden = True
    response.save(update_fields=["is_hidden"])
    slide = response.slide
    services.broadcast(
        slide.presentation_id,
        {"type": "results", "slide_id": slide.id, "results": services.results_data(slide)},
    )
    return JsonResponse({"ok": True})


@login_required
def presentation_report(request, pk):
    """Executive summary report formatted for screen and high-resolution PDF printing."""
    presentation = get_object_or_404(Presentation, pk=pk, owner=request.user)
    slides = presentation.slides.prefetch_related("options", "responses").all()

    total_responses = Response.objects.filter(slide__presentation=presentation).count()
    total_participants = Participant.objects.filter(presentation=presentation).count()

    slides_data = []
    for s in slides:
        res = services.results_data(s)
        opts = list(s.options.all())
        opt_stats = []
        if res.get("kind") == "options":
            counts = res.get("counts", {})
            total_v = res.get("total", 0)
            for o in opts:
                c = counts.get(str(o.id), 0)
                pct = round((c / total_v * 100), 1) if total_v else 0
                opt_stats.append({"option": o, "count": c, "pct": pct})
        elif res.get("kind") in ("ranking", "allocation"):
            scores = res.get("scores") or res.get("averages", {})
            sorted_opts = sorted(opts, key=lambda o: scores.get(str(o.id), 0), reverse=True)
            for o in sorted_opts:
                opt_stats.append({"option": o, "score": scores.get(str(o.id), 0)})

        slides_data.append({
            "slide": s,
            "results": res,
            "options": opts,
            "opt_stats": opt_stats,
            "total_answers": res.get("total", 0),
        })

    return render(
        request,
        "polls/report.html",
        {
            "presentation": presentation,
            "slides_data": slides_data,
            "total_responses": total_responses,
            "total_participants": total_participants,
            "now": timezone.now(),
        },
    )


@login_required
def profile(request):
    """Presenter profile showing lifetime stats and account settings."""
    presentations = request.user.presentations.all()
    total_presentations = presentations.count()
    total_slides = Slide.objects.filter(presentation__owner=request.user).count()
    total_responses = Response.objects.filter(slide__presentation__owner=request.user).count()
    return render(
        request,
        "polls/profile.html",
        {
            "total_presentations": total_presentations,
            "total_slides": total_slides,
            "total_responses": total_responses,
        },
    )


@login_required
def password_change(request):
    """In-app presenter password update with standard Django PasswordChangeForm."""
    from django.contrib.auth import update_session_auth_hash
    from django.contrib.auth.forms import PasswordChangeForm

    if request.method == "POST":
        form = PasswordChangeForm(request.user, request.POST)
        if form.is_valid():
            user = form.save()
            update_session_auth_hash(request, user)
            messages.success(request, "Your password was successfully updated!")
            return redirect("profile")
    else:
        form = PasswordChangeForm(request.user)

    return render(request, "polls/password_change.html", {"form": form})


# ------------------------------------------------ Session Runs & Platform Admin
@login_required
@require_POST
def presentation_archive_session(request, pk):
    """Archive current responses into a named session run and reset for a fresh batch."""
    presentation = get_object_or_404(Presentation, pk=pk, owner=request.user)
    session_name = request.POST.get("session_name", "").strip() or None
    instance = services.archive_session(presentation, session_name)
    messages.success(
        request,
        f"Archived '{instance.name}' with {instance.total_responses} responses. Live stage has been reset for a fresh session!",
    )
    return redirect("manage", pk=pk)


@login_required
def presentation_sessions(request, pk):
    """View historical archived session runs for this presentation."""
    presentation = get_object_or_404(Presentation, pk=pk, owner=request.user)
    sessions = presentation.session_runs.all()
    return render(
        request,
        "polls/presentation_sessions.html",
        {"presentation": presentation, "sessions": sessions},
    )


@login_required
def session_detail(request, pk, sid):
    from .models import SessionInstance

    presentation = get_object_or_404(Presentation, pk=pk, owner=request.user)
    run = get_object_or_404(SessionInstance, pk=sid, presentation=presentation)
    return render(request, "polls/session_detail.html", {
        "presentation": presentation, "run": run,
        "items": services.snapshot_rows(run),
        "leaderboard": (run.data_snapshot or {}).get("leaderboard") or [],
    })


@login_required
def session_export(request, pk, sid):
    from .models import SessionInstance

    presentation = get_object_or_404(Presentation, pk=pk, owner=request.user)
    run = get_object_or_404(SessionInstance, pk=sid, presentation=presentation)
    response = HttpResponse(content_type="text/csv")
    name = slugify(f"{presentation.title}-{run.name}") or "session"
    response["Content-Disposition"] = f'attachment; filename="{name}.csv"'
    writer = csv.writer(response)
    writer.writerow(["question_no", "type", "question", "answer", "value", "percent", "total_answers"])
    for number, item in enumerate(services.snapshot_rows(run), start=1):
        if not item["rows"]:
            writer.writerow([number, item["type"], _csv_safe(item["question"]), "", "", "", item["total"]])
        for row in item["rows"]:
            writer.writerow([number, item["type"], _csv_safe(item["question"]), _csv_safe(row["label"]),
                             row["value"], row["pct"], item["total"]])
    board = (run.data_snapshot or {}).get("leaderboard") or []
    if board:
        writer.writerow([])
        writer.writerow(["leaderboard_rank", "name", "points"])
        for rank, entry in enumerate(board, start=1):
            writer.writerow([rank, _csv_safe(entry["name"]), entry["points"]])
    return response


@login_required
def presentation_leaderboard_json(request, pk):
    """Returns the live leaderboard standings for the active presentation run."""
    presentation = get_object_or_404(Presentation, pk=pk, owner=request.user)
    # Only the owner can inspect the leaderboard
    board = services.leaderboard(presentation, limit=10)
    for i, row in enumerate(board, start=1):
        row["rank"] = i
    return JsonResponse({"leaderboard": board})


@login_required
def platform_admin(request):
    """Superadmin & staff analytics portal."""
    if not (request.user.is_staff or request.user.is_superuser):
        messages.error(request, "Staff / Administrator access required.")
        return redirect("dashboard")

    from django.contrib.auth.models import User

    total_users = User.objects.count()
    total_presentations = Presentation.objects.count()
    total_slides = Slide.objects.count()
    total_responses = Response.objects.count()
    active_recent = Presentation.objects.filter(
        slides__opened_at__gte=timezone.now() - timezone.timedelta(days=1)
    ).distinct().count()

    users = list(User.objects.annotate(p_count=Count("presentations")).order_by("-date_joined")[:50])

    return render(
        request,
        "polls/platform_admin.html",
        {
            "total_users": total_users,
            "total_presentations": total_presentations,
            "total_slides": total_slides,
            "total_responses": total_responses,
            "active_recent": active_recent,
            "users_list": users,
        },
    )


@login_required
@require_POST
def platform_admin_toggle_user(request, user_id):
    """Superadmin action to block or unblock user accounts."""
    if not (request.user.is_staff or request.user.is_superuser):
        messages.error(request, "Staff / Administrator access required.")
        return redirect("dashboard")

    from django.contrib.auth.models import User

    target_user = get_object_or_404(User, pk=user_id)
    if target_user == request.user:
        messages.error(request, "You cannot block yourself.")
        return redirect("platform_admin")
    if target_user.is_superuser and not request.user.is_superuser:
        messages.error(request, "Only a superuser can block or unblock another superuser.")
        return redirect("platform_admin")

    target_user.is_active = not target_user.is_active
    target_user.save(update_fields=["is_active"])
    status_str = "unblocked" if target_user.is_active else "blocked"
    messages.success(request, f"User '{target_user.username}' was {status_str}.")
    return redirect("platform_admin")


# ==============================================================================
# Google Forms Style Form Viewer & Response Dashboard
# ==============================================================================

def _render_form(request, presentation, *, errors=None, posted=None, status=200):
    """Render the public form. `errors` maps slide id -> message ("__all__" for the whole form)."""
    ensure_participant(request)
    pid = request.session.get("pid", "")
    errors = errors or {}
    posted = posted if posted is not None else {}
    slides = list(presentation.slides.prefetch_related("options").all())
    for s in slides:
        s.form_error = errors.get(s.id, "")
        name = f"question_{s.id}"
        s.posted_value = posted.get(name, "")
        s.posted_list = posted.getlist(name) if hasattr(posted, "getlist") else []
        s.scale_range = list(range(s.scale_min, s.scale_max + 1)) if s.type == Slide.SCALE else []
    participant = Participant.objects.filter(presentation=presentation, pid=pid).first()
    return render(
        request,
        "polls/form.html",
        {
            "presentation": presentation,
            "slides": slides,
            "submitted_flag": request.GET.get("submitted") == "1",
            "participant": participant,
            "is_closed": not presentation.accepting_responses,
            "form_error": errors.get("__all__", ""),
            "posted_nickname": posted.get("nickname", ""),
        },
        status=status,
    )


def form_view(request, code):
    """Self-paced, Google-Forms-style page where each respondent answers every question at once."""
    presentation = get_object_or_404(Presentation, join_code=code)
    return _render_form(request, presentation)


_PHONE_RE = re.compile(r"^\+?[0-9 ()\-.]{7,20}$")
TEXT_ANSWER_TYPES = (
    Slide.TEXT, Slide.WORDCLOUD, Slide.QA, Slide.RANKING,
    Slide.EMAIL, Slide.PHONE, Slide.DATE, Slide.PARAGRAPH, Slide.CHECKBOXES,
)


def _clean_form_answer(slide, post):
    """Validate one question.

    Returns None if left blank, else ("option", Option) / ("value", int) / ("text", str).
    Raises ValueError with a message that is shown under the question.
    """
    from django.core.exceptions import ValidationError
    from django.core.validators import validate_email

    name = f"question_{slide.id}"
    kind = slide.type

    if kind in (Slide.POLL, Slide.QUIZ, Slide.TRUEFALSE, Slide.DROPDOWN):
        raw = (post.get(name) or "").strip()
        if not raw:
            return None
        option = next((o for o in slide.options.all() if str(o.id) == raw), None)
        if option is None:
            raise ValueError("Please choose one of the options.")
        return ("option", option)

    if kind == Slide.CHECKBOXES:
        picked = {v.strip() for v in post.getlist(name) if v.strip()}
        if not picked:
            return None
        chosen = [o for o in slide.options.all() if str(o.id) in picked]
        if len(chosen) != len(picked):
            raise ValueError("Please choose from the listed options.")
        return ("text", "; ".join(o.text for o in chosen)[:1000])

    raw = (post.get(name) or "").strip()
    if not raw:
        return None

    if kind == Slide.SCALE:
        if not raw.isdigit() or not slide.scale_min <= int(raw) <= slide.scale_max:
            raise ValueError(f"Please pick a number from {slide.scale_min} to {slide.scale_max}.")
        return ("value", int(raw))
    if kind == Slide.EMAIL:
        try:
            if len(raw) > 254:
                raise ValidationError("too long")
            validate_email(raw)
        except ValidationError:
            raise ValueError("Enter a valid email address, like name@example.com.")
        return ("text", raw)
    if kind == Slide.PHONE:
        if not _PHONE_RE.match(raw) or not 7 <= sum(c.isdigit() for c in raw) <= 15:
            raise ValueError("Enter a valid phone number (7 to 15 digits, + and - allowed).")
        return ("text", raw)
    if kind == Slide.DATE:
        try:
            parsed = datetime.date.fromisoformat(raw)
        except ValueError:
            raise ValueError("Enter a valid date.")
        if not 1900 <= parsed.year <= 2100:
            raise ValueError("Enter a date between the years 1900 and 2100.")
        return ("text", parsed.isoformat())
    if kind == Slide.PARAGRAPH:
        if len(raw) > 1000:
            raise ValueError("Please keep your answer under 1000 characters.")
        return ("text", raw)
    if kind in (Slide.TEXT, Slide.WORDCLOUD, Slide.QA, Slide.RANKING):
        if len(raw) > 300:
            raise ValueError("Please keep your answer under 300 characters.")
        return ("text", raw)
    return None  # types that cannot be answered on a form (e.g. pin) are skipped


@require_POST
def form_submit(request, code):
    """Validate and save every answer of a self-paced form in one go (all or nothing)."""
    from django.core.cache import cache
    from django.db import transaction

    presentation = get_object_or_404(Presentation, join_code=code)
    if not presentation.accepting_responses:
        messages.error(request, "This form is currently closed and no longer accepting responses.")
        return redirect("form_view", code=code)

    ensure_participant(request)

    # Bots fill hidden fields: pretend it worked, store nothing.
    if request.POST.get("website"):
        return redirect(f"/forms/{code}/?submitted=1")

    key = "form-submit:" + services.hash_ip(_request_ip(request))
    if cache.get(key, 0) >= settings.FORM_SUBMIT_MAX_PER_10MIN:
        return _render_form(
            request, presentation, posted=request.POST, status=429,
            errors={"__all__": "Too many submissions from your network. Please wait a few minutes."},
        )

    errors, cleaned = {}, []
    for s in presentation.slides.prefetch_related("options").all():
        if s.type == Slide.CONTENT:
            continue
        try:
            answer = _clean_form_answer(s, request.POST)
        except ValueError as exc:
            errors[s.id] = str(exc)
            continue
        if answer is None:
            if s.required and s.type != Slide.PIN:
                errors[s.id] = "This is a required question."
        else:
            cleaned.append((s, answer))

    if not errors and not cleaned:
        errors["__all__"] = "Please answer at least one question before submitting."
    if errors:
        errors.setdefault("__all__", "Please fix the highlighted questions and submit again.")
        return _render_form(request, presentation, posted=request.POST, errors=errors)

    # Allow submitting another fresh response from the same browser
    if request.POST.get("submit_another") == "1":
        request.session["pid"] = uuid.uuid4().hex
    pid = request.session["pid"]

    nickname = request.POST.get("nickname", "").strip()[:24]
    with transaction.atomic():
        if nickname:
            Participant.objects.update_or_create(
                presentation=presentation, pid=pid, defaults={"nickname": nickname}
            )
        for s, (kind, payload) in cleaned:
            defaults = {"option": None, "value": None, "text": "", "points": 0}
            if kind == "option":
                defaults["option"] = payload
                if s.type == Slide.QUIZ and payload.is_correct:
                    defaults["points"] = 100
            elif kind == "value":
                defaults["value"] = payload
            else:
                defaults["text"] = payload
            Response.objects.update_or_create(slide=s, participant_id=pid, defaults=defaults)
    cache.set(key, cache.get(key, 0) + 1, 600)

    total_distinct = (
        Response.objects.filter(slide__presentation=presentation)
        .values("participant_id").distinct().count()
    )
    services.broadcast(
        presentation.id,
        {"type": "form_response_submitted", "total_respondents": total_distinct, "answered_count": len(cleaned)},
    )
    return redirect(f"/forms/{code}/?submitted=1")


@login_required
def presentation_responses(request, pk):
    """Google Forms styled Response Dashboard with Summary, Question, and Individual tabs."""
    presentation = get_object_or_404(Presentation, pk=pk, owner=request.user)
    slides = list(presentation.slides.prefetch_related("options", "responses").all())

    all_responses = list(
        Response.objects.filter(slide__presentation=presentation)
        .select_related("option", "slide")
        .order_by("created_at")
    )

    participants = {
        p.pid: p.nickname
        for p in Participant.objects.filter(presentation=presentation)
    }

    # Group responses by respondent (participant_id)
    respondents_dict = {}
    for r in all_responses:
        pid = r.participant_id
        if pid not in respondents_dict:
            respondents_dict[pid] = {
                "pid": pid,
                "name": participants.get(pid, f"Respondent {len(respondents_dict) + 1}"),
                "submitted_at": r.created_at,
                "answers": {},
            }
        
        # Format human-friendly answer
        if r.option_id and r.option:
            ans_str = r.option.text
        elif r.value is not None:
            ans_str = str(r.value)
        else:
            ans_str = r.text

        respondents_dict[pid]["answers"][r.slide_id] = {
            "text": ans_str,
            "option_id": r.option_id,
            "value": r.value,
            "is_correct": r.option.is_correct if (r.option_id and r.option) else None,
            "created_at": r.created_at.strftime("%b %d, %Y, %I:%M %p"),
        }

    respondents_list = list(respondents_dict.values())
    total_respondents = len(respondents_list)

    # Question statistics for Summary & Question tabs
    questions_summary = []
    for idx, s in enumerate(slides, start=1):
        s_responses = [r for r in all_responses if r.slide_id == s.id]
        total_answers = len(s_responses)

        opts_data = []
        if s.type in (Slide.POLL, Slide.QUIZ, Slide.TRUEFALSE, Slide.DROPDOWN):
            for opt in s.options.all():
                c = sum(1 for r in s_responses if r.option_id == opt.id)
                pct = round((c / total_answers * 100), 1) if total_answers else 0
                opts_data.append({
                    "id": opt.id,
                    "text": opt.text,
                    "count": c,
                    "pct": pct,
                    "is_correct": opt.is_correct if s.type == Slide.QUIZ else None,
                })
        
        scale_data = []
        scale_avg = None
        if s.type == Slide.SCALE:
            vals = [r.value for r in s_responses if r.value is not None]
            if vals:
                scale_avg = round(sum(vals) / len(vals), 2)
            for num in range(s.scale_min, s.scale_max + 1):
                c = vals.count(num)
                pct = round((c / len(vals) * 100), 1) if vals else 0
                scale_data.append({"val": num, "count": c, "pct": pct})

        text_responses = []
        if s.type in TEXT_ANSWER_TYPES:
            text_responses = [
                {
                    "id": r.id,
                    "text": r.text,
                    "author": participants.get(r.participant_id, "Anonymous"),
                    "created_at": r.created_at.strftime("%b %d, %H:%M"),
                }
                for r in reversed(s_responses)
                if r.text
            ]

        questions_summary.append({
            "slide": s,
            "num": idx,
            "total_answers": total_answers,
            "options": opts_data,
            "scale": scale_data,
            "scale_avg": scale_avg,
            "texts": text_responses,
        })

    # Prepare JSON serializable individual data for fast pagination without page reloads
    individual_json = [
        {
            "num": i + 1,
            "pid": resp["pid"],
            "name": resp["name"],
            "submitted_at": resp["submitted_at"].strftime("%B %d, %Y at %I:%M %p"),
            "answers": {
                str(sid): ans["text"] for sid, ans in resp["answers"].items()
            },
        }
        for i, resp in enumerate(respondents_list)
    ]

    return render(
        request,
        "polls/responses_dashboard.html",
        {
            "presentation": presentation,
            "slides": slides,
            "total_respondents": total_respondents,
            "questions_summary": questions_summary,
            "individual_json": individual_json,
            "respondents_list": respondents_list,
        },
    )


@login_required
@require_POST
def presentation_toggle_accepting(request, pk):
    """Toggle whether a form / presentation is accepting responses."""
    presentation = get_object_or_404(Presentation, pk=pk, owner=request.user)
    presentation.accepting_responses = not presentation.accepting_responses
    presentation.save(update_fields=["accepting_responses"])

    services.broadcast(
        presentation.id,
        {
            "type": "accepting_responses_toggled",
            "accepting_responses": presentation.accepting_responses,
        },
    )

    return JsonResponse({
        "ok": True,
        "accepting_responses": presentation.accepting_responses,
        "status_label": "Accepting responses" if presentation.accepting_responses else "Responses paused",
    })


@login_required
@require_POST
def presentation_delete_all_responses(request, pk):
    """Delete all responses and participants for a presentation / form."""
    presentation = get_object_or_404(Presentation, pk=pk, owner=request.user)
    Response.objects.filter(slide__presentation=presentation).delete()
    Participant.objects.filter(presentation=presentation).delete()

    services.broadcast(
        presentation.id,
        {"type": "all_responses_cleared"},
    )

    messages.success(request, "All responses have been successfully cleared.")
    return redirect("presentation_responses", pk=pk)


@login_required
@require_POST
def presentation_delete_participant_response(request, pk, participant_id):
    """Delete one specific individual respondent's submission."""
    presentation = get_object_or_404(Presentation, pk=pk, owner=request.user)
    deleted_count, _ = Response.objects.filter(
        slide__presentation=presentation, participant_id=participant_id
    ).delete()
    Participant.objects.filter(presentation=presentation, pid=participant_id).delete()

    messages.success(request, "Individual response deleted.")
    return redirect("presentation_responses", pk=pk)

