import csv
import io
import json
import logging
import secrets
from datetime import datetime

import qrcode
import qrcode.image.svg
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.files.storage import default_storage
from django.db import transaction
from django.db.models import Avg, Count, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.http import require_POST

from .form_models import (
    FORM_THEME_CHOICES,
    QUESTION_TYPE_CHOICES,
    Form,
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
# 1. FORMS DASHBOARD
# ==============================================================================

@login_required
def forms_dashboard(request):
    """Lists all forms owned by the user with search, sort, and status filters."""
    query = request.GET.get("q", "").strip()
    status_filter = request.GET.get("status", "all")
    sort_by = request.GET.get("sort", "updated")

    forms = Form.objects.filter(owner=request.user)

    if status_filter in ("published", "draft", "archived"):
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

    archived_count = Form.objects.filter(owner=request.user, status="archived").count()
    active_count = Form.objects.filter(owner=request.user).exclude(status="archived").count()

    context = {
        "forms": forms,
        "query": query,
        "status_filter": status_filter,
        "sort_by": sort_by,
        "archived_count": archived_count,
        "active_count": active_count,
    }
    return render(request, "polls/forms/dashboard.html", context)


@login_required
def form_create_blank(request):
    """Creates a new blank form and redirects to the Google Forms-style editor."""
    if request.method == "POST":
        title = request.POST.get("title", "").strip() or "Untitled form"
    else:
        title = "Untitled form"
    form = Form.objects.create(
        owner=request.user,
        title=title,
        status="published",
        theme_preset="classic_linen",
    )
    # Create default section 1
    section = FormSection.objects.create(
        form=form,
        title="",
        order=0,
    )
    # Create default first multiple-choice question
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
    """Creates a form pre-populated from one of the built-in professional templates."""
    template_type = request.POST.get("template", "feedback")
    
    templates = {
        "feedback": {
            "title": "Customer Feedback Survey",
            "desc": "We value your opinion. Please take a few moments to help us improve our service.",
            "theme": "amber_minimal",
            "questions": [
                {"type": "short_answer", "title": "What is your name?", "req": False},
                {"type": "linear_scale", "title": "How satisfied are you with our product?", "req": True, "min": 1, "max": 5, "min_lbl": "1 - Very Dissatisfied", "max_lbl": "5 - Extremely Satisfied"},
                {"type": "multiple_choice", "title": "How did you hear about us?", "req": True, "options": ["Social Media", "Friend or Colleague", "Search Engine", "Online Advertisement"]},
                {"type": "checkboxes", "title": "Which features do you use most frequently?", "req": False, "options": ["Real-time Polling", "Audience Q&A", "Live Word Clouds", "Analytics Reports"]},
                {"type": "paragraph", "title": "What can we do to make your experience even better?", "req": False},
            ],
        },
        "quiz": {
            "title": "General Knowledge Assessment Quiz",
            "desc": "Test your knowledge! Answer all questions. Scores are calculated automatically.",
            "theme": "navy_professional",
            "is_quiz": True,
            "questions": [
                {"type": "multiple_choice", "title": "Which protocol powers real-time bidirectional web communication?", "req": True, "pts": 10, "options": ["HTTP/1.1", "WebSocket", "FTP", "SMTP"], "correct": 1},
                {"type": "multiple_choice", "title": "In Python, which keyword defines an anonymous function?", "req": True, "pts": 10, "options": ["def", "lambda", "async", "func"], "correct": 1},
                {"type": "checkboxes", "title": "Which of the following are valid HTTP methods? (Select all that apply)", "req": True, "pts": 15, "options": ["GET", "POST", "FETCH", "DELETE"], "correct_multi": [0, 1, 3]},
                {"type": "linear_scale", "title": "Rate the difficulty of this assessment:", "req": False, "min": 1, "max": 5, "min_lbl": "1 - Too Easy", "max_lbl": "5 - Very Hard"},
            ],
        },
        "event_reg": {
            "title": "Event RSVP & Workshop Registration",
            "desc": "Please RSVP for the upcoming interactive session. We look forward to seeing you!",
            "theme": "teal_modern",
            "questions": [
                {"type": "short_answer", "title": "Full Name", "req": True},
                {"type": "short_answer", "title": "Email Address", "req": True, "val_type": "email"},
                {"type": "multiple_choice", "title": "Will you be attending in person or virtually?", "req": True, "options": ["In Person (Main Auditorium)", "Virtual Livestream", "Cannot Attend"]},
                {"type": "checkboxes", "title": "Dietary preferences (if attending in person):", "req": False, "options": ["None / Standard", "Vegetarian", "Vegan", "Gluten-Free"]},
                {"type": "date", "title": "Preferred arrival date:", "req": False},
            ],
        },
    }

    tpl = templates.get(template_type, templates["feedback"])
    form = Form.objects.create(
        owner=request.user,
        title=tpl["title"],
        description=tpl["desc"],
        theme_preset=tpl.get("theme", "classic_linen"),
        is_quiz=tpl.get("is_quiz", False),
        status="published",
    )
    sec = FormSection.objects.create(form=form, title="", order=0)

    for idx, q_data in enumerate(tpl["questions"]):
        q = FormQuestion.objects.create(
            form=form,
            section=sec,
            question_type=q_data["type"],
            title=q_data["title"],
            required=q_data.get("req", False),
            points=q_data.get("pts", 0),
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
            for opt_idx, opt_text in enumerate(q_data["options"]):
                is_corr = (opt_idx == correct_idx) or (opt_idx in correct_multi)
                FormOption.objects.create(
                    question=q,
                    text=opt_text,
                    order=opt_idx,
                    is_correct=is_corr,
                )

    messages.success(request, f"Template '{form.title}' created.")
    return redirect("form_editor", pk=form.pk)


@login_required
@require_POST
def form_duplicate(request, pk):
    """Duplicates a form along with its sections, questions, and options."""
    src = get_object_or_404(Form, pk=pk, owner=request.user)
    with transaction.atomic():
        dup = Form.objects.create(
            owner=request.user,
            title=f"Copy of {src.title}",
            description=src.description,
            status="draft",
            is_quiz=src.is_quiz,
            total_points=src.total_points,
            collect_emails=src.collect_emails,
            allow_anonymous=src.allow_anonymous,
            limit_one_response=src.limit_one_response,
            theme_preset=src.theme_preset,
            header_color=src.header_color,
            bg_color=src.bg_color,
            font_style=src.font_style,
        )
        sec_map = {}
        for sec in src.sections.all():
            new_sec = FormSection.objects.create(
                form=dup,
                title=sec.title,
                description=sec.description,
                order=sec.order,
                after_section_action=sec.after_section_action,
            )
            sec_map[sec.id] = new_sec

        for q in src.questions.all():
            new_q = FormQuestion.objects.create(
                form=dup,
                section=sec_map.get(q.section_id),
                question_type=q.question_type,
                title=q.title,
                description=q.description,
                required=q.required,
                order=q.order,
                min_length=q.min_length,
                max_length=q.max_length,
                min_selections=q.min_selections,
                max_selections=q.max_selections,
                scale_min=q.scale_min,
                scale_max=q.scale_max,
                scale_min_label=q.scale_min_label,
                scale_max_label=q.scale_max_label,
                points=q.points,
                correct_feedback=q.correct_feedback,
                incorrect_feedback=q.incorrect_feedback,
            )
            for opt in q.options.all():
                FormOption.objects.create(
                    question=new_q,
                    text=opt.text,
                    order=opt.order,
                    is_correct=opt.is_correct,
                )
            for row in q.grid_rows.all():
                FormGridRow.objects.create(question=new_q, text=row.text, order=row.order)
            for col in q.grid_columns.all():
                FormGridColumn.objects.create(question=new_q, text=col.text, order=col.order)

    messages.success(request, f"Form duplicated as '{dup.title}'.")
    return redirect("form_editor", pk=dup.pk)


@login_required
@require_POST
def form_rename(request, pk):
    form = get_object_or_404(Form, pk=pk, owner=request.user)
    title = request.POST.get("title", "").strip()
    if title:
        form.title = title[:255]
        form.save(update_fields=["title", "updated_at"])
        messages.success(request, "Form renamed successfully.")
    return redirect("forms_dashboard")


@login_required
@require_POST
def form_toggle_archive(request, pk):
    form = get_object_or_404(Form, pk=pk, owner=request.user)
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
    form = get_object_or_404(Form, pk=pk, owner=request.user)
    title = form.title
    form.delete()
    messages.success(request, f"Form '{title}' deleted permanently.")
    return redirect("forms_dashboard")


# ==============================================================================
# 2. GOOGLE FORMS-STYLE EDITOR & AUTOSAVE API
# ==============================================================================

@login_required
def form_editor(request, pk):
    """Renders the full Google Forms-style editor with questions, responses, settings, and themes."""
    form = get_object_or_404(Form, pk=pk, owner=request.user)
    
    # Ensure at least one section exists
    if not form.sections.exists():
        FormSection.objects.create(form=form, title="", order=0)

    # Fetch user's other forms for question import
    other_forms = Form.objects.filter(owner=request.user).exclude(pk=form.pk).only("id", "title")

    # Build clean JSON structure for the dynamic Google Forms editor engine
    sections_data = []
    for s in form.sections.prefetch_related(
        "questions__options", "questions__grid_rows", "questions__grid_columns"
    ).all():
        q_list = []
        for q in s.questions.all():
            q_list.append({
                "id": q.pk,
                "title": q.title,
                "description": q.description,
                "question_type": q.question_type,
                "is_required": q.required,
                "order": q.order,
                "scale_min": q.scale_min,
                "scale_max": q.scale_max,
                "scale_min_label": q.scale_min_label,
                "scale_max_label": q.scale_max_label,
                "quiz_points": q.points,
                "options": [
                    {
                        "id": opt.pk,
                        "text": opt.text,
                        "is_other": False,
                        "is_correct": opt.is_correct,
                        "order": opt.order,
                        "go_to_section": opt.go_to_section_id,
                    }
                    for opt in q.options.all()
                ],
                "rows": [{"id": r.pk, "text": r.text, "order": r.order} for r in q.grid_rows.all()],
                "columns": [{"id": c.pk, "text": c.text, "order": c.order} for c in q.grid_columns.all()],
            })
        sections_data.append({
            "id": s.pk,
            "title": s.title,
            "description": s.description,
            "order": s.order,
            "questions": q_list,
        })

    form_structure = {
        "pk": form.pk,
        "title": form.title,
        "description": form.description,
        "is_quiz": form.is_quiz,
        "theme": form.theme_preset,
        "status": form.status,
        "share_code": form.share_code,
        "is_published": (form.status == "published"),
        "sections": sections_data,
    }

    context = {
        "form": form,
        "sections": form.sections.prefetch_related(
            "questions__options",
            "questions__grid_rows",
            "questions__grid_columns",
        ).all(),
        "form_structure_json": json.dumps(form_structure),
        "other_forms": other_forms,
        "theme_choices": FORM_THEME_CHOICES,
        "question_type_choices": QUESTION_TYPE_CHOICES,
        "public_url": request.build_absolute_uri(f"/f/{form.share_code}/"),
    }
    return render(request, "polls/forms/editor.html", context)


@login_required
@require_POST
def form_autosave_api(request, pk):
    """Auto-saves the complete form structure (title, description, sections, questions, options, grids)."""
    form = get_object_or_404(Form, pk=pk, owner=request.user)
    try:
        data = json.loads(request.body.decode("utf-8"))
    except Exception as e:
        return JsonResponse({"status": "error", "message": f"Invalid JSON payload: {e}"}, status=400)

    with transaction.atomic():
        # Update core form metadata
        if "title" in data:
            form.title = data["title"].strip() or "Untitled form"
        if "description" in data:
            form.description = data["description"].strip()
        if "is_quiz" in data:
            form.is_quiz = bool(data["is_quiz"])
        if "status" in data and data["status"] in ("published", "draft", "archived"):
            form.status = data["status"]
        if "theme_preset" in data:
            form.theme_preset = data["theme_preset"]
        if "header_color" in data:
            form.header_color = data["header_color"]
        if "bg_color" in data:
            form.bg_color = data["bg_color"]
        if "font_style" in data:
            form.font_style = data["font_style"]
        if "accepting_responses" in data:
            form.accepting_responses = bool(data["accepting_responses"])

        # Sync sections and questions if provided
        sections_data = data.get("sections")
        if sections_data is not None:
            # Clear existing structure and rebuild cleanly
            form.sections.all().delete()
            sec_lookup = {}
            for s_idx, s_data in enumerate(sections_data):
                sec = FormSection.objects.create(
                    form=form,
                    title=s_data.get("title", f"Section {s_idx + 1}"),
                    description=s_data.get("description", ""),
                    order=s_idx,
                    after_section_action=s_data.get("after_section_action", "next"),
                )
                sec_lookup[s_data.get("temp_id", s_idx)] = sec

                for q_idx, q_data in enumerate(s_data.get("questions", [])):
                    q = FormQuestion.objects.create(
                        form=form,
                        section=sec,
                        question_type=q_data.get("type", "multiple_choice"),
                        title=q_data.get("title", "Untitled Question"),
                        description=q_data.get("description", ""),
                        image_url=q_data.get("image_url", ""),
                        required=bool(q_data.get("required", False)),
                        order=q_idx,
                        min_length=q_data.get("min_length"),
                        max_length=q_data.get("max_length"),
                        min_selections=q_data.get("min_selections"),
                        max_selections=q_data.get("max_selections"),
                        validation_type=q_data.get("validation_type", ""),
                        validation_value=q_data.get("validation_value", ""),
                        custom_error_message=q_data.get("custom_error_message", ""),
                        scale_min=q_data.get("scale_min", 1),
                        scale_max=q_data.get("scale_max", 5),
                        scale_min_label=q_data.get("scale_min_label", ""),
                        scale_max_label=q_data.get("scale_max_label", ""),
                        has_other_option=bool(q_data.get("has_other_option", False)),
                        allowed_file_types=q_data.get("allowed_file_types", "pdf,png,jpg,jpeg,doc,docx"),
                        max_file_size_mb=q_data.get("max_file_size_mb", 10),
                        points=q_data.get("points", 0),
                        correct_feedback=q_data.get("correct_feedback", ""),
                        incorrect_feedback=q_data.get("incorrect_feedback", ""),
                    )

                    # Options (Multiple Choice, Checkboxes, Dropdown)
                    for opt_idx, opt_data in enumerate(q_data.get("options", [])):
                        if isinstance(opt_data, str):
                            opt_text = opt_data
                            is_corr = False
                            branch_id = None
                        else:
                            opt_text = opt_data.get("text", "")
                            is_corr = bool(opt_data.get("is_correct", False))
                            branch_id = opt_data.get("go_to_section")

                        FormOption.objects.create(
                            question=q,
                            text=opt_text or f"Option {opt_idx + 1}",
                            order=opt_idx,
                            is_correct=is_corr,
                            go_to_section=sec_lookup.get(branch_id),
                        )

                    # Grid Rows & Columns
                    for r_idx, r_text in enumerate(q_data.get("grid_rows", [])):
                        FormGridRow.objects.create(question=q, text=r_text, order=r_idx)
                    for c_idx, c_text in enumerate(q_data.get("grid_columns", [])):
                        FormGridColumn.objects.create(question=q, text=c_text, order=c_idx)

        # Recalculate total points
        form.total_points = sum(q.points for q in form.questions.all())
        form.save()

    return JsonResponse({
        "status": "saved",
        "saved_at": timezone.now().strftime("%I:%M:%S %p"),
        "total_points": form.total_points,
    })


@login_required
@require_POST
def form_update_settings_api(request, pk):
    """Updates general, response, presentation, and quiz settings."""
    form = get_object_or_404(Form, pk=pk, owner=request.user)
    try:
        data = json.loads(request.body.decode("utf-8"))
    except Exception:
        data = request.POST

    form.collect_emails = bool(data.get("collect_emails", form.collect_emails))
    form.allow_anonymous = bool(data.get("allow_anonymous", form.allow_anonymous))
    form.limit_one_response = bool(data.get("limit_one_response", form.limit_one_response))
    form.allow_response_editing = bool(data.get("allow_response_editing", form.allow_response_editing))
    form.show_progress_bar = bool(data.get("show_progress_bar", form.show_progress_bar))
    form.shuffle_questions = bool(data.get("shuffle_questions", form.shuffle_questions))
    form.allow_view_summary = bool(data.get("allow_view_summary", form.allow_view_summary))
    form.is_quiz = bool(data.get("is_quiz", form.is_quiz))
    form.release_scores_immediately = bool(data.get("release_scores_immediately", form.release_scores_immediately))
    form.show_correct_answers = bool(data.get("show_correct_answers", form.show_correct_answers))
    form.show_point_values = bool(data.get("show_point_values", form.show_point_values))
    form.show_question_feedback = bool(data.get("show_question_feedback", form.show_question_feedback))

    if "status" in data and data["status"] in ("published", "draft", "archived"):
        form.status = data["status"]
        if form.status == "published":
            form.accepting_responses = True

    if "accepting_responses" in data:
        form.accepting_responses = bool(data["accepting_responses"])
    elif "is_accepting_responses" in data:
        form.accepting_responses = bool(data["is_accepting_responses"])

    if "max_responses" in data:
        try:
            form.max_responses = max(0, int(data["max_responses"]))
        except (ValueError, TypeError):
            pass

    if "confirmation_message" in data and data["confirmation_message"].strip():
        form.confirmation_message = data["confirmation_message"].strip()

    if "closed_message" in data and data["closed_message"].strip():
        form.closed_message = data["closed_message"].strip()

    form.save()
    return JsonResponse({
        "status": "ok",
        "form_status": form.status,
        "accepting_responses": form.accepting_responses,
        "message": f"Settings saved. Form status is now {form.status}."
    })


@login_required
def form_toggle_publish_api(request, pk):
    """AJAX endpoint to toggle published/draft status."""
    form = get_object_or_404(Form, pk=pk, owner=request.user)
    if request.method in ("POST", "GET"):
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
            "message": "Form published successfully! Anyone with the link can now submit responses." if form.status == "published" else "Form moved to Draft mode."
        })
    return JsonResponse({"status": "error", "message": "Method not allowed"}, status=405)


