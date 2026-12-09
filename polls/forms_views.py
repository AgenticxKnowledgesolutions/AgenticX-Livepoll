import csv
import io
import json
import logging
import os
import random
import re
import secrets
from datetime import datetime
from pathlib import Path

import openpyxl
from openpyxl.styles import Font
import qrcode
import qrcode.image.svg
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator, validate_email
from django.core.files.storage import default_storage
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.db.models import Avg, Count, Prefetch, Q
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.text import get_valid_filename
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.http import require_POST

from .form_models import (
    FORM_THEME_CHOICES,
    QUESTION_TYPE_CHOICES,
    ExportFile,
    Form,
    FormFolder,
    FormGridColumn,
    FormGridRow,
    FormOption,
    FormQuestion,
    FormResponse,
    FormSection,
    QuestionResponse,
)
from .services import hash_ip

logger = logging.getLogger(__name__)


# ==============================================================================
# 1. FORMS DASHBOARD & TEMPLATES
# ==============================================================================

FORM_TEMPLATES = [
    {
        "id": "event_reg",
        "name": "Event Registration",
        "subtitle": "Attendance, tracks & diet",
        "category": "Events",
        "accent": "#0D9488",
        "theme": "teal_modern",
        "badge": "",
        "preview_type": "list",
        "primary": True,
        "title": "Event Registration",
        "desc": "Register your seat for the upcoming event. Please fill in your details below.",
        "questions": [
            {"type": "short_answer", "title": "Full Name", "req": True},
            {"type": "email", "title": "Email Address", "req": True},
            {"type": "short_answer", "title": "Organization / Institution", "req": False},
            {"type": "multiple_choice", "title": "How will you attend?", "req": True, "options": ["In Person", "Virtual Livestream"]},
            {"type": "checkboxes", "title": "Dietary preferences:", "req": False, "options": ["None / Standard", "Vegetarian", "Vegan", "Gluten-Free"]},
        ],
    },
    {
        "id": "contact",
        "name": "Contact Information",
        "subtitle": "Name, email, phone & notes",
        "category": "General",
        "accent": "#14213D",
        "theme": "navy_professional",
        "badge": "",
        "preview_type": "lines",
        "primary": True,
        "title": "Contact Information",
        "desc": "Please share your up-to-date contact details.",
        "questions": [
            {"type": "short_answer", "title": "Full Name", "req": True},
            {"type": "email", "title": "Email Address", "req": True},
            {"type": "phone", "title": "Phone Number", "req": False},
            {"type": "paragraph", "title": "Mailing Address", "req": False},
            {"type": "paragraph", "title": "Comments or Notes", "req": False},
        ],
    },
    {
        "id": "rsvp",
        "name": "Event RSVP",
        "subtitle": "Yes/No conditional branching",
        "category": "Events",
        "accent": "#8B5CF6",
        "theme": "purple_creative",
        "badge": "Branched",
        "preview_type": "radio",
        "primary": True,
        "title": "Event RSVP",
        "desc": "Let us know if you can make it! Questions adapt based on your response.",
        "sections": [
            {
                "title": "RSVP Confirmation",
                "after_section_action": "next",
                "questions": [
                    {"type": "short_answer", "title": "Your Name", "req": True},
                    {
                        "type": "multiple_choice",
                        "title": "Can you attend?",
                        "req": True,
                        "options": [
                            {"text": "Yes, I'll be there!", "branch_to": 1},
                            {"text": "Sorry, I can't make it", "branch_to": 2},
                        ],
                    },
                ],
            },
            {
                "title": "Attendance Details",
                "after_section_action": "submit",
                "questions": [
                    {"type": "dropdown", "title": "Number of guests (including you)", "req": True, "options": ["1", "2", "3", "4+"]},
                    {"type": "checkboxes", "title": "Any food allergies or preferences?", "req": False, "options": ["None", "Vegetarian", "Vegan", "Nut-Free"]},
                ],
            },
            {
                "title": "Send a Note",
                "after_section_action": "submit",
                "questions": [
                    {"type": "paragraph", "title": "We'll miss you! Leave a note or message for the host (optional):", "req": False},
                ],
            },
        ],
    },
    {
        "id": "feedback",
        "name": "Customer Feedback",
        "subtitle": "Rating scale & open feedback",
        "category": "Feedback",
        "accent": "#F59E0B",
        "theme": "amber_minimal",
        "badge": "",
        "preview_type": "scale",
        "primary": True,
        "title": "Customer Feedback Survey",
        "desc": "We value your opinion. Please take a few moments to help us improve our service.",
        "questions": [
            {"type": "short_answer", "title": "What is your name?", "req": False},
            {"type": "linear_scale", "title": "How satisfied are you with our product?", "req": True, "min": 1, "max": 5, "min_lbl": "1 - Very Dissatisfied", "max_lbl": "5 - Extremely Satisfied"},
            {"type": "multiple_choice", "title": "How did you hear about us?", "req": True, "options": ["Social Media", "Friend or Colleague", "Search Engine", "Online Advertisement"]},
            {"type": "checkboxes", "title": "Which features do you use most frequently?", "req": False, "options": ["Real-time Polling", "Audience Q&A", "Live Word Clouds", "Analytics Reports"]},
            {"type": "paragraph", "title": "What can we do to make your experience even better?", "req": False},
        ],
    },
    {
        "id": "quiz",
        "name": "Knowledge Quiz",
        "subtitle": "Auto-graded points & key",
        "category": "Education",
        "accent": "#14213D",
        "theme": "navy_professional",
        "badge": "Quiz",
        "preview_type": "quiz",
        "primary": True,
        "title": "General Knowledge Assessment Quiz",
        "desc": "Test your knowledge! Answer all questions. Scores are calculated automatically.",
        "is_quiz": True,
        "questions": [
            {"type": "multiple_choice", "title": "Which protocol powers real-time bidirectional web communication?", "req": True, "pts": 10, "options": ["HTTP/1.1", "WebSocket", "FTP", "SMTP"], "correct": 1},
            {"type": "multiple_choice", "title": "In Python, which keyword defines an anonymous function?", "req": True, "pts": 10, "options": ["def", "lambda", "async", "func"], "correct": 1},
            {"type": "checkboxes", "title": "Which of the following are valid HTTP methods? (Select all that apply)", "req": True, "pts": 15, "options": ["GET", "POST", "FETCH", "DELETE"], "correct_multi": [0, 1, 3]},
            {"type": "linear_scale", "title": "Rate the difficulty of this assessment:", "req": False, "min": 1, "max": 5, "min_lbl": "1 - Too Easy", "max_lbl": "5 - Very Hard"},
        ],
    },
    {
        "id": "role_branched",
        "name": "Role-Based Intake",
        "subtitle": "Faculty / Student or Team split",
        "category": "Events",
        "accent": "#FFB020",
        "theme": "classic_linen",
        "badge": "Branched",
        "preview_type": "radio",
        "primary": False,
        "title": "Role-Based Registration & Feedback",
        "desc": "One link for everyone — questions adapt automatically based on your selected role.",
        "sections": [
            {
                "title": "General Info & Role",
                "after_section_action": "next",
                "questions": [
                    {"type": "short_answer", "title": "Full Name", "req": True},
                    {"type": "email", "title": "Email Address", "req": True},
                    {
                        "type": "multiple_choice",
                        "title": "Select your role:",
                        "req": True,
                        "options": [
                            {"text": "Faculty / Organizer", "branch_to": 1},
                            {"text": "Student / Participant", "branch_to": 2},
                        ],
                    },
                ],
            },
            {
                "title": "Faculty / Organizer Details",
                "after_section_action": "submit",
                "questions": [
                    {"type": "short_answer", "title": "Department / Organization", "req": True},
                    {"type": "dropdown", "title": "Designation", "req": True, "options": ["Professor", "Assistant Professor", "Team Lead", "Guest Speaker"]},
                    {"type": "paragraph", "title": "Session / Logistics Notes", "req": False},
                ],
            },
            {
                "title": "Student / Participant Details",
                "after_section_action": "submit",
                "questions": [
                    {"type": "short_answer", "title": "Registration / Roll Number", "req": True},
                    {"type": "dropdown", "title": "Year / Level", "req": True, "options": ["1st Year", "2nd Year", "3rd Year", "Final Year", "Postgraduate"]},
                    {"type": "paragraph", "title": "What do you hope to learn?", "req": False},
                ],
            },
        ],
    },
    {
        "id": "tshirt",
        "name": "T-Shirt Sign Up",
        "subtitle": "Sizes, colors & pickup info",
        "category": "Events",
        "accent": "#0D9488",
        "theme": "teal_modern",
        "badge": "",
        "preview_type": "list",
        "primary": False,
        "title": "T-Shirt & Swag Sign Up",
        "desc": "Reserve your event T-shirt size below.",
        "questions": [
            {"type": "short_answer", "title": "Full Name", "req": True},
            {"type": "multiple_choice", "title": "Shirt Size", "req": True, "options": ["XS", "S", "M", "L", "XL", "XXL"]},
            {"type": "dropdown", "title": "Preferred Color", "req": False, "options": ["Midnight Navy", "Classic White", "Amber Gold"]},
            {"type": "paragraph", "title": "Additional notes (e.g. pickup preference)", "req": False},
        ],
    },
    {
        "id": "course_eval",
        "name": "Session Evaluation",
        "subtitle": "Instructor, pace & takeaways",
        "category": "Education",
        "accent": "#8B5CF6",
        "theme": "purple_creative",
        "badge": "",
        "preview_type": "scale",
        "primary": False,
        "title": "Workshop & Course Evaluation",
        "desc": "Share your feedback on today's session so we can keep improving.",
        "questions": [
            {"type": "linear_scale", "title": "How clear and engaging was the session?", "req": True, "min": 1, "max": 5, "min_lbl": "Poor", "max_lbl": "Excellent"},
            {"type": "multiple_choice", "title": "How was the pace of the session?", "req": True, "options": ["Too slow", "Just right", "Too fast"]},
            {"type": "paragraph", "title": "What was your biggest takeaway?", "req": False},
        ],
    },
]

# ==============================================================================
# SHARED HELPERS
# ==============================================================================

QUESTION_TYPES = {k for k, _ in QUESTION_TYPE_CHOICES}
TYPE_ALIASES = {"multiple_choice_grid": "mc_grid"}
CHOICE_TYPES = ("multiple_choice", "checkboxes", "dropdown")
BRANCH_TYPES = ("multiple_choice", "dropdown")
GRID_TYPES = ("mc_grid", "checkbox_grid")
CONTENT_TYPES = ("section_header", "image_card", "text_card")
TEXT_TYPES = ("short_answer", "paragraph", "email", "phone")
TEXT_VALIDATIONS = ("", "email", "phone", "number", "url")
FONT_STYLES = ("sans", "serif", "mono")
THEME_KEYS = {k for k, _ in FORM_THEME_CHOICES}
OTHER_VALUE = "__other__"
PHONE_RE = re.compile(r"^\+?[0-9 ()\-.]{6,24}$")
HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