@login_required
@require_POST
def form_toggle_publish(request, pk):
    """Standard POST endpoint to toggle publish status from dashboard cards."""
    form = get_object_or_404(Form, pk=pk, owner=request.user)
    if form.status == "published":
        form.status = "draft"
        messages.info(request, f"Form '{form.title}' set to Draft mode.")
    else:
        form.status = "published"
        form.accepting_responses = True
        messages.success(request, f"Form '{form.title}' is now Published and accepting responses!")
    form.save(update_fields=["status", "accepting_responses", "updated_at"])
    next_url = request.POST.get("next") or request.META.get("HTTP_REFERER") or reverse("forms_dashboard")
    return redirect(next_url)


@login_required
@require_POST
def form_import_questions_api(request, pk):
    """Imports questions from another form into the current form."""
    target_form = get_object_or_404(Form, pk=pk, owner=request.user)
    source_id = request.POST.get("source_form_id")
    source_form = get_object_or_404(Form, pk=source_id, owner=request.user)

    sec = target_form.sections.first()
    if not sec:
        sec = FormSection.objects.create(form=target_form, title="", order=0)

    current_order = target_form.questions.count()
    imported_count = 0

    with transaction.atomic():
        for q in source_form.questions.all():
            new_q = FormQuestion.objects.create(
                form=target_form,
                section=sec,
                question_type=q.question_type,
                title=q.title,
                description=q.description,
                required=q.required,
                order=current_order + imported_count,
                scale_min=q.scale_min,
                scale_max=q.scale_max,
                scale_min_label=q.scale_min_label,
                scale_max_label=q.scale_max_label,
                points=q.points,
            )
            for opt in q.options.all():
                FormOption.objects.create(
                    question=new_q,
                    text=opt.text,
                    order=opt.order,
                    is_correct=opt.is_correct,
                )
            for r in q.grid_rows.all():
                FormGridRow.objects.create(question=new_q, text=r.text, order=r.order)
            for c in q.grid_columns.all():
                FormGridColumn.objects.create(question=new_q, text=c.text, order=c.order)
            imported_count += 1

    messages.success(request, f"Imported {imported_count} question(s) from '{source_form.title}'.")
    return redirect("form_editor", pk=target_form.pk)


# ==============================================================================
# 3. PUBLIC RESPONDENT VIEW & SUBMISSION
# ==============================================================================

@xframe_options_exempt
def public_form_view(request, share_code):
    """Publicly accessible responsive respondent form with sections and conditional branching."""
    form = get_object_or_404(Form, share_code=share_code)
    is_preview = (
        bool(request.GET.get("preview"))
        or (request.user.is_authenticated and request.user == form.owner and request.GET.get("mode") == "preview")
    )

    # Check availability (skip check if creator is in preview mode)
    if not is_preview:
        if not form.is_accepting:
            return render(request, "polls/forms/closed.html", {"form": form})

        # Check authenticated limit-one constraint
        if form.limit_one_response and request.user.is_authenticated:
            existing = FormResponse.objects.filter(form=form, user=request.user, is_complete=True).first()
            if existing and not form.allow_response_editing:
                return render(request, "polls/forms/already_submitted.html", {"form": form})

    sections = form.sections.prefetch_related(
        "questions__options",
        "questions__grid_rows",
        "questions__grid_columns",
    ).all()

    context = {
        "form": form,
        "sections": sections,
        "is_preview": is_preview,
    }
    return render(request, "polls/forms/respondent.html", context)


@xframe_options_exempt
@require_POST
def public_form_submit(request, share_code):
    """Processes respondent form submission, validates fields, grades quizzes, and stores answers."""
    form = get_object_or_404(Form, share_code=share_code)

    if not form.is_accepting and not request.POST.get("is_preview"):
        return JsonResponse({"status": "error", "message": form.closed_message}, status=403)

    # Respondent identity
    respondent_id = request.session.get("respondent_pid")
    if not respondent_id:
        respondent_id = secrets.token_hex(16)
        request.session["respondent_pid"] = respondent_id

    email = request.POST.get("respondent_email", "").strip()
    if form.collect_emails and not email:
        return JsonResponse({"status": "error", "message": "Email address is required."}, status=400)

    # Handle limit one response
    if form.limit_one_response and request.user.is_authenticated:
        if FormResponse.objects.filter(form=form, user=request.user, is_complete=True).exists():
            return JsonResponse({"status": "error", "message": "You have already submitted this form."}, status=400)

    client_ip = request.META.get("HTTP_X_FORWARDED_FOR", request.META.get("REMOTE_ADDR", ""))
    client_ip_hash = hash_ip(client_ip)

    try:
        completion_seconds = int(request.POST.get("completion_seconds", 0))
    except (ValueError, TypeError):
        completion_seconds = 0

    with transaction.atomic():
        response_obj = FormResponse.objects.create(
            form=form,
            respondent_id=respondent_id,
            user=request.user if request.user.is_authenticated else None,
            respondent_email=email,
            ip_hash=client_ip_hash,
            completion_seconds=completion_seconds,
            is_complete=True,
        )

        total_earned_score = 0.0
        total_possible_score = 0.0

        for q in form.questions.all():
            q_name = f"question_{q.id}"
            get_val = lambda suffix="": (
                request.POST.get(f"question_{q.id}{suffix}")
                if request.POST.get(f"question_{q.id}{suffix}") is not None
                else request.POST.get(f"q_{q.id}{suffix}")
            )
            get_list = lambda suffix="": (
                request.POST.getlist(f"question_{q.id}{suffix}")
                or request.POST.getlist(f"q_{q.id}{suffix}")
            )

            q_res = QuestionResponse(response=response_obj, question=q)

            if q.question_type == "short_answer" or q.question_type == "paragraph":
                raw = get_val() or ""
                val = raw.strip()
                if q.required and not val:
                    raise ValueError(f"Question '{q.title}' is required.")
                q_res.text_value = val
                q_res.save()

            elif q.question_type == "date":
                raw = get_val() or ""
                val = raw.strip()
                if q.required and not val:
                    raise ValueError(f"Question '{q.title}' is required.")
                q_res.text_value = val
                q_res.save()

            elif q.question_type == "time":
                raw = get_val() or ""
                val = raw.strip()
                if q.required and not val:
                    raise ValueError(f"Question '{q.title}' is required.")
                q_res.text_value = val
                q_res.save()

            elif q.question_type == "linear_scale":
                val = get_val()
                if q.required and not val:
                    raise ValueError(f"Rating for '{q.title}' is required.")
                if val:
                    q_res.scale_value = int(val)
                q_res.save()

            elif q.question_type in ("multiple_choice", "dropdown"):
                opt_id = get_val()
                other_raw = get_val("_other") or ""
                other_val = other_raw.strip()

                if opt_id == "other":
                    q_res.other_text = other_val
                    q_res.save()
                elif opt_id:
                    q_res.save()
                    opt = FormOption.objects.filter(id=opt_id, question=q).first()
                    if opt:
                        q_res.selected_options.add(opt)
                        if form.is_quiz and q.points > 0:
                            total_possible_score += q.points
                            if opt.is_correct:
                                q_res.points_awarded = q.points
                                q_res.is_correct = True
                                total_earned_score += q.points
                            else:
                                q_res.is_correct = False
                            q_res.save()
                elif q.required:
                    raise ValueError(f"Selection for '{q.title}' is required.")
                else:
                    q_res.save()

            elif q.question_type == "checkboxes":
                opt_ids = get_list()
                other_raw = get_val("_other") or ""
                other_val = other_raw.strip()

                if q.required and not opt_ids and not other_val:
                    raise ValueError(f"Please select at least one option for '{q.title}'.")

                q_res.other_text = other_val
                q_res.save()
                selected_opts = list(FormOption.objects.filter(id__in=opt_ids, question=q))
                q_res.selected_options.set(selected_opts)

                # Quiz grading for checkboxes
                if form.is_quiz and q.points > 0:
                    total_possible_score += q.points
                    correct_opts = set(FormOption.objects.filter(question=q, is_correct=True).values_list("id", flat=True))
                    chosen_ids = set(opt.id for opt in selected_opts)
                    if correct_opts and chosen_ids == correct_opts:
                        q_res.points_awarded = q.points
                        q_res.is_correct = True
                        total_earned_score += q.points
                    else:
                        q_res.is_correct = False
                    q_res.save()

            elif q.question_type in ("mc_grid", "checkbox_grid"):
                grid_answers = {}
                for row in q.grid_rows.all():
                    row_key = f"{q_name}_row_{row.id}"
                    if q.question_type == "mc_grid":
                        chosen_col = request.POST.get(row_key)
                        if chosen_col:
                            grid_answers[str(row.id)] = chosen_col
                    else:  # checkbox_grid
                        chosen_cols = request.POST.getlist(row_key)
                        if chosen_cols:
                            grid_answers[str(row.id)] = chosen_cols

                if q.required and len(grid_answers) < q.grid_rows.count():
                    raise ValueError(f"Please answer each row for '{q.title}'.")

                q_res.grid_data = grid_answers
                q_res.save()

            elif q.question_type == "file_upload":
                uploaded_file = request.FILES.get(q_name)
                if q.required and not uploaded_file:
                    raise ValueError(f"File upload is required for '{q.title}'.")
                if uploaded_file:
                    # Validate extension & size securely
                    ext = uploaded_file.name.split(".")[-1].lower()
                    allowed = [x.strip().lower() for x in q.allowed_file_types.split(",") if x.strip()]
                    if allowed and ext not in allowed:
                        raise ValueError(f"File format .{ext} is not allowed. Supported formats: {', '.join(allowed)}")
                    if uploaded_file.size > q.max_file_size_mb * 1024 * 1024:
                        raise ValueError(f"File exceeds maximum allowed size of {q.max_file_size_mb} MB.")
                    q_res.file = uploaded_file
                q_res.save()

        # Update quiz calculations
        if form.is_quiz:
            response_obj.score = total_earned_score
            response_obj.total_possible_score = total_possible_score
            if total_possible_score > 0:
                response_obj.percentage = round((total_earned_score / total_possible_score) * 100, 1)
            response_obj.save()

    return render(request, "polls/forms/submitted.html", {
        "form": form,
        "response": response_obj,
    })