QUESTION_COPY_FIELDS = (
    "question_type", "title", "description", "image_url", "required",
    "min_length", "max_length", "min_selections", "max_selections",
    "validation_type", "validation_value", "custom_error_message",
    "scale_min", "scale_max", "scale_min_label", "scale_max_label",
    "allowed_file_types", "max_file_size_mb", "max_file_count",
    "has_other_option", "shuffle_options", "points",
    "correct_feedback", "incorrect_feedback",
)
FORM_COPY_FIELDS = (
    "description", "is_quiz", "total_points", "release_scores_immediately",
    "show_correct_answers", "show_point_values", "show_question_feedback",
    "collect_emails", "allow_anonymous", "limit_one_response",
    "allow_response_editing", "max_responses", "closed_message",
    "show_progress_bar", "shuffle_questions", "confirmation_message",
    "allow_view_summary", "show_submit_another", "theme_preset",
    "header_color", "bg_color", "font_style", "header_image_url",
)


def clean_question_type(raw):
    value = str(raw or "")
    value = TYPE_ALIASES.get(value, value)
    return value if value in QUESTION_TYPES else "short_answer"


def _as_pk(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def _as_bool(value):
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "on", "yes")
    return bool(value)


def _opt_int(value, lo=0, hi=100000):
    """Optional positive int: blank/None/invalid -> None, otherwise clamped."""
    if value in (None, ""):
        return None
    try:
        num = int(value)
    except (TypeError, ValueError):
        return None
    return max(lo, min(hi, num))


def _text(value, limit=None):
    text = "" if value is None else str(value)
    return text[:limit] if limit else text


def valid_phone(value):
    digits = re.sub(r"\D", "", value)
    return bool(PHONE_RE.match(value)) and 7 <= len(digits) <= 15


def input_kind(q):
    """How a question is answered on the public form (email/phone get their own inputs)."""
    if q.question_type in ("email", "phone"):
        return q.question_type
    if q.question_type == "short_answer" and q.validation_type in ("email", "phone", "number", "url"):
        return q.validation_type
    return q.question_type


def _ordered_questions(form):
    return form.questions.exclude(question_type__in=CONTENT_TYPES).order_by("section__order", "order", "id")


def copy_question(src, form, section, order, sec_map=None):
    """Copy a question with its options and grid; branching is kept only when sec_map maps the sections."""
    data = {f: getattr(src, f) for f in QUESTION_COPY_FIELDS}
    new_q = FormQuestion.objects.create(form=form, section=section, order=order, **data)
    for opt in src.options.all():
        FormOption.objects.create(
            question=new_q,
            text=opt.text,
            image_url=opt.image_url,
            order=opt.order,
            is_correct=opt.is_correct,
            go_to_section=(sec_map or {}).get(opt.go_to_section_id),
        )
    for row in src.grid_rows.all():
        FormGridRow.objects.create(question=new_q, text=row.text, order=row.order)
    for col in src.grid_columns.all():
        FormGridColumn.objects.create(question=new_q, text=col.text, order=col.order)
    return new_q


def _owned_form(request, pk):
    return get_object_or_404(Form, pk=pk, owner=request.user)


def _wants_json(request):
    return (
        request.headers.get("x-requested-with") == "XMLHttpRequest"
        or "application/json" in request.headers.get("Accept", "")
        or request.content_type == "application/json"
    )


# ==============================================================================
# 1. FORMS DASHBOARD & CREATION
# ==============================================================================

@login_required
def forms_dashboard(request):
    """Lists all forms owned by the user with search, sort, and status filters."""
    query = request.GET.get("q", "").strip()
    status_filter = request.GET.get("status", "active")
    sort_by = request.GET.get("sort", "updated")

    base_qs = Form.objects.filter(owner=request.user)
    forms = base_qs

    if status_filter == "active":
        forms = forms.filter(status="published", accepting_responses=True)
    elif status_filter in ("published", "draft", "archived"):
        forms = forms.filter(status=status_filter)
    elif status_filter == "all":
        forms = forms.exclude(status="archived")

    if query:
        forms = forms.filter(Q(title__icontains=query) | Q(description__icontains=query))

    if sort_by == "name":
        forms = forms.order_by("title")
    elif sort_by == "created":
        forms = forms.order_by("-created_at")
    else:  # default: recently updated
        forms = forms.order_by("-updated_at")

    active_count = base_qs.filter(status="published", accepting_responses=True).count()
    published_count = base_qs.filter(status="published").count()
    draft_count = base_qs.filter(status="draft").count()
    archived_count = base_qs.filter(status="archived").count()

    context = {
        "forms": forms,
        "query": query,
        "status_filter": status_filter,
        "sort_by": sort_by,
        "active_count": active_count,
        "published_count": published_count,
        "draft_count": draft_count,
        "archived_count": archived_count,
        "form_templates_primary": [t for t in FORM_TEMPLATES if t.get("primary")],
        "form_templates_more": [t for t in FORM_TEMPLATES if not t.get("primary")],
    }
    return render(request, "polls/forms/dashboard.html", context)


@login_required
def form_create_blank(request):
    """Creates a new blank form and redirects to the editor."""
    if request.method == "POST":
        title = request.POST.get("title", "").strip()[:255] or "Untitled form"
    else:
        title = "Untitled form"
    form = Form.objects.create(
        owner=request.user,
        title=title,
        status="draft",
        theme_preset="classic_linen",
    )
    section = FormSection.objects.create(form=form, title="", order=0)
    q = FormQuestion.objects.create(
        form=form,
        section=section,
        question_type="multiple_choice",
        title="Untitled Question",
        order=0,
    )
    FormOption.objects.create(question=q, text="Option 1", order=0)

    messages.success(request, f"New form '{form.title}' created.")
    return redirect("form_editor", pk=form.pk)


@login_required
@require_POST
def form_create_from_template(request):
    """Creates a form pre-populated from one of the built-in templates."""
    template_type = (
        request.POST.get("template_id")
        or request.POST.get("template")
        or "feedback"
    ).strip()

    tpl_map = {t["id"]: t for t in FORM_TEMPLATES}
    tpl = tpl_map.get(template_type, tpl_map["feedback"])

    with transaction.atomic():
        form = Form.objects.create(
            owner=request.user,
            title=tpl["title"],
            description=tpl["desc"],
            theme_preset=tpl.get("theme", "classic_linen"),
            is_quiz=tpl.get("is_quiz", False),
            status="draft",
        )

        raw_sections = tpl.get("sections") or [
            {"title": "", "after_section_action": "next", "questions": tpl.get("questions", [])}
        ]

        # Pass 1: Create all sections so forward branch_to indices resolve
        created_sections = []
        for s_idx, s_data in enumerate(raw_sections):
            sec = FormSection.objects.create(
                form=form,
                title=s_data.get("title", ""),
                description=s_data.get("description", ""),
                order=s_idx,
                after_section_action=s_data.get("after_section_action", "next"),
            )
            created_sections.append((sec, s_data))

        # Pass 2: Create questions and options with optional section branching
        total_pts = 0
        for sec, s_data in created_sections:
            for idx, q_data in enumerate(s_data.get("questions", [])):
                pts = q_data.get("pts", 0)
                total_pts += pts
                q = FormQuestion.objects.create(
                    form=form,
                    section=sec,
                    question_type=clean_question_type(q_data["type"]),
                    title=q_data["title"],
                    required=q_data.get("req", False),
                    points=pts,
                    order=idx,
                    scale_min=q_data.get("min", 1),
                    scale_max=q_data.get("max", 5),
                    scale_min_label=q_data.get("min_lbl", ""),
                    scale_max_label=q_data.get("max_lbl", ""),
                    validation_type=q_data.get("val_type", ""),
                )
                if "options" in q_data:
                    correct_idx = q_data.get("correct")
                    correct_multi = q_data.get("correct_multi", [])
                    for opt_idx, opt_item in enumerate(q_data["options"]):
                        if isinstance(opt_item, dict):
                            opt_text = opt_item.get("text", f"Option {opt_idx + 1}")
                            branch_idx = opt_item.get("branch_to")
                            go_sec = created_sections[branch_idx][0] if (branch_idx is not None and 0 <= branch_idx < len(created_sections)) else None
                            is_corr = bool(opt_item.get("is_correct", False))
                        else:
                            opt_text = str(opt_item)
                            go_sec = None
                            is_corr = (opt_idx == correct_idx) or (opt_idx in correct_multi)
                        FormOption.objects.create(
                            question=q,
                            text=opt_text,
                            order=opt_idx,
                            is_correct=is_corr,
                            go_to_section=go_sec,
                        )

        form.total_points = total_pts
        form.save(update_fields=["total_points"])

    messages.success(request, f"Template '{form.title}' created.")
    return redirect("form_editor", pk=form.pk)


@login_required
@require_POST
def form_duplicate(request, pk):
    """Duplicates a form with its settings, sections, branching, questions and options."""
    src = _owned_form(request, pk)
    with transaction.atomic():
        dup = Form.objects.create(
            owner=request.user,
            title=f"Copy of {src.title}"[:255],
            status="draft",
            **{f: getattr(src, f) for f in FORM_COPY_FIELDS},
        )
        sec_map = {}
        src_sections = list(src.sections.all())
        for sec in src_sections:
            sec_map[sec.id] = FormSection.objects.create(
                form=dup,
                title=sec.title,
                description=sec.description,
                order=sec.order,
                after_section_action=sec.after_section_action,
            )
        for sec in src_sections:
            if sec.goto_section_id in sec_map:
                new_sec = sec_map[sec.id]
                new_sec.goto_section = sec_map[sec.goto_section_id]
                new_sec.save(update_fields=["goto_section"])

        for q in src.questions.prefetch_related("options", "grid_rows", "grid_columns"):
            copy_question(q, dup, sec_map.get(q.section_id), q.order, sec_map=sec_map)

    messages.success(request, f"Form duplicated as '{dup.title}'.")
    return redirect("form_editor", pk=dup.pk)


@login_required
@require_POST
def form_rename(request, pk):
    form = _owned_form(request, pk)
    title = request.POST.get("title", "").strip()
    if title:
        form.title = title[:255]
        form.save(update_fields=["title", "updated_at"])
        messages.success(request, "Form renamed successfully.")
    return redirect("forms_dashboard")


@login_required
@require_POST
def form_toggle_archive(request, pk):
    form = _owned_form(request, pk)
    if form.status == "archived":
        form.status = "published"
        msg = f"Form '{form.title}' restored from archive."
    else:
        form.status = "archived"
        msg = f"Form '{form.title}' moved to archive."
    form.save(update_fields=["status", "updated_at"])
    messages.success(request, msg)
    return redirect("forms_dashboard")


@login_required
@require_POST
def form_delete(request, pk):
    form = _owned_form(request, pk)
    title = form.title
    form.delete()
    messages.success(request, f"Form '{title}' deleted permanently.")
    return redirect("forms_dashboard")


# ==============================================================================
# 2. EDITOR & AUTOSAVE API
# ==============================================================================