# ==============================================================================
# 4. RESPONSES DASHBOARD & ANALYTICS
# ==============================================================================

@login_required
def form_responses_view(request, pk):
    """Comprehensive Google Forms-style response dashboard (Summary, Question, Individual, CSV/Excel/PDF)."""
    form = get_object_or_404(Form, pk=pk, owner=request.user)
    responses = form.responses.filter(is_complete=True).prefetch_related(
        "answers__question",
        "answers__selected_options",
    )

    total_count = responses.count()
    avg_seconds = responses.aggregate(Avg("completion_seconds"))["completion_seconds__avg"] or 0
    avg_score = responses.aggregate(Avg("score"))["score__avg"] or 0.0

    # Question-wise Summary Data
    questions_summary = []
    for q in form.questions.exclude(question_type__in=["section_header", "image_card", "text_card"]):
        total_ans = QuestionResponse.objects.filter(question=q, response__in=responses).count()
        q_item = {
            "question": q,
            "total_answers": total_ans,
            "total_answered": total_ans,
            "all_responses": list(QuestionResponse.objects.filter(question=q, response__in=responses).select_related("response")),
        }

        if q.question_type in ("multiple_choice", "checkboxes", "dropdown"):
            opts_data = []
            for opt in q.options.all():
                c = QuestionResponse.objects.filter(question=q, selected_options=opt).count()
                pct = round((c / total_count * 100), 1) if total_count > 0 else 0
                opts_data.append({"text": opt.text, "count": c, "pct": pct, "is_correct": opt.is_correct})
            other_count = QuestionResponse.objects.filter(question=q).exclude(other_text="").count()
            if other_count:
                opts_data.append({"text": "Other", "count": other_count, "pct": round((other_count / total_count * 100), 1) if total_count else 0, "is_correct": False})
            q_item["chart_type"] = "doughnut" if q.question_type != "checkboxes" else "bar"
            q_item["options_data"] = opts_data

        elif q.question_type == "linear_scale":
            scale_data = []
            for n in range(q.scale_min, q.scale_max + 1):
                c = QuestionResponse.objects.filter(question=q, scale_value=n).count()
                pct = round((c / total_count * 100), 1) if total_count > 0 else 0
                scale_data.append({"score": n, "count": c, "pct": pct})
            q_item["scale_data"] = scale_data
            q_item["avg_scale"] = round(QuestionResponse.objects.filter(question=q, scale_value__isnull=False).aggregate(Avg("scale_value"))["scale_value__avg"] or 0, 2)

        elif q.question_type in ("short_answer", "paragraph"):
            q_item["text_responses"] = list(QuestionResponse.objects.filter(question=q).exclude(text_value="").values_list("text_value", flat=True)[:50])

        questions_summary.append(q_item)

    # Individual respondents JSON for instant stepper
    individual_list = []
    for resp in responses:
        ans_dict = {}
        for ans in resp.answers.all():
            if ans.question.question_type in ("multiple_choice", "dropdown"):
                opts = [opt.text for opt in ans.selected_options.all()]
                if ans.other_text:
                    opts.append(f"Other: {ans.other_text}")
                ans_dict[ans.question_id] = ", ".join(opts) or "—"
            elif ans.question.question_type == "checkboxes":
                opts = [opt.text for opt in ans.selected_options.all()]
                if ans.other_text:
                    opts.append(f"Other: {ans.other_text}")
                ans_dict[ans.question_id] = opts
            elif ans.question.question_type == "linear_scale":
                ans_dict[ans.question_id] = ans.scale_value or "—"
            elif ans.question.question_type == "file_upload":
                ans_dict[ans.question_id] = ans.file.url if ans.file else "No file"
            else:
                ans_dict[ans.question_id] = ans.text_value or "—"

        individual_list.append({
            "id": resp.id,
            "respondent_id": resp.respondent_id[:8],
            "email": resp.respondent_email or "Anonymous",
            "submitted_at": resp.submitted_at.strftime("%b %d, %Y, %I:%M %p"),
            "score": resp.score if form.is_quiz else None,
            "percentage": resp.percentage if form.is_quiz else None,
            "answers": ans_dict,
        })

    context = {
        "form": form,
        "total_count": total_count,
        "total_responses": total_count,
        "avg_minutes": round(avg_seconds / 60, 1),
        "avg_score": round(avg_score, 1),
        "questions_summary": questions_summary,
        "questions_analysis": questions_summary,
        "individual_responses": [
            {"response": resp, "answers": resp.answers.all()} for resp in responses
        ],
        "individual_json": json.dumps(individual_list),
        "individual_count": len(individual_list),
    }
    return render(request, "polls/forms/responses.html", context)


@login_required
@require_POST
def form_delete_all_responses(request, pk):
    form = get_object_or_404(Form, pk=pk, owner=request.user)
    count = form.responses.count()
    form.responses.all().delete()
    messages.success(request, f"Cleared all {count} responses.")
    return redirect("form_responses_view", pk=form.pk)


@login_required
@require_POST
def form_delete_single_response(request, pk, resp_id):
    form = get_object_or_404(Form, pk=pk, owner=request.user)
    resp = get_object_or_404(FormResponse, pk=resp_id, form=form)
    resp.delete()
    return JsonResponse({"status": "deleted", "message": "Response deleted successfully."})


@login_required
def form_export_csv(request, pk):
    """Exports all form submissions to clean CSV."""
    form = get_object_or_404(Form, pk=pk, owner=request.user)
    responses = form.responses.filter(is_complete=True).prefetch_related("answers__question", "answers__selected_options")
    questions = form.questions.exclude(question_type__in=["section_header", "image_card", "text_card"]).order_by("order")

    output = io.StringIO()
    writer = csv.writer(output)

    # Header row
    headers = ["Submission ID", "Timestamp", "Respondent Email"]
    if form.is_quiz:
        headers.extend(["Score", "Total Points", "Percentage"])
    for q in questions:
        headers.append(f"Q: {q.title}")
    writer.writerow(headers)

    # Data rows
    for resp in responses:
        row = [resp.id, resp.submitted_at.strftime("%Y-%m-%d %H:%M:%S"), resp.respondent_email or "Anonymous"]
        if form.is_quiz:
            row.extend([resp.score, resp.total_possible_score, f"{resp.percentage}%"])

        ans_map = {ans.question_id: ans for ans in resp.answers.all()}
        for q in questions:
            ans = ans_map.get(q.id)
            if not ans:
                row.append("")
            elif q.question_type in ("multiple_choice", "dropdown", "checkboxes"):
                opts = [o.text for o in ans.selected_options.all()]
                if ans.other_text:
                    opts.append(f"Other: {ans.other_text}")
                row.append("; ".join(opts))
            elif q.question_type == "linear_scale":
                row.append(ans.scale_value or "")
            elif q.question_type == "file_upload":
                row.append(ans.file.url if ans.file else "")
            else:
                row.append(ans.text_value or "")
        writer.writerow(row)

    res = HttpResponse(output.getvalue(), content_type="text/csv")
    res["Content-Disposition"] = f'attachment; filename="form_{form.id}_responses.csv"'
    return res