def _question_payload(q):
    return {
        "id": q.pk,
        "title": q.title,
        "description": q.description,
        "question_type": clean_question_type(q.question_type),
        "is_required": q.required,
        "order": q.order,
        "scale_min": q.scale_min,
        "scale_max": q.scale_max,
        "scale_min_label": q.scale_min_label,
        "scale_max_label": q.scale_max_label,
        "quiz_points": q.points,
        "validation_type": q.validation_type,
        "min_length": q.min_length,
        "max_length": q.max_length,
        "min_selections": q.min_selections,
        "max_selections": q.max_selections,
        "has_other_option": q.has_other_option,
        "shuffle_options": q.shuffle_options,
        "answer_count": getattr(q, "answer_count", 0),
        "options": [
            {
                "id": opt.pk,
                "text": opt.text,
                "is_correct": opt.is_correct,
                "order": opt.order,
                "go_to_section": opt.go_to_section_id,
            }
            for opt in q.options.all()
        ],
        "rows": [{"id": r.pk, "text": r.text, "order": r.order} for r in q.grid_rows.all()],
        "columns": [{"id": c.pk, "text": c.text, "order": c.order} for c in q.grid_columns.all()],
    }


@login_required
def form_editor(request, pk):
    """Renders the form editor with questions, settings, theme and sharing."""
    form = _owned_form(request, pk)

    if not form.sections.exists():
        FormSection.objects.create(form=form, title="", order=0)

    other_forms = (
        Form.objects.filter(owner=request.user)
        .exclude(pk=form.pk)
        .annotate(question_total=Count("questions"))
        .only("id", "title")
    )

    sections_data = []
    q_qs = FormQuestion.objects.annotate(answer_count=Count("answers")).prefetch_related(
        "options", "grid_rows", "grid_columns"
    )
    for s in form.sections.prefetch_related(Prefetch("questions", queryset=q_qs)).all():
        sections_data.append({
            "id": s.pk,
            "title": s.title,
            "description": s.description,
            "order": s.order,
            "after_section_action": s.after_section_action,
            "goto_section": s.goto_section_id,
            "questions": [_question_payload(q) for q in s.questions.all()],
        })

    form_structure = {
        "pk": form.pk,
        "title": form.title,
        "description": form.description,
        "is_quiz": form.is_quiz,
        "theme": form.theme_preset,
        "font_style": form.font_style,
        "status": form.status,
        "share_code": form.share_code,
        "is_published": (form.status == "published"),
        "sections": sections_data,
    }

    context = {
        "form": form,
        "form_structure_json": form_structure,
        "other_forms": other_forms,
        "theme_choices": FORM_THEME_CHOICES,
        "question_type_choices": QUESTION_TYPE_CHOICES,
        "public_url": request.build_absolute_uri(reverse("public_form_view", args=[form.share_code])),
        "close_date_local": timezone.localtime(form.close_date).strftime("%Y-%m-%dT%H:%M") if form.close_date else "",
    }
    return render(request, "polls/forms/editor.html", context)


def _sync_children(existing_qs, model, question, items, default_text, id_map, extra=None):
    """Update rows in place by id (so saved answers keep pointing at them), create new ones, drop removed ones."""
    existing = {obj.pk: obj for obj in existing_qs}
    keep = set()
    for idx, item in enumerate(items or []):
        if not isinstance(item, dict):
            item = {"text": item}
        text = _text(item.get("text"), 255).strip() or default_text(idx)
        fields = {"text": text, "order": idx}
        if extra:
            fields.update(extra(item))
        obj = existing.get(_as_pk(item.get("id")))
        if obj is not None and obj.pk not in keep:
            changed = [k for k, v in fields.items() if getattr(obj, k) != v]
            for k in changed:
                setattr(obj, k, fields[k])
            if changed:
                obj.save(update_fields=changed)
        else:
            obj = model.objects.create(question=question, **fields)
        temp_id = item.get("temp_id")
        if temp_id not in (None, ""):
            id_map[str(temp_id)] = obj.pk
        keep.add(obj.pk)
    for pk, obj in existing.items():
        if pk not in keep:
            obj.delete()


def _question_fields(q_data, q_idx):
    """Validated question fields from an autosave payload. Optional keys are only set when sent."""
    q_type = clean_question_type(q_data.get("question_type") or q_data.get("type") or "multiple_choice")
    scale_min = 0 if _opt_int(q_data.get("scale_min"), 0, 1) == 0 else 1
    scale_max = _opt_int(q_data.get("scale_max"), 2, 10) or 5
    fields = {
        "question_type": q_type,
        "title": _text(q_data.get("title", "Untitled Question"), 5000),
        "description": _text(q_data.get("description", ""), 5000),
        "required": _as_bool(q_data.get("is_required", q_data.get("required", False))),
        "order": q_idx,
        "points": _opt_int(q_data.get("quiz_points", q_data.get("points", 0)), 0, 1000) or 0,
        "scale_min": scale_min,
        "scale_max": max(scale_max, scale_min + 1),
        "scale_min_label": _text(q_data.get("scale_min_label", ""), 100),
        "scale_max_label": _text(q_data.get("scale_max_label", ""), 100),
    }
    if "validation_type" in q_data:
        vt = _text(q_data.get("validation_type"))
        fields["validation_type"] = vt if vt in TEXT_VALIDATIONS else ""
    for key in ("min_length", "max_length", "min_selections", "max_selections"):
        if key in q_data:
            fields[key] = _opt_int(q_data.get(key), 0, 100000) or None
    for key in ("has_other_option", "shuffle_options"):
        if key in q_data:
            fields[key] = _as_bool(q_data.get(key))
    return fields