def form_qr_code(request, pk):
    """Generates an SVG QR code for the public form link."""
    form = get_object_or_404(Form, pk=pk)
    url = request.build_absolute_uri(f"/f/{form.share_code}/")
    try:
        import qrcode
        import qrcode.image.svg
        image = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, border=1)
        buffer = io.BytesIO()
        image.save(buffer)
        res = HttpResponse(buffer.getvalue(), content_type="image/svg+xml")
    except Exception:
        # Fallback inline SVG
        res = HttpResponse(f'<svg xmlns="http://www.w3.org/2000/svg" width="120" height="120"><text x="10" y="60" font-size="12">QR Code</text></svg>', content_type="image/svg+xml")

    if request.GET.get("download") == "1":
        res["Content-Disposition"] = f'attachment; filename="form_{form.id}_qr.svg"'
    return res


@login_required
def form_export_excel(request, pk):
    """Exports all form submissions to Excel-compatible format."""
    form = get_object_or_404(Form, pk=pk, owner=request.user)
    responses = form.responses.filter(is_complete=True).prefetch_related("answers__question", "answers__selected_options")
    questions = form.questions.exclude(question_type__in=["section_header", "image_card", "text_card"]).order_by("order")

    output = io.StringIO()
    writer = csv.writer(output, delimiter="\t")
    headers = ["Submission ID", "Timestamp", "Respondent Email"]
    if form.is_quiz:
        headers.extend(["Score", "Total Points", "Percentage"])
    for q in questions:
        headers.append(f"Q: {q.title}")
    writer.writerow(headers)

    for resp in responses:
        row = [resp.id, resp.submitted_at.strftime("%Y-%m-%d %H:%M:%S"), resp.respondent_email or "Anonymous"]
        if form.is_quiz:
            row.extend([resp.score, resp.total_possible_score, f"{resp.percentage}%"])
        ans_map = {ans.question_id: ans for ans in resp.answers.all()}
        for q in questions:
            ans = ans_map.get(q.id)
            if not ans:
                row.append("")
            elif q.question_type in ("multiple_choice", "dropdown", "checkboxes"):
                opts = [o.text for o in ans.selected_options.all()]
                if ans.other_text:
                    opts.append(f"Other: {ans.other_text}")
                row.append("; ".join(opts))
            elif q.question_type == "linear_scale":
                row.append(ans.scale_value or "")
            elif q.question_type == "file_upload":
                row.append(ans.file.url if ans.file else "")
            else:
                row.append(ans.text_value or "")
        writer.writerow(row)

    res = HttpResponse(output.getvalue().encode("utf-16"), content_type="application/vnd.ms-excel; charset=utf-16")
    res["Content-Disposition"] = f'attachment; filename="form_{form.id}_responses.xls"'
    return res


def form_qr_code(request, pk):
    """Generates an SVG QR code for the public form respondent URL."""
    form = get_object_or_404(Form, pk=pk)
    from django.urls import reverse
    import qrcode
    import qrcode.image.svg
    url = request.build_absolute_uri(reverse("public_form_view", args=[form.share_code]))
    image = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, border=1)
    buffer = io.BytesIO()
    image.save(buffer)
    return HttpResponse(buffer.getvalue(), content_type="image/svg+xml")