@login_required
@require_POST
def form_autosave_api(request, pk):
    """Auto-saves the form structure (title, description, sections, questions, options, grids)."""
    form = _owned_form(request, pk)
    try:
        data = json.loads(request.body.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("payload must be an object")
    except Exception as e:
        return JsonResponse({"status": "error", "message": f"Invalid JSON payload: {e}"}, status=400)

    section_id_map, question_id_map = {}, {}
    option_id_map, row_id_map, col_id_map = {}, {}, {}

    with transaction.atomic():
        if "title" in data:
            form.title = _text(data["title"], 255).strip() or "Untitled form"
        if "description" in data:
            form.description = _text(data["description"], 10000).strip()
        if "is_quiz" in data:
            form.is_quiz = _as_bool(data["is_quiz"])
        if "status" in data and data["status"] in ("published", "draft", "archived"):
            form.status = data["status"]
        theme = data.get("theme_preset", data.get("theme"))
        if theme in THEME_KEYS:
            form.theme_preset = theme
        if data.get("font_style") in FONT_STYLES:
            form.font_style = data["font_style"]
        for key in ("header_color", "bg_color"):
            if isinstance(data.get(key), str) and HEX_RE.match(data[key]):
                setattr(form, key, data[key])
        if "accepting_responses" in data:
            form.accepting_responses = _as_bool(data["accepting_responses"])

        sections_data = data.get("sections")
        if isinstance(sections_data, list):
            seen_section_ids, seen_question_ids = set(), set()
            sec_lookup, resolved_sections = {}, []

            # Pass 1: create/update all sections so forward go_to_section references resolve
            for s_idx, s_data in enumerate(sections_data):
                if not isinstance(s_data, dict):
                    continue
                sec = None
                sec_pk = _as_pk(s_data.get("id"))
                if sec_pk:
                    sec = FormSection.objects.filter(pk=sec_pk, form=form).first()
                after_action = s_data.get("after_section_action", "next")
                if after_action not in ("next", "submit", "goto"):
                    after_action = "next"
                title = _text(s_data.get("title", f"Section {s_idx + 1}"), 255)
                description = _text(s_data.get("description", ""), 5000)
                if sec:
                    sec.title, sec.description, sec.order, sec.after_section_action = title, description, s_idx, after_action
                    sec.save()
                else:
                    sec = FormSection.objects.create(
                        form=form, title=title, description=description, order=s_idx, after_section_action=after_action,
                    )
                seen_section_ids.add(sec.pk)
                temp_id = s_data.get("temp_id")
                if temp_id not in (None, ""):
                    sec_lookup[str(temp_id)] = sec
                    section_id_map[str(temp_id)] = sec.pk
                sec_lookup[str(sec.pk)] = sec
                resolved_sections.append((sec, s_data))

            def find_section(raw):
                return sec_lookup.get(str(raw)) if raw not in (None, "") else None

            # Pass 2: section-level jumps, then questions/options/grids
            for sec, s_data in resolved_sections:
                target = find_section(s_data.get("goto_section")) if sec.after_section_action == "goto" else None
                if sec.goto_section_id != (target.pk if target else None):
                    sec.goto_section = target
                    sec.save(update_fields=["goto_section"])

                for q_idx, q_data in enumerate(s_data.get("questions") or []):
                    if not isinstance(q_data, dict):
                        continue
                    fields = _question_fields(q_data, q_idx)
                    q = None
                    q_pk = _as_pk(q_data.get("id"))
                    if q_pk:
                        q = FormQuestion.objects.filter(pk=q_pk, form=form).first()
                    if q is not None and q.pk not in seen_question_ids:
                        q.section = sec
                        for k, v in fields.items():
                            setattr(q, k, v)
                        q.save()
                    else:
                        q = FormQuestion.objects.create(form=form, section=sec, **fields)
                    seen_question_ids.add(q.pk)
                    q_temp_id = q_data.get("temp_id")
                    if q_temp_id not in (None, ""):
                        question_id_map[str(q_temp_id)] = q.pk

                    def option_extra(item):
                        branch = find_section(item.get("go_to_section_id", item.get("go_to_section")))
                        return {
                            "is_correct": _as_bool(item.get("is_correct", False)),
                            "go_to_section_id": branch.pk if branch else None,
                        }

                    _sync_children(q.options.all(), FormOption, q, q_data.get("options"),
                                   lambda i: f"Option {i + 1}", option_id_map, option_extra)
                    _sync_children(q.grid_rows.all(), FormGridRow, q, q_data.get("rows", q_data.get("grid_rows")),
                                   lambda i: f"Row {i + 1}", row_id_map)
                    _sync_children(q.grid_columns.all(), FormGridColumn, q, q_data.get("columns", q_data.get("grid_columns")),
                                   lambda i: f"Column {i + 1}", col_id_map)

            removed_qs = form.questions.exclude(pk__in=seen_question_ids)
            if not _as_bool(data.get("confirm_delete_answers")) and QuestionResponse.objects.filter(question__in=removed_qs).exists():
                return JsonResponse({
                    "status": "confirm_required",
                    "message": "One or more deleted questions already have responses. Confirm deletion to proceed.",
                }, status=409)
            form.sections.exclude(pk__in=seen_section_ids).delete()
            removed_qs.delete()
            form.questions.filter(section=None).delete()

        form.total_points = sum(q.points for q in form.questions.all())
        form.save()

    return JsonResponse({
        "status": "ok",
        "saved_at": timezone.localtime().strftime("%I:%M:%S %p"),
        "total_points": form.total_points,
        "section_id_map": section_id_map,
        "question_id_map": question_id_map,
        "option_id_map": option_id_map,
        "row_id_map": row_id_map,
        "col_id_map": col_id_map,
    })


BOOL_SETTINGS = {
    "is_quiz": "is_quiz",
    "release_scores_immediately": "release_scores_immediately",
    "show_quiz_score": "release_scores_immediately",
    "show_correct_answers": "show_correct_answers",
    "show_point_values": "show_point_values",
    "show_question_feedback": "show_question_feedback",
    "collect_emails": "collect_emails",
    "allow_anonymous": "allow_anonymous",
    "limit_one_response": "limit_one_response",
    "allow_response_editing": "allow_response_editing",
    "show_progress_bar": "show_progress_bar",
    "shuffle_questions": "shuffle_questions",
    "allow_view_summary": "allow_view_summary",
    "show_submit_another": "show_submit_another",
    "allow_multiple_submissions": "show_submit_another",
    "accepting_responses": "accepting_responses",
    "is_accepting_responses": "accepting_responses",
}


@login_required
@require_POST
def form_reorder_api(request, pk):
    """Persists drag-and-drop section & question ordering without altering section IDs or branching targets."""
    form = _owned_form(request, pk)
    try:
        data = json.loads(request.body.decode("utf-8"))
        sections_payload = data.get("sections", [])
        if not isinstance(sections_payload, list):
            raise ValueError("Invalid sections list")
    except Exception:
        return JsonResponse({"status": "error", "message": "Invalid reorder payload."}, status=400)

    with transaction.atomic():
        sec_map = {s.pk: s for s in form.sections.all()}
        q_map = {q.pk: q for q in form.questions.all()}
        for s_idx, s_item in enumerate(sections_payload):
            if not isinstance(s_item, dict):
                continue
            sec = sec_map.get(_as_pk(s_item.get("id")))
            if not sec:
                continue
            if sec.order != s_idx:
                sec.order = s_idx
                sec.save(update_fields=["order"])
            for q_idx, q_id in enumerate(s_item.get("question_ids") or []):
                q = q_map.get(_as_pk(q_id))
                if not q:
                    continue
                if q.section_id != sec.pk or q.order != q_idx:
                    q.section_id = sec.pk
                    q.order = q_idx
                    q.save(update_fields=["section_id", "order"])
        form.save(update_fields=["updated_at"])

    return JsonResponse({"status": "ok"})


@login_required
def form_folder_api(request, pk):
    """Lists owner's local folders (GET) or creates/moves the form into a folder (POST)."""
    form = _owned_form(request, pk)
    if request.method == "POST":
        try:
            data = json.loads(request.body.decode("utf-8"))
        except Exception:
            data = request.POST
        new_name = (data.get("new_folder_name") or "").strip()[:120]
        if new_name:
            folder, _ = FormFolder.objects.get_or_create(owner=request.user, name=new_name)
            form.folder = folder
            form.save(update_fields=["folder", "updated_at"])
        else:
            fid = _as_pk(data.get("folder_id"))
            if fid:
                folder = get_object_or_404(FormFolder, pk=fid, owner=request.user)
                form.folder = folder
            else:
                form.folder = None
            form.save(update_fields=["folder", "updated_at"])

    folders = [
        {"id": f.pk, "name": f.name, "count": f.forms.count()}
        for f in FormFolder.objects.filter(owner=request.user).order_by("name", "id")
    ]
    return JsonResponse({
        "status": "ok",
        "folder_id": form.folder_id,
        "folder_name": form.folder.name if form.folder else "My Forms",
        "folders": folders,
    })


@login_required
@require_POST
def form_update_settings_api(request, pk):
    """Updates response, presentation and quiz settings. Only the keys sent are changed."""
    form = _owned_form(request, pk)
    try:
        data = json.loads(request.body.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError
    except Exception:
        data = request.POST

    for key, field in BOOL_SETTINGS.items():
        if key in data:
            setattr(form, field, _as_bool(data.get(key)))

    if data.get("status") in ("published", "draft", "archived"):
        form.status = data["status"]
        if form.status == "published" and "accepting_responses" not in data and "is_accepting_responses" not in data:
            form.accepting_responses = True

    if "max_responses" in data:
        form.max_responses = _opt_int(data.get("max_responses"), 0, 1000000) or 0

    for key in ("close_date", "closing_date"):
        if key in data:
            raw = (data.get(key) or "").strip() if isinstance(data.get(key), str) else data.get(key)
            if not raw:
                form.close_date = None
            else:
                parsed = parse_datetime(str(raw))
                if parsed is None:
                    return JsonResponse({"status": "error", "message": "The closing date is not a valid date and time."}, status=400)
                if timezone.is_naive(parsed):
                    parsed = timezone.make_aware(parsed, timezone.get_current_timezone())
                form.close_date = parsed

    for key in ("confirmation_message", "closed_message"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            setattr(form, key, value.strip()[:2000])

    form.save()
    return JsonResponse({
        "status": "ok",
        "form_status": form.status,
        "accepting_responses": form.accepting_responses,
        "is_accepting": form.is_accepting,
        "message": "Settings saved.",
    })


@login_required
@require_POST
def form_toggle_publish_api(request, pk):
    """AJAX endpoint to toggle published/draft status."""
    form = _owned_form(request, pk)
    if form.status == "published":
        form.status = "draft"
    else:
        form.status = "published"
        form.accepting_responses = True
    form.save(update_fields=["status", "accepting_responses", "updated_at"])
    return JsonResponse({
        "status": "ok",
        "form_status": form.status,
        "is_published": (form.status == "published"),
        "share_code": form.share_code,
        "message": "Form published. Anyone with the link can now respond." if form.status == "published" else "Form moved to Draft.",
    })


@login_required
@require_POST
def form_toggle_publish(request, pk):
    """Standard POST endpoint to toggle publish status from dashboard cards."""
    form = _owned_form(request, pk)
    if form.status == "published":
        form.status = "draft"
        messages.info(request, f"Form '{form.title}' set to Draft mode.")
    else:
        form.status = "published"
        form.accepting_responses = True
        messages.success(request, f"Form '{form.title}' is now Published and accepting responses.")
    form.save(update_fields=["status", "accepting_responses", "updated_at"])
    next_url = request.POST.get("next") or ""
    if not url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        next_url = reverse("forms_dashboard")
    return redirect(next_url)


@login_required
@require_POST
def form_import_questions_api(request, pk):
    """Copies all questions from another of the user's forms into the last section of this form."""
    target_form = _owned_form(request, pk)
    source_id = request.POST.get("source_form_id")
    if not source_id and request.content_type == "application/json":
        try:
            source_id = json.loads(request.body.decode("utf-8")).get("source_form_id")
        except Exception:
            source_id = None
    source_pk = _as_pk(source_id)
    source_form = get_object_or_404(Form, pk=source_pk, owner=request.user) if source_pk else None
    if source_form is None or source_form.pk == target_form.pk:
        if _wants_json(request):
            return JsonResponse({"status": "error", "message": "Choose another form to import from."}, status=400)
        raise Http404

    sec = target_form.sections.order_by("-order", "-id").first()
    if not sec:
        sec = FormSection.objects.create(form=target_form, title="", order=0)
    start = (sec.questions.order_by("-order").values_list("order", flat=True).first() or 0) + 1 if sec.questions.exists() else 0

    with transaction.atomic():
        imported = 0
        for q in _ordered_questions(source_form).prefetch_related("options", "grid_rows", "grid_columns"):
            copy_question(q, target_form, sec, start + imported)
            imported += 1
        target_form.total_points = sum(q.points for q in target_form.questions.all())
        target_form.save(update_fields=["total_points", "updated_at"])

    msg = f"Imported {imported} question{'s' if imported != 1 else ''} from '{source_form.title}'."
    if _wants_json(request):
        return JsonResponse({"status": "ok", "imported": imported, "message": msg})
    messages.success(request, msg)
    return redirect("form_editor", pk=target_form.pk)


MAX_IMPORT_EXCEL_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_IMPORT_EXCEL_ROWS = 500
EXCEL_TYPE_ALIASES = {
    "multiple_choice": "multiple_choice",
    "multiple choice": "multiple_choice",
    "radio": "multiple_choice",
    "checkbox": "checkboxes",
    "checkboxes": "checkboxes",
    "short_answer": "short_answer",
    "short answer": "short_answer",
    "text": "short_answer",
    "paragraph": "paragraph",
    "long_answer": "paragraph",
    "long answer": "paragraph",
    "dropdown": "dropdown",
    "select": "dropdown",
    "email": "email",
    "phone": "phone",
    "phone_number": "phone",
    "phone number": "phone",
    "linear_scale": "linear_scale",
    "linear scale": "linear_scale",
    "scale": "linear_scale",
    "rating": "linear_scale",
    "date": "date",
    "time": "time",
    "file_upload": "file_upload",
    "file upload": "file_upload",
    "file": "file_upload",
}
EXCEL_CHOICE_TYPES = {"multiple_choice", "checkboxes", "dropdown"}
EXCEL_BRANCH_TYPES = {"multiple_choice", "dropdown"}


def _split_excel_options(raw):
    text = str(raw or "").strip()
    if not text:
        return []
    sep = ";" if ";" in text else ","
    return [part.strip() for part in text.split(sep) if part.strip()]


def _parse_excel_required(raw):
    if isinstance(raw, bool):
        return raw, True
    val = str(raw if raw is not None else "").strip().lower()
    if val in ("", "no", "false", "0", "n"):
        return False, True
    if val in ("yes", "true", "1", "y"):
        return True, True
    return False, False


def _parse_excel_branching(raw, options, q_type, valid_section_titles):
    """Parses Go To Section cell. Supports a single section name or 'Option -> Section; ...' pairs."""
    text = str(raw or "").strip()
    if not text:
        return {}, []
    errors = []
    if q_type not in EXCEL_BRANCH_TYPES:
        errors.append("Go To Section is only supported for multiple_choice or dropdown.")
        return {}, errors

    mapping = {}
    if "->" in text or ":" in text:
        parts = [p.strip() for p in re.split(r"[;\n]+", text) if p.strip()]
        opt_lookup = {o.lower(): o for o in options}
        for part in parts:
            if "->" in part:
                opt_raw, sec_raw = part.split("->", 1)
            elif ":" in part:
                opt_raw, sec_raw = part.split(":", 1)
            else:
                errors.append(f"Invalid Go To Section rule '{part}'.")
                continue
            opt_name = opt_lookup.get(opt_raw.strip().lower())
            sec_name = sec_raw.strip()
            if not opt_name:
                errors.append(f"Option '{opt_raw.strip()}' not found in Options.")
                continue
            if sec_name.lower() not in valid_section_titles:
                errors.append(f"Invalid section '{sec_name}' in Go To Section.")
                continue
            mapping[opt_name] = sec_name
    else:
        if text.lower() not in valid_section_titles:
            errors.append(f"Invalid section '{text}' in Go To Section.")
        elif options:
            mapping[options[0]] = text
    return mapping, errors


@login_required
def form_import_excel_template(request, pk):
    """Downloads a sample .xlsx template for importing questions."""
    _owned_form(request, pk)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Questions"
    headers = ["Section", "Question", "Type", "Options", "Required", "Go To Section"]
    ws.append(headers)
    for cell in ws[1]:
        cell.font = Font(bold=True)
    ws.append([
        "Role Selection",
        "What is your role?",
        "multiple_choice",
        "Faculty, Student",
        "yes",
        "Faculty -> Faculty Details; Student -> Student Details",
    ])
    ws.append(["Faculty Details", "Department", "dropdown", "CSE, ECE, ME, Civil", "yes", ""])
    ws.append(["Student Details", "Enrollment Number", "short_answer", "", "yes", ""])
    ws.append(["Student Details", "Additional Feedback", "paragraph", "", "no", ""])
    for col in ws.columns:
        max_len = max(len(str(c.value or "")) for c in col)
        ws.column_dimensions[col[0].column_letter].width = min(max(max_len + 4, 14), 48)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    res = HttpResponse(
        buf.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    res["Content-Disposition"] = 'attachment; filename="livepoll_import_template.xlsx"'
    return res


@login_required
@require_POST
def form_import_excel_preview(request, pk):
    """Validates an uploaded .xlsx file, stores it in MEDIA_ROOT/imports/, and returns row-level preview."""
    form = _owned_form(request, pk)
    upload = request.FILES.get("file")
    if not upload:
        return JsonResponse({"status": "error", "message": "Please choose an Excel (.xlsx) file."}, status=400)
    if not upload.name.lower().endswith(".xlsx"):
        return JsonResponse({"status": "error", "message": "Only .xlsx Excel files are supported."}, status=400)
    if upload.size == 0:
        return JsonResponse({"status": "error", "message": "The uploaded Excel file is empty."}, status=400)
    if upload.size > MAX_IMPORT_EXCEL_BYTES:
        return JsonResponse({"status": "error", "message": "Excel file exceeds the 5 MB limit."}, status=400)

    imports_dir = Path(settings.MEDIA_ROOT) / "imports"
    imports_dir.mkdir(parents=True, exist_ok=True)
    stamp = timezone.now().strftime("%Y%m%d_%H%M%S")
    safe_name = get_valid_filename(Path(upload.name).name) or "import.xlsx"
    saved_path = imports_dir / f"form_{form.pk}_{stamp}_{secrets.token_hex(4)}_{safe_name}"
    with open(saved_path, "wb") as dst:
        for chunk in upload.chunks():
            dst.write(chunk)

    try:
        wb = openpyxl.load_workbook(saved_path, read_only=True, data_only=True)
    except Exception:
        return JsonResponse({"status": "error", "message": "Could not read Excel file. Please upload a valid .xlsx workbook."}, status=400)

    try:
        ws = wb.active
        raw_rows = list(ws.iter_rows(values_only=True))
    finally:
        wb.close()

    # Strip trailing completely empty rows
    while raw_rows and all(c is None or str(c).strip() == "" for c in raw_rows[-1]):
        raw_rows.pop()

    if not raw_rows:
        return JsonResponse({"status": "error", "message": "The Excel sheet is empty."}, status=400)

    header = [str(c or "").strip().lower() for c in raw_rows[0]]
    col_idx = {}
    for idx, name in enumerate(header):
        if name in ("section", "section title"):
            col_idx["section"] = idx
        elif name in ("question", "question title"):
            col_idx["question"] = idx
        elif name in ("type", "question type"):
            col_idx["type"] = idx
        elif name in ("options", "choices"):
            col_idx["options"] = idx
        elif name in ("required", "is required"):
            col_idx["required"] = idx
        elif name in ("go to section", "goto section", "branching"):
            col_idx["goto"] = idx

    if "question" not in col_idx or "type" not in col_idx:
        return JsonResponse({
            "status": "error",
            "message": "Missing required header columns. Expected: Section, Question, Type, Options, Required, Go To Section.",
        }, status=400)

    data_rows = raw_rows[1:]
    if not data_rows:
        return JsonResponse({"status": "error", "message": "The Excel file has headers but no question rows."}, status=400)
    if len(data_rows) > MAX_IMPORT_EXCEL_ROWS:
        return JsonResponse({
            "status": "error",
            "message": f"Too many rows ({len(data_rows)}). Maximum allowed per import is {MAX_IMPORT_EXCEL_ROWS}.",
        }, status=400)

    def _cell(row, key):
        i = col_idx.get(key)
        if i is None or i >= len(row):
            return ""
        return row[i]

    # Known section titles = existing form sections + section names introduced in the sheet
    valid_section_titles = {s.title.strip().lower() for s in form.sections.all() if s.title.strip()}
    for r in data_rows:
        sec_val = str(_cell(r, "section") or "").strip()
        if sec_val:
            valid_section_titles.add(sec_val.lower())

    preview_rows = []
    valid_rows = []
    for r_idx, row in enumerate(data_rows, start=2):
        if all(c is None or str(c).strip() == "" for c in row):
            continue
        sec_name = str(_cell(row, "section") or "").strip()
        q_title = str(_cell(row, "question") or "").strip()
        raw_type = str(_cell(row, "type") or "").strip().lower()
        q_type = EXCEL_TYPE_ALIASES.get(raw_type, "")
        options = _split_excel_options(_cell(row, "options"))
        req_val, req_ok = _parse_excel_required(_cell(row, "required"))
        raw_goto = str(_cell(row, "goto") or "").strip()

        errors = []
        if not q_title:
            errors.append("Empty question text.")
        if not q_type:
            errors.append(f"Unknown question type '{raw_type}'.")
        if q_type in EXCEL_CHOICE_TYPES and not options:
            errors.append(f"Options are required for '{q_type}'.")
        if not req_ok:
            errors.append("Required must be yes or no.")
        branch_map, branch_errs = _parse_excel_branching(raw_goto, options, q_type or raw_type, valid_section_titles)
        errors.extend(branch_errs)

        row_info = {
            "row_num": r_idx,
            "section": sec_name or "(Default section)",
            "section_raw": sec_name,
            "question": q_title,
            "type": q_type or raw_type,
            "options": options,
            "required": req_val,
            "go_to_section": raw_goto,
            "branch_map": branch_map,
            "errors": errors,
            "valid": len(errors) == 0,
        }
        preview_rows.append(row_info)
        if not errors:
            valid_rows.append(row_info)

    if not preview_rows:
        return JsonResponse({"status": "error", "message": "No non-empty question rows found in the file."}, status=400)

    token = secrets.token_urlsafe(16)
    request.session[f"excel_import_{form.pk}"] = {"token": token, "rows": valid_rows}
    return JsonResponse({
        "status": "ok",
        "token": token,
        "rows": preview_rows,
        "valid_count": len(valid_rows),
        "error_count": len(preview_rows) - len(valid_rows),
    })


@login_required
@require_POST
def form_import_excel_confirm(request, pk):
    """Saves previously validated Excel rows into the form in the exact row order."""
    form = _owned_form(request, pk)
    try:
        data = json.loads(request.body.decode("utf-8"))
    except Exception:
        data = request.POST
    token = (data.get("token") or "").strip()
    staged = request.session.get(f"excel_import_{form.pk}")
    if not staged or not token or staged.get("token") != token:
        return JsonResponse({"status": "error", "message": "Import session expired. Please upload the file again."}, status=400)

    valid_rows = staged.get("rows") or []
    if not valid_rows:
        return JsonResponse({"status": "error", "message": "No valid rows to import."}, status=400)

    with transaction.atomic():
        existing_secs = list(form.sections.order_by("order", "id"))
        sec_by_title = {s.title.strip().lower(): s for s in existing_secs if s.title.strip()}
        next_sec_order = (existing_secs[-1].order + 1) if existing_secs else 0
        default_sec = existing_secs[-1] if existing_secs else None

        # Pre-create any new sections referenced so branching targets resolve cleanly
        for r in valid_rows:
            sec_title = (r.get("section_raw") or "").strip()
            if sec_title and sec_title.lower() not in sec_by_title:
                sec = FormSection.objects.create(form=form, title=sec_title, order=next_sec_order)
                sec_by_title[sec_title.lower()] = sec
                next_sec_order += 1

        if default_sec is None:
            if existing_secs:
                default_sec = existing_secs[-1]
            elif sec_by_title:
                default_sec = next(iter(sec_by_title.values()))
            else:
                default_sec = FormSection.objects.create(form=form, title="Section 1", order=0)

        next_q_order = {}
        created_count = 0
        for r in valid_rows:
            sec_title = (r.get("section_raw") or "").strip()
            target_sec = sec_by_title.get(sec_title.lower()) if sec_title else default_sec
            if target_sec.pk not in next_q_order:
                last_q = target_sec.questions.order_by("-order").values_list("order", flat=True).first()
                next_q_order[target_sec.pk] = (last_q + 1) if last_q is not None else 0

            q_order = next_q_order[target_sec.pk]
            next_q_order[target_sec.pk] = q_order + 1

            q = FormQuestion.objects.create(
                form=form,
                section=target_sec,
                question_type=r["type"],
                title=r["question"],
                required=bool(r.get("required")),
                order=q_order,
            )
            branch_map = r.get("branch_map") or {}
            for o_idx, opt_text in enumerate(r.get("options") or []):
                target_title = branch_map.get(opt_text, "").strip().lower()
                goto_sec = sec_by_title.get(target_title) if target_title else None
                FormOption.objects.create(
                    question=q,
                    text=opt_text,
                    order=o_idx,
                    go_to_section=goto_sec,
                )
            created_count += 1

        form.save(update_fields=["updated_at"])

    request.session.pop(f"excel_import_{form.pk}", None)
    return JsonResponse({
        "status": "ok",
        "imported": created_count,
        "message": f"Imported {created_count} question{'s' if created_count != 1 else ''} from Excel.",
    })


# ==============================================================================
# 3. PUBLIC RESPONDENT VIEW & SUBMISSION
# ==============================================================================

def _respondent_pid(request):
    pid = request.session.get("respondent_pid")
    if not pid:
        pid = secrets.token_hex(16)
        request.session["respondent_pid"] = pid
    return pid


def _existing_response(request, form):
    """The response this browser or signed-in account already sent, if any."""
    done = FormResponse.objects.filter(form=form, is_complete=True)
    if request.user.is_authenticated:
        found = done.filter(user=request.user).first()
        if found:
            return found
    pid = request.session.get("respondent_pid")
    return done.filter(respondent_id=pid).first() if pid else None


def _edit_url(request, form, response_obj):
    if not (form.allow_response_editing and response_obj and response_obj.edit_token):
        return ""
    base = request.build_absolute_uri(reverse("public_form_view", args=[form.share_code]))
    return f"{base}?edit={response_obj.edit_token}"


def _prefill(response_obj):
    """Answers keyed by question id, used to pre-fill the form when a respondent edits."""
    out = {}
    if not response_obj:
        return out
    for ans in response_obj.answers.prefetch_related("selected_options"):
        grid = {}
        for row_id, cols in (ans.grid_data or {}).items():
            grid[str(row_id)] = [str(c) for c in (cols if isinstance(cols, list) else [cols])]
        out[ans.question_id] = {
            "text": ans.text_value,
            "selected": {o.pk for o in ans.selected_options.all()},
            "other": ans.other_text,
            "scale": ans.scale_value,
            "grid": grid,
            "file": ans.file.name.rsplit("/", 1)[-1] if ans.file else "",
        }
    return out


@xframe_options_exempt
def public_form_view(request, share_code):
    """Public respondent form with sections, branching and (optionally) editing a sent response."""
    form = get_object_or_404(Form, share_code=share_code)
    is_owner = request.user.is_authenticated and request.user == form.owner
    is_preview = is_owner and (bool(request.GET.get("preview")) or request.GET.get("mode") == "preview")

    edit_resp = None
    token = request.GET.get("edit", "").strip()
    if token and form.allow_response_editing:
        edit_resp = FormResponse.objects.filter(form=form, edit_token=token, is_complete=True).first()

    if not is_preview:
        if not form.is_accepting:
            return render(request, "polls/forms/closed.html", {"form": form})
        if form.limit_one_response and not edit_resp:
            existing = _existing_response(request, form)
            if existing:
                return render(request, "polls/forms/already_submitted.html", {
                    "form": form,
                    "edit_url": _edit_url(request, form, existing),
                })

    prefill = _prefill(edit_resp)
    sections_ctx = []
    for sec in form.sections.prefetch_related("questions__options", "questions__grid_rows", "questions__grid_columns"):
        questions = list(sec.questions.all())
        if form.shuffle_questions:
            random.shuffle(questions)
        items = []
        for q in questions:
            options = list(q.options.all())
            if q.shuffle_options:
                random.shuffle(options)
            answer = prefill.get(q.pk, {})
            grid_choice = answer.get("grid", {})
            items.append({
                "q": q,
                "kind": input_kind(q),
                "options": options,
                "answer": answer,
                "rows": [{"row": r, "chosen": grid_choice.get(str(r.pk), [])} for r in q.grid_rows.all()],
                "columns": list(q.grid_columns.all()),
                "scale_values": list(range(q.scale_min, q.scale_max + 1)),
                "accept": ",".join("." + x.strip().lower() for x in q.allowed_file_types.split(",") if x.strip()),
            })
        sections_ctx.append({"sec": sec, "questions": items})

    return render(request, "polls/forms/respondent.html", {
        "form": form,
        "sections_ctx": sections_ctx,
        "section_count": len(sections_ctx),
        "is_preview": is_preview,
        "edit_resp": edit_resp,
        "edit_token": token if edit_resp else "",
    })


def _posted(post, q, suffix=""):
    for name in (f"question_{q.pk}{suffix}", f"q_{q.pk}{suffix}"):
        if name in post:
            return post.get(name)
    return None


def _posted_list(post, q, suffix=""):
    return post.getlist(f"question_{q.pk}{suffix}") or post.getlist(f"q_{q.pk}{suffix}")


def section_path(sections, post):
    """The sections a respondent actually went through, worked out from their answers (not trusted from the browser)."""
    index_of = {s.pk: i for i, s in enumerate(sections)}
    path, seen, i = [], set(), 0
    while 0 <= i < len(sections) and i not in seen:
        seen.add(i)
        sec = sections[i]
        path.append(sec)
        target = None
        for q in sec.questions.all():
            if q.question_type in BRANCH_TYPES:
                picked = _posted(post, q)
                for opt in q.options.all():
                    if picked is not None and str(opt.pk) == str(picked) and opt.go_to_section_id in index_of:
                        target = index_of[opt.go_to_section_id]
        if target is not None:
            i = target
            continue
        if sec.after_section_action == "submit":
            break
        if sec.after_section_action == "goto" and sec.goto_section_id in index_of:
            i = index_of[sec.goto_section_id]
            continue
        i += 1
    return path


def _check_text(q, val):
    kind = input_kind(q)
    title = q.title or "this question"
    if kind == "email":
        try:
            validate_email(val)
        except ValidationError:
            raise ValueError(f"Enter a valid email address for '{title}'.")
    elif kind == "phone":
        if not valid_phone(val):
            raise ValueError(f"Enter a valid phone number for '{title}' (7 to 15 digits, may start with +).")
    elif kind == "number":
        try:
            float(val)
        except ValueError:
            raise ValueError(f"'{title}' needs a number.")
    elif kind == "url":
        try:
            URLValidator()(val)
        except ValidationError:
            raise ValueError(f"Enter a valid link (starting with http:// or https://) for '{title}'.")
    if q.min_length and len(val) < q.min_length:
        raise ValueError(f"'{title}' needs at least {q.min_length} characters.")
    limit = q.max_length or 10000
    if len(val) > limit:
        raise ValueError(f"'{title}' can be at most {limit} characters.")


def _save_answer(q, request, response_obj, form, old_files):
    """Validate and store one answer. Returns (points earned, points possible)."""
    post = request.POST
    t = q.question_type
    title = q.title or "this question"
    if t in CONTENT_TYPES:
        return 0.0, 0.0
    qr = QuestionResponse(response=response_obj, question=q)
    earned = possible = 0.0
    gradable = form.is_quiz and q.points > 0

    if t in TEXT_TYPES:
        val = (_posted(post, q) or "").strip()
        if q.required and not val:
            raise ValueError(f"'{title}' is required.")
        if val:
            _check_text(q, val)
        qr.text_value = val
        qr.save()

    elif t in ("date", "time"):
        val = (_posted(post, q) or "").strip()
        if q.required and not val:
            raise ValueError(f"'{title}' is required.")
        if val:
            formats = ("%Y-%m-%d",) if t == "date" else ("%H:%M", "%H:%M:%S")
            for fmt in formats:
                try:
                    datetime.strptime(val, fmt)
                    break
                except ValueError:
                    continue
            else:
                raise ValueError(f"Enter a valid {t} for '{title}'.")
        qr.text_value = val
        qr.save()

    elif t == "linear_scale":
        val = (_posted(post, q) or "").strip()
        if q.required and not val:
            raise ValueError(f"Choose a rating for '{title}'.")
        if val:
            try:
                num = int(val)
            except ValueError:
                raise ValueError(f"Choose a rating for '{title}'.")
            if not q.scale_min <= num <= q.scale_max:
                raise ValueError(f"The rating for '{title}' must be between {q.scale_min} and {q.scale_max}.")
            qr.scale_value = num
        qr.save()

    elif t in BRANCH_TYPES:
        picked = (_posted(post, q) or "").strip()
        other = (_posted(post, q, "_other") or "").strip()[:255]
        if gradable:
            possible = float(q.points)
        if picked in (OTHER_VALUE, "other") and q.has_other_option:
            if not other:
                raise ValueError(f"Please type your 'Other' answer for '{title}'.")
            qr.other_text = other
            qr.is_correct = False if gradable else None
            qr.save()
        elif picked:
            opt = next((o for o in q.options.all() if str(o.pk) == picked), None)
            if opt is None:
                raise ValueError(f"That choice is no longer available for '{title}'. Please reload the form.")
            if gradable:
                qr.is_correct = opt.is_correct
                qr.points_awarded = float(q.points) if opt.is_correct else 0.0
                earned = qr.points_awarded
            qr.save()
            qr.selected_options.add(opt)
        elif q.required:
            raise ValueError(f"Choose an answer for '{title}'.")
        else:
            qr.save()

    elif t == "checkboxes":
        picked = set(_posted_list(post, q))
        opts = [o for o in q.options.all() if str(o.pk) in picked]
        other = ""
        if q.has_other_option and (OTHER_VALUE in picked or "other" in picked):
            other = (_posted(post, q, "_other") or "").strip()[:255]
            if not other:
                raise ValueError(f"Please type your 'Other' answer for '{title}'.")
        count = len(opts) + (1 if other else 0)
        if q.required and count == 0:
            raise ValueError(f"Select at least one option for '{title}'.")
        if count and q.min_selections and count < q.min_selections:
            raise ValueError(f"Select at least {q.min_selections} options for '{title}'.")
        if q.max_selections and count > q.max_selections:
            raise ValueError(f"Select at most {q.max_selections} options for '{title}'.")
        qr.other_text = other
        if gradable:
            possible = float(q.points)
            correct = {o.pk for o in q.options.all() if o.is_correct}
            qr.is_correct = bool(correct) and correct == {o.pk for o in opts} and not other
            qr.points_awarded = float(q.points) if qr.is_correct else 0.0
            earned = qr.points_awarded
        qr.save()
        qr.selected_options.set(opts)

    elif t in GRID_TYPES:
        col_ids = {str(c.pk) for c in q.grid_columns.all()}
        rows = list(q.grid_rows.all())
        answers = {}
        for row in rows:
            names = (f"question_{q.pk}_row_{row.pk}", f"q_{q.pk}_row_{row.pk}")
            if t == "mc_grid":
                chosen = next((post.get(n) for n in names if post.get(n)), "")
                if chosen in col_ids:
                    answers[str(row.pk)] = chosen
            else:
                chosen = next((post.getlist(n) for n in names if post.getlist(n)), [])
                chosen = [c for c in chosen if c in col_ids]
                if chosen:
                    answers[str(row.pk)] = chosen
        if q.required and len(answers) < len(rows):
            raise ValueError(f"Answer every row for '{title}'.")
        qr.grid_data = answers
        qr.save()

    elif t == "file_upload":
        uploaded = request.FILES.get(f"question_{q.pk}") or request.FILES.get(f"q_{q.pk}")
        if uploaded:
            ext = uploaded.name.rsplit(".", 1)[-1].lower() if "." in uploaded.name else ""
            allowed = [x.strip().lower() for x in q.allowed_file_types.split(",") if x.strip()]
            if allowed and ext not in allowed:
                raise ValueError(f"File type .{ext or '?'} is not allowed for '{title}'. Allowed: {', '.join(allowed)}.")
            if uploaded.size > q.max_file_size_mb * 1024 * 1024:
                raise ValueError(f"The file for '{title}' is larger than {q.max_file_size_mb} MB.")
            qr.file = uploaded
        elif old_files.get(q.pk):
            qr.file = old_files[q.pk]
        elif q.required:
            raise ValueError(f"Upload a file for '{title}'.")
        qr.save()

    return earned, possible


@xframe_options_exempt
@require_POST
def public_form_submit(request, share_code):
    """Validates and stores a response (or updates one when editing), and grades quizzes."""
    form = get_object_or_404(Form, share_code=share_code)
    is_owner = request.user.is_authenticated and request.user == form.owner
    is_preview = is_owner and bool(request.POST.get("is_preview"))
    wants_json = _wants_json(request)

    def fail(message, status=400):
        if wants_json:
            return JsonResponse({"status": "error", "message": message}, status=status)
        messages.error(request, message)
        url = reverse("public_form_view", args=[share_code])
        if request.POST.get("edit_token"):
            url += f"?edit={request.POST.get('edit_token')}"
        elif is_preview:
            url += "?preview=1"
        return redirect(url)

    edit_resp = None
    token = request.POST.get("edit_token", "").strip()
    if token:
        if not form.allow_response_editing:
            return fail("Editing responses is turned off for this form.", 403)
        edit_resp = FormResponse.objects.filter(form=form, edit_token=token, is_complete=True).first()
        if edit_resp is None:
            return fail("This edit link is not valid any more.", 403)

    if not is_preview and not form.is_accepting:
        if wants_json:
            return JsonResponse({"status": "error", "message": form.closed_message}, status=403)
        return render(request, "polls/forms/closed.html", {"form": form}, status=403)

    respondent_id = _respondent_pid(request)

    email = request.POST.get("respondent_email", "").strip()
    if form.collect_emails:
        try:
            validate_email(email)
        except ValidationError:
            return fail("Enter a valid email address.")

    if form.limit_one_response and not edit_resp and not is_preview and _existing_response(request, form):
        return fail("You have already submitted this form.")

    # Spam protection: only a limited number of new responses per network address per 10 minutes.
    rate_key = None
    if not edit_resp and not is_preview:
        from .views import _request_ip
        rate_key = f"form-submit:{form.pk}:{hash_ip(_request_ip(request))}"
        if cache.get(rate_key, 0) >= settings.FORM_SUBMIT_MAX_PER_10MIN:
            return fail("Too many submissions from your network. Please wait a few minutes and try again.", 429)

    if form.max_responses and not edit_resp and not is_preview and form.response_count >= form.max_responses:
        return fail(form.closed_message, 403)

    try:
        completion_seconds = max(0, min(int(request.POST.get("completion_seconds", 0)), 86400))
    except (ValueError, TypeError):
        completion_seconds = 0

    sections = list(form.sections.prefetch_related("questions__options", "questions__grid_rows", "questions__grid_columns"))
    path = section_path(sections, request.POST)
    questions = [q for sec in path for q in sec.questions.all()]

    try:
        with transaction.atomic():
            old_files = {}
            if edit_resp:
                response_obj = edit_resp
                old_files = {a.question_id: a.file.name for a in response_obj.answers.all() if a.file}
                response_obj.answers.all().delete()
                response_obj.respondent_email = email or response_obj.respondent_email
                response_obj.edited_at = timezone.now()
            else:
                response_obj = FormResponse.objects.create(
                    form=form,
                    respondent_id=respondent_id,
                    user=request.user if request.user.is_authenticated else None,
                    respondent_email=email,
                    ip_hash=hash_ip(request.META.get("REMOTE_ADDR", "")),
                    completion_seconds=completion_seconds,
                    edit_token=secrets.token_urlsafe(18),
                    is_complete=True,
                    unique_key=(
                        (f"u{request.user.pk}" if request.user.is_authenticated else f"p{respondent_id}")
                        if form.limit_one_response and not is_preview else None
                    ),
                )

            earned_total = possible_total = 0.0
            for q in questions:
                earned, possible = _save_answer(q, request, response_obj, form, old_files)
                earned_total += earned
                possible_total += possible

            response_obj.score = earned_total if form.is_quiz else 0.0
            response_obj.total_possible_score = possible_total if form.is_quiz else 0.0
            response_obj.percentage = round(earned_total / possible_total * 100, 1) if form.is_quiz and possible_total else 0.0
            response_obj.save()

            if is_preview:
                transaction.set_rollback(True)
    except IntegrityError:
        # Two requests from the same person at once: the database allowed only one.
        return fail("You have already submitted this form.")
    except (ValueError, ValidationError) as err:
        message = err.messages[0] if isinstance(err, ValidationError) else str(err)
        return fail(message)

    if rate_key:
        cache.set(rate_key, cache.get(rate_key, 0) + 1, 600)

    if wants_json:
        return JsonResponse({"status": "ok", "edit_url": "" if is_preview else _edit_url(request, form, response_obj)})

    return render(request, "polls/forms/submitted.html", {
        "form": form,
        "response": response_obj,
        "is_preview": is_preview,
        "was_edit": edit_resp is not None,
        "confirmation_message": form.confirmation_message or "Your response has been recorded.",
        "show_score": form.is_quiz and form.release_scores_immediately and response_obj.total_possible_score > 0,
        "score": response_obj.score,
        "max_score": response_obj.total_possible_score,
        "percentage": response_obj.percentage,
        "edit_url": "" if is_preview else _edit_url(request, form, response_obj),
        "another_url": reverse("public_form_view", args=[form.share_code]) if form.show_submit_another and not form.limit_one_response else "",
    })


# ==============================================================================
# 4. RESPONSES, SUMMARY, EXPORTS & LIVE PRESENTER
# ==============================================================================

def answer_display(ans):
    """A readable answer: {"text": str} or {"list": [...]} or {"file_url": str}."""
    q = ans.question
    t = q.question_type
    if t in CHOICE_TYPES:
        items = [o.text for o in ans.selected_options.all()]
        if ans.other_text:
            items.append(f"Other: {ans.other_text}")
        return {"list": items}
    if t == "linear_scale":
        return {"text": "" if ans.scale_value is None else str(ans.scale_value)}
    if t in GRID_TYPES:
        cols = {str(c.pk): c.text for c in q.grid_columns.all()}
        items = []
        for row in q.grid_rows.all():
            val = (ans.grid_data or {}).get(str(row.pk))
            if val:
                vals = val if isinstance(val, list) else [val]
                items.append(f"{row.text}: {', '.join(cols.get(str(v), '?') for v in vals)}")
        return {"list": items}
    if t == "file_upload":
        return {"file_url": reverse("form_upload_download", args=[q.form_id, ans.pk]) if ans.file else ""}
    return {"text": ans.text_value}


def answer_plain(ans, sep="; "):
    shown = answer_display(ans)
    if "list" in shown:
        return sep.join(shown["list"])
    if "file_url" in shown:
        return shown["file_url"]
    return shown.get("text", "")


def build_summary(form, responses):
    """Per-question results for the Summary tab and the live presenter screen."""
    total = responses.count()
    summary = []
    for q in _ordered_questions(form).prefetch_related("options", "grid_rows", "grid_columns"):
        answers = QuestionResponse.objects.filter(question=q, response__in=responses)
        item = {"question": q, "total_answered": 0, "kind": "text"}
        t = q.question_type
        if t in CHOICE_TYPES:
            item["kind"] = "bars"
            answered = answers.filter(Q(selected_options__isnull=False) | ~Q(other_text="")).distinct().count()
            bars = []
            for opt in q.options.all():
                c = answers.filter(selected_options=opt).count()
                bars.append({"label": opt.text, "count": c, "pct": round(c / answered * 100) if answered else 0, "is_correct": opt.is_correct})
            other_count = answers.exclude(other_text="").count()
            if other_count or q.has_other_option:
                bars.append({"label": "Other", "count": other_count, "pct": round(other_count / answered * 100) if answered else 0, "is_correct": False})
            item.update(bars=bars, total_answered=answered)
        elif t == "linear_scale":
            item["kind"] = "scale"
            rated = answers.filter(scale_value__isnull=False)
            answered = rated.count()
            item["bars"] = []
            for n in range(q.scale_min, q.scale_max + 1):
                c = rated.filter(scale_value=n).count()
                item["bars"].append({"label": str(n), "count": c, "pct": round(c / answered * 100) if answered else 0})
            item["avg"] = round(rated.aggregate(a=Avg("scale_value"))["a"] or 0, 2)
            item["total_answered"] = answered
        elif t in GRID_TYPES:
            item["kind"] = "grid"
            cols = list(q.grid_columns.all())
            rows = []
            grid_answers = [a.grid_data or {} for a in answers]
            for row in q.grid_rows.all():
                counts = []
                for col in cols:
                    c = 0
                    for g in grid_answers:
                        v = g.get(str(row.pk))
                        vals = v if isinstance(v, list) else ([v] if v else [])
                        c += 1 if str(col.pk) in [str(x) for x in vals] else 0
                    counts.append(c)
                rows.append({"label": row.text, "counts": counts})
            item.update(columns=[c.text for c in cols], grid_rows=rows,
                        total_answered=sum(1 for g in grid_answers if g))
        elif t == "file_upload":
            item["kind"] = "files"
            files = [reverse("form_upload_download", args=[form.pk, a.pk]) for a in answers if a.file]
            item.update(files=files, total_answered=len(files))
        else:
            texts = list(answers.exclude(text_value="").order_by("-response__submitted_at").values_list("text_value", flat=True)[:50])
            item.update(texts=texts, total_answered=answers.exclude(text_value="").count())
        summary.append(item)
    return total, summary


def _parse_response_filters(request, form):
    """Parses optional date_from, date_to, and section_id filters for responses and exports."""
    raw_from = (request.GET.get("date_from") or "").strip()
    raw_to = (request.GET.get("date_to") or "").strip()
    raw_sec = (request.GET.get("section_id") or "").strip()
    date_from = parse_date(raw_from) if raw_from else None
    date_to = parse_date(raw_to) if raw_to else None
    sec = None
    if raw_sec:
        sec_pk = _as_pk(raw_sec)
        if sec_pk:
            sec = form.sections.filter(pk=sec_pk).first()
    return date_from, date_to, sec


@login_required
def form_responses_view(request, pk):
    """Responses dashboard: Summary, Question, Individual, exports, filters, and export history."""
    form = _owned_form(request, pk)
    date_from, date_to, filter_section = _parse_response_filters(request, form)
    responses = form.responses.filter(is_complete=True)
    if date_from:
        responses = responses.filter(submitted_at__date__gte=date_from)
    if date_to:
        responses = responses.filter(submitted_at__date__lte=date_to)

    total_count, summary = build_summary(form, responses)
    avg_seconds = responses.aggregate(Avg("completion_seconds"))["completion_seconds__avg"] or 0
    avg_score = responses.aggregate(Avg("score"))["score__avg"] or 0.0
    avg_pct = responses.aggregate(Avg("percentage"))["percentage__avg"] or 0.0

    ordered_qs = list(_ordered_questions(form))
    if filter_section:
        ordered_qs = [q for q in ordered_qs if q.section_id == filter_section.pk]
    order = {q.pk: i for i, q in enumerate(ordered_qs)}
    full = responses.prefetch_related(
        "answers__question__grid_rows", "answers__question__grid_columns", "answers__selected_options",
    )
    individual = []
    per_question = {q.pk: [] for q in ordered_qs}
    for resp in full:
        rows = []
        for ans in sorted(resp.answers.all(), key=lambda a: order.get(a.question_id, 10**6)):
            if ans.question_id not in order:
                continue
            shown = answer_display(ans)
            rows.append({"question": ans.question, "shown": shown})
            per_question[ans.question_id].append({"response": resp, "shown": shown})
        individual.append({"response": resp, "answers": rows, "edit_url": _edit_url(request, form, resp)})

    filtered_summary = [item for item in summary if item["question"].pk in order] if filter_section else summary
    by_question = [{"question": item["question"], "answers": per_question.get(item["question"].pk, [])} for item in filtered_summary]

    return render(request, "polls/forms/responses.html", {
        "form": form,
        "sections": form.sections.order_by("order", "id"),
        "date_from": date_from.isoformat() if date_from else "",
        "date_to": date_to.isoformat() if date_to else "",
        "filter_section_id": filter_section.pk if filter_section else "",
        "export_files": form.export_files.select_related("section")[:20],
        "total_count": total_count,
        "total_responses": total_count,
        "avg_minutes": round(avg_seconds / 60, 1),
        "avg_score": round(avg_score, 1),
        "avg_pct": round(avg_pct, 1),
        "questions_summary": filtered_summary,
        "by_question": by_question,
        "individual_responses": individual,
    })


@login_required
@require_POST
def form_delete_all_responses(request, pk):
    form = _owned_form(request, pk)
    count = form.responses.count()
    form.responses.all().delete()
    messages.success(request, f"Deleted all {count} responses.")
    return redirect("form_responses_view", pk=form.pk)


@login_required
@require_POST
def form_delete_single_response(request, pk, resp_id):
    form = _owned_form(request, pk)
    resp = get_object_or_404(FormResponse, pk=resp_id, form=form)
    resp.delete()
    if _wants_json(request):
        return JsonResponse({"status": "deleted", "message": "Response deleted."})
    messages.success(request, "Response deleted.")
    return redirect("form_responses_view", pk=form.pk)


def _export_rows(form, date_from=None, date_to=None, filter_section=None):
    questions = list(_ordered_questions(form))
    if filter_section:
        questions = [q for q in questions if q.section_id == filter_section.pk]
    headers = ["Submission ID", "Submitted", "Edited", "Respondent Email"]
    if form.is_quiz:
        headers.extend(["Score", "Total Points", "Percentage"])
    headers.extend(q.title for q in questions)
    yield headers
    responses = form.responses.filter(is_complete=True)
    if date_from:
        responses = responses.filter(submitted_at__date__gte=date_from)
    if date_to:
        responses = responses.filter(submitted_at__date__lte=date_to)
    responses = responses.prefetch_related(
        "answers__question__grid_rows", "answers__question__grid_columns", "answers__selected_options",
    )
    for resp in responses:
        row = [
            resp.id,
            timezone.localtime(resp.submitted_at).strftime("%Y-%m-%d %H:%M:%S"),
            timezone.localtime(resp.edited_at).strftime("%Y-%m-%d %H:%M:%S") if resp.edited_at else "",
            resp.respondent_email or "Anonymous",
        ]
        if form.is_quiz:
            row.extend([resp.score, resp.total_possible_score, f"{resp.percentage}%"])
        ans_map = {ans.question_id: ans for ans in resp.answers.all()}
        for q in questions:
            ans = ans_map.get(q.id)
            value = answer_plain(ans) if ans else ""
            if isinstance(value, str) and value[:1] in ("=", "+", "-", "@"):
                value = "'" + value  # stop spreadsheet formula injection
            row.append(value)
        yield row


@login_required
def form_export_csv(request, pk):
    """Exports filtered submissions to CSV."""
    form = _owned_form(request, pk)
    date_from, date_to, filter_section = _parse_response_filters(request, form)
    output = io.StringIO()
    writer = csv.writer(output)
    for row in _export_rows(form, date_from=date_from, date_to=date_to, filter_section=filter_section):
        writer.writerow(row)
    res = HttpResponse(output.getvalue(), content_type="text/csv")
    res["Content-Disposition"] = f'attachment; filename="form_{form.id}_responses.csv"'
    return res


def _safe_excel_val(value):
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@"):
        return "'" + value
    return value


MAX_EXPORTS_PER_FORM = 10


@login_required
def form_export_excel(request, pk):
    """Exports filtered responses + per-question summary to .xlsx, reuses identical recent export, saves to MEDIA_ROOT/exports/<form_id>/, and caps history."""
    form = _owned_form(request, pk)
    date_from, date_to, filter_section = _parse_response_filters(request, form)

    questions = list(_ordered_questions(form))
    if filter_section:
        questions = [q for q in questions if q.section_id == filter_section.pk]

    responses = form.responses.filter(is_complete=True)
    if date_from:
        responses = responses.filter(submitted_at__date__gte=date_from)
    if date_to:
        responses = responses.filter(submitted_at__date__lte=date_to)
    responses_list = list(responses.prefetch_related(
        "answers__question__grid_rows", "answers__question__grid_columns", "answers__selected_options",
    ))

    # Reuse existing identical export if form hasn't changed and response count matches
    media_root = Path(settings.MEDIA_ROOT).resolve()
    existing = form.export_files.filter(
        date_from=date_from,
        date_to=date_to,
        section=filter_section,
        row_count=len(responses_list),
        created_at__gte=form.updated_at,
    ).first()
    if existing:
        existing_path = (media_root / existing.file_path).resolve()
        if str(existing_path).startswith(str(media_root)) and existing_path.is_file():
            return HttpResponse(
                existing_path.read_bytes(),
                content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                headers={"Content-Disposition": f'attachment; filename="{existing.filename}"'},
            )

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Responses"

    headers = ["Timestamp", "Respondent"]
    if form.is_quiz:
        headers.extend(["Score", "Total Points", "Percentage"])
    headers.extend(q.title for q in questions)
    ws.append(headers)
    for cell in ws[1]:
        cell.font = Font(bold=True)

    for resp in responses_list:
        who = resp.respondent_email or (resp.user.get_full_name() or resp.user.username if resp.user_id else "") or "Anonymous"
        row = [
            timezone.localtime(resp.submitted_at).strftime("%Y-%m-%d %H:%M:%S"),
            _safe_excel_val(who),
        ]
        if form.is_quiz:
            row.extend([resp.score, resp.total_possible_score, f"{resp.percentage}%"])
        ans_map = {ans.question_id: ans for ans in resp.answers.all()}
        for q in questions:
            ans = ans_map.get(q.id)
            row.append(_safe_excel_val(answer_plain(ans, sep=", ") if ans else ""))
        ws.append(row)

    # Sheet 2: Summary (per-question counts per option)
    ws_sum = wb.create_sheet("Summary")
    ws_sum.append(["Question", "Type", "Option / Metric", "Count", "Percentage"])
    for cell in ws_sum[1]:
        cell.font = Font(bold=True)

    _, summary_items = build_summary(form, responses)
    q_ids = {q.pk for q in questions}
    for item in summary_items:
        q = item["question"]
        if q.pk not in q_ids:
            continue
        if item["kind"] in ("bars", "scale"):
            for b in item["bars"]:
                ws_sum.append([_safe_excel_val(q.title), q.get_question_type_display(), _safe_excel_val(b["label"]), b["count"], f"{b['pct']}%"])
        else:
            ws_sum.append([_safe_excel_val(q.title), q.get_question_type_display(), "Total Answered", item["total_answered"], ""])

    stamp = timezone.now().strftime("%Y%m%d_%H%M%S_%f")[:19]
    safe_title = re.sub(r"[^A-Za-z0-9_-]+", "_", (form.title or "form").strip()).strip("_")[:50] or "form"
    filename = f"{safe_title}_{form.share_code}_{stamp}.xlsx"
    rel_path = f"exports/{form.pk}/{filename}"
    abs_path = Path(settings.MEDIA_ROOT) / rel_path
    abs_path.parent.mkdir(parents=True, exist_ok=True)

    buf = io.BytesIO()
    wb.save(buf)
    payload = buf.getvalue()
    with open(abs_path, "wb") as f:
        f.write(payload)

    ExportFile.objects.create(
        form=form,
        created_by=request.user,
        filename=filename,
        file_path=rel_path,
        file_size=len(payload),
        row_count=len(responses_list),
        date_from=date_from,
        date_to=date_to,
        section=filter_section,
    )

    # Enforce retention limit: keep only the latest MAX_EXPORTS_PER_FORM files per form
    stale_exports = list(form.export_files.order_by("-created_at", "-id")[MAX_EXPORTS_PER_FORM:])
    for stale in stale_exports:
        stale_path = (media_root / stale.file_path).resolve()
        if str(stale_path).startswith(str(media_root)) and stale_path.is_file():
            try:
                stale_path.unlink()
            except OSError:
                pass
        stale.delete()

    res = HttpResponse(
        payload,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    res["Content-Disposition"] = f'attachment; filename="{filename}"'
    return res


@login_required
@require_POST
def form_export_delete(request, pk, export_id):
    """Deletes a saved ExportFile record and removes its .xlsx file from MEDIA_ROOT."""
    form = _owned_form(request, pk)
    exp = get_object_or_404(ExportFile, pk=export_id, form=form)
    media_root = Path(settings.MEDIA_ROOT).resolve()
    target = (media_root / exp.file_path).resolve()
    if str(target).startswith(str(media_root)) and target.is_file():
        try:
            target.unlink()
        except OSError:
            pass
    exp.delete()
    messages.success(request, f"Deleted export '{exp.filename}'.")
    return redirect(reverse("form_responses_view", args=[form.pk]) + "?tab=exports")


@login_required
def form_export_download(request, pk, export_id):
    """Downloads a previously generated ExportFile from MEDIA_ROOT/exports/<form_id>/."""
    form = _owned_form(request, pk)
    exp = get_object_or_404(ExportFile, pk=export_id, form=form)
    media_root = Path(settings.MEDIA_ROOT).resolve()
    target = (media_root / exp.file_path).resolve()
    if not str(target).startswith(str(media_root)) or not target.is_file():
        raise Http404
    return FileResponse(
        open(target, "rb"),
        as_attachment=True,
        filename=exp.filename,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@login_required
def form_upload_download(request, pk, answer_id):
    """A file a respondent uploaded. Only the form owner can download it."""
    form = _owned_form(request, pk)
    ans = get_object_or_404(QuestionResponse, pk=answer_id, response__form=form)
    if not ans.file:
        raise Http404
    try:
        handle = ans.file.open("rb")
    except (FileNotFoundError, OSError):
        raise Http404
    return FileResponse(handle, as_attachment=True, filename=os.path.basename(ans.file.name))


@login_required
def form_qr_code(request, pk):
    """SVG QR code for the public form link (owner only)."""
    form = _owned_form(request, pk)
    url = request.build_absolute_uri(reverse("public_form_view", args=[form.share_code]))
    image = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, border=1)
    buffer = io.BytesIO()
    image.save(buffer)
    res = HttpResponse(buffer.getvalue(), content_type="image/svg+xml")
    if request.GET.get("download") == "1":
        res["Content-Disposition"] = f'attachment; filename="form_{form.id}_qr.svg"'
    return res


@login_required
def form_present(request, pk):
    """Full-screen live view: QR code to join plus results that update while people respond."""
    form = _owned_form(request, pk)
    return render(request, "polls/forms/present.html", {
        "form": form,
        "public_url": request.build_absolute_uri(reverse("public_form_view", args=[form.share_code])),
    })


@login_required
def form_live_data(request, pk):
    """JSON feed for the live presenter screen."""
    form = _owned_form(request, pk)
    total, summary = build_summary(form, form.responses.filter(is_complete=True))
    questions = []
    for item in summary:
        q = item["question"]
        entry = {"id": q.pk, "title": q.title, "kind": item["kind"], "answered": item["total_answered"]}
        if item["kind"] in ("bars", "scale"):
            entry["bars"] = [{"label": b["label"], "count": b["count"], "pct": b["pct"]} for b in item["bars"]]
        if item["kind"] == "scale":
            entry["avg"] = item["avg"]
        if item["kind"] == "grid":
            entry["columns"] = item["columns"]
            entry["rows"] = item["grid_rows"]
        if item["kind"] == "text":
            entry["texts"] = item["texts"][:12]
        if item["kind"] == "files":
            entry["count"] = len(item["files"])
        questions.append(entry)
    return JsonResponse({
        "count": total,
        "accepting": form.is_accepting,
        "title": form.title,
        "questions": questions,
    })
