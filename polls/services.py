"""Synchronous helpers: build the data sent over WebSockets, save answers, create slides."""
import hashlib
import json
import re
from collections import Counter

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db import IntegrityError, transaction
from django.db.models import Count, F as models_F, Max, Sum
from django.utils import timezone

from . import ai
from .models import DEFAULT_THEME, Option, Participant, Presentation, Response, Slide, normalize_theme

MAX_TEXT_ENTRIES = 3        # answers per person on word cloud / open text slides
QUIZ_BASE_POINTS = 100
QUIZ_BONUS_POINTS = 100     # extra points for answering fast ...
QUIZ_BONUS_SECONDS = 30     # ... decreasing to zero over this many seconds


def group_name(presentation_id):
    return f"presentation_{presentation_id}"


def broadcast(presentation_id, payload):
    """Send a message to everyone connected to a presentation (usable from normal views)."""
    layer = get_channel_layer()
    async_to_sync(layer.group_send)(
        group_name(presentation_id), {"type": "push", "payload": payload}
    )


def client_ip(scope):
    """Best-effort client address from a WebSocket scope.

    Behind a proxy (Render, Railway...) set TRUST_PROXY_HEADERS=1 so the address added by
    the proxy (last X-Forwarded-For entry) is used instead of the proxy's own address.
    """
    if settings.TRUST_PROXY_HEADERS:
        for key, value in scope.get("headers", []):
            if key.decode("latin1").lower() == "x-forwarded-for":
                parts = [p.strip() for p in value.decode("latin1").split(",") if p.strip()]
                if parts:
                    return parts[-1]
    client = scope.get("client")
    return client[0] if client else ""


def hash_ip(ip):
    """Store only a salted hash of the address."""
    if not ip:
        return ""
    return hashlib.sha256((settings.SECRET_KEY + "|" + ip).encode()).hexdigest()


def over_ip_limit(slide, pid, ip_hash):
    """True if this network address already has `max_per_ip` other people answering."""
    limit = slide.presentation.max_per_ip
    if not limit or not ip_hash:
        return False
    others = (
        Response.objects.filter(slide=slide, ip_hash=ip_hash)
        .exclude(participant_id=pid)
        .values("participant_id")
        .distinct()
        .count()
    )
    return others >= limit


def reset_slide(slide):
    """Delete all answers of a slide (presenter action) and forget the cached AI summary."""
    Response.objects.filter(slide=slide).delete()
    slide.ai_summary = ""
    slide.ai_summary_count = 0
    slide.save(update_fields=["ai_summary", "ai_summary_count"])


def is_blocked(text):
    words = set(re.findall(r"[a-z0-9']+", text.lower()))
    return any(w in words for w in settings.BLOCKED_WORDS)


def current_slide(presentation):
    """Return (slide or None, total_slides, index)."""
    slides = list(presentation.slides.prefetch_related("options"))
    if not slides:
        return None, 0, 0
    index = min(max(presentation.current_index, 0), len(slides) - 1)
    return slides[index], len(slides), index


STYLE_SIZES = ("sm", "md", "lg", "xl")
STYLE_ALIGNS = ("left", "center", "right")
STYLE_VARIANTS = ("heading", "text", "image")


def clean_style(raw, keep_variant=""):
    """Only accept the formatting keys we know, with safe values. Returns a plain dict."""
    import re
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip() else {}
        except ValueError:
            raw = {}
    if not isinstance(raw, dict):
        raw = {}
    out = {}
    if raw.get("size") in STYLE_SIZES:
        out["size"] = raw["size"]
    if raw.get("align") in STYLE_ALIGNS:
        out["align"] = raw["align"]
    for flag in ("bold", "italic", "underline"):
        if raw.get(flag) is True:
            out[flag] = True
    color = raw.get("color")
    if isinstance(color, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        out["color"] = color.lower()
    # The variant is decided by the server when the slide is created and is never taken from posted data.
    if keep_variant in STYLE_VARIANTS:
        out["variant"] = keep_variant
    return out


def create_slide(presentation, *, slide_type, question, options=(), scale_min=1, scale_max=5,
                 min_label="", max_label="", image=None, image_url="", required=False, notes="", explanation="",
                 style=None):
    last = presentation.slides.aggregate(m=Max("order"))["m"]
    with transaction.atomic():
        slide = Slide.objects.create(
            presentation=presentation,
            type=slide_type,
            question=question,
            order=0 if last is None else last + 1,
            scale_min=scale_min,
            scale_max=scale_max,
            scale_min_label=min_label,
            scale_max_label=max_label,
            style=clean_style(style, keep_variant=(style or {}).get("variant", "") if isinstance(style, dict) else ""),
            image=image,
            image_url=image_url or "",
            required=bool(required),
            notes=(notes or "")[:2000],
            explanation=(explanation or "")[:1000],
        )
        Option.objects.bulk_create(
            [Option(slide=slide, text=t, order=i, is_correct=c) for i, (t, c) in enumerate(options)]
        )
    return slide


def update_slide(slide, *, question, options=(), scale_min=1, scale_max=5,
                 min_label="", max_label="", image=None, image_url="", required=None, notes=None, explanation=None):
    """Update an existing slide without losing historical responses if type is compatible."""
    with transaction.atomic():
        slide.question = question
        slide.scale_min = scale_min
        slide.scale_max = scale_max
        slide.scale_min_label = min_label
        slide.scale_max_label = max_label
        if required is not None:
            slide.required = bool(required)
        if notes is not None:
            slide.notes = notes[:2000]
        if explanation is not None:
            slide.explanation = explanation[:1000]
        if image is not None:
            slide.image = image
        if image_url is not None:
            slide.image_url = image_url
        slide.save()

        if slide.type in (Slide.POLL, Slide.QUIZ, Slide.RANKING, Slide.TRUEFALSE, Slide.CONTENT,
                          Slide.DROPDOWN, Slide.CHECKBOXES, Slide.POINTS100) and options:
            # Refresh options
            slide.options.all().delete()
            Option.objects.bulk_create(
                [Option(slide=slide, text=t, order=i, is_correct=c) for i, (t, c) in enumerate(options)]
            )
    return slide


def reorder_slides(presentation, slide_ids_order):
    """Reorder slides for a presentation based on a list of slide IDs."""
    with transaction.atomic():
        slides = {s.id: s for s in presentation.slides.all()}
        for order, sid in enumerate(slide_ids_order):
            if sid in slides:
                slides[sid].order = order
                slides[sid].save(update_fields=["order"])


def duplicate_presentation(presentation, user):
    """Clone an entire presentation with all its slides and options."""
    with transaction.atomic():
        new_p = Presentation.objects.create(
            owner=user,
            title=f"{presentation.title} (Copy)",
            theme=presentation.theme,
            max_per_ip=presentation.max_per_ip,
        )
        for slide in presentation.slides.prefetch_related("options").all():
            new_slide = Slide.objects.create(
                presentation=new_p,
                type=slide.type,
                question=slide.question,
                order=slide.order,
                scale_min=slide.scale_min,
                scale_max=slide.scale_max,
                scale_min_label=slide.scale_min_label,
                scale_max_label=slide.scale_max_label,
            )
            Option.objects.bulk_create(
                [Option(slide=new_slide, text=o.text, order=o.order, is_correct=o.is_correct) for o in slide.options.all()]
            )
    return new_p


# --------------------------------------------------------------- templates
TEMPLATES = [
    {
        "id": "team-retro",
        "title": "Team Retrospective & Pulse",
        "description": "Gather honest feedback on what went well, rate the sprint, and discover improvement areas.",
        "category": "Teamwork",
        "theme": "ocean",
        "slides": [
            {
                "slide_type": Slide.SCALE,
                "question": "How satisfied are you with our latest sprint / project cycle?",
                "scale_min": 1,
                "scale_max": 5,
                "min_label": "Very dissatisfied",
                "max_label": "Extremely satisfied",
            },
            {
                "slide_type": Slide.WORDCLOUD,
                "question": "What is one word that describes our team momentum right now?",
            },
            {
                "slide_type": Slide.POLL,
                "question": "Which area should we prioritize next?",
                "options": [
                    ("Technical debt & refactoring", False),
                    ("New product features", False),
                    ("Process & communication", False),
                    ("Documentation & tooling", False),
                ],
            },
            {
                "slide_type": Slide.TEXT,
                "question": "What is one change that would make your day-to-day work easier?",
            },
        ],
    },
    {
        "id": "executive-retro",
        "title": "Executive Retrospective & Keynote",
        "description": "High-impact dark executive presentation theme with brilliant gold accents, trophy badges, and ratings.",
        "category": "Leadership",
        "theme": "midnight_gold",
        "slides": [
            {
                "slide_type": Slide.POLL,
                "question": "Which part of the sprint went best?",
                "options": [
                    ("Planning & Alignment", False),
                    ("Development & Execution", True),
                    ("Collaboration & Communication", False),
                    ("Testing & Quality", False),
                ],
            },
            {
                "slide_type": Slide.SCALE,
                "question": "How would you rate the overall sprint experience?",
                "scale_min": 1,
                "scale_max": 5,
                "min_label": "Needs Improvement",
                "max_label": "Outstanding",
            },
            {
                "slide_type": Slide.WORDCLOUD,
                "question": "In one word, how would you describe this sprint?",
            },
        ],
    },
    {
        "id": "geometric-deck",
        "title": "Corporate Deck & Sprint Review",
        "description": "Clean corporate presentation deck with angular navy and safety gold cuts, quote slide, and charts.",
        "category": "Business",
        "theme": "geometric_navy",
        "slides": [
            {
                "slide_type": Slide.CONTENT,
                "question": "Great ideas happen when everyone gets a voice.",
            },
            {
                "slide_type": Slide.POLL,
                "question": "Which objective contributed most to our quarterly goals?",
                "options": [
                    ("Client Onboarding Speed", False),
                    ("Platform Reliability", True),
                    ("User Experience Redesign", False),
                    ("Cost Optimization", False),
                ],
            },
            {
                "slide_type": Slide.SCALE,
                "question": "Overall team satisfaction with project delivery:",
                "scale_min": 1,
                "scale_max": 5,
                "min_label": "Low",
                "max_label": "High",
            },
        ],
    },
    {
        "id": "cyber-sprint",
        "title": "Cyber Tech Sprint & Product Demo",
        "description": "Deep space tech aesthetic with electric cyan waves, rocket badges, and glowing charts.",
        "category": "Engineering",
        "theme": "electric_blue",
        "slides": [
            {
                "slide_type": Slide.POLL,
                "question": "Which area should we prioritize in the next sprint?",
                "options": [
                    ("Feature Improvements", False),
                    ("Bug Fixes", False),
                    ("Performance & Latency", True),
                    ("User Experience", False),
                ],
            },
            {
                "slide_type": Slide.SCALE,
                "question": "How satisfied are you with our latest engineering deployment?",
                "scale_min": 1,
                "scale_max": 5,
                "min_label": "Very Dissatisfied",
                "max_label": "Very Satisfied",
            },
            {
                "slide_type": Slide.WORDCLOUD,
                "question": "What tech stack enhancement excites you most?",
            },
        ],
    },
    {
        "id": "growth-retro",
        "title": "Sustainable Growth & Nature Review",
        "description": "Eco-inspired growth theme in ivory, forest pine, and fresh emerald green with target graphics.",
        "category": "Strategy",
        "theme": "emerald_growth",
        "slides": [
            {
                "slide_type": Slide.SCALE,
                "question": "How satisfied are you with our latest sprint / project cycle?",
                "scale_min": 1,
                "scale_max": 5,
                "min_label": "Very Dissatisfied",
                "max_label": "Extremely Satisfied",
            },
            {
                "slide_type": Slide.POLL,
                "question": "What is our strongest growth driver this quarter?",
                "options": [
                    ("Product Innovation", True),
                    ("Community Engagement", False),
                    ("Enterprise Partnerships", False),
                    ("Operational Efficiency", False),
                ],
            },
            {
                "slide_type": Slide.WORDCLOUD,
                "question": "Describe our growth trajectory in one word:",
            },
        ],
    },
    {
        "id": "creative-retro",
        "title": "Creative Vision & Mountain Review",
        "description": "Twilight plum and royal lavender aesthetic with mountain silhouettes and purple completion gauges.",
        "category": "Design & Vision",
        "theme": "royal_violet",
        "slides": [
            {
                "slide_type": Slide.SCALE,
                "question": "How satisfied are you with our latest sprint / project cycle?",
                "scale_min": 1,
                "scale_max": 5,
                "min_label": "Very Dissatisfied",
                "max_label": "Very Satisfied",
            },
            {
                "slide_type": Slide.POLL,
                "question": "Which creative deliverable had the biggest impact?",
                "options": [
                    ("Design System Update", False),
                    ("Keynote Presentation", True),
                    ("Interactive Prototype", False),
                    ("User Research Insights", False),
                ],
            },
            {
                "slide_type": Slide.WORDCLOUD,
                "question": "What word encapsulates our creative energy?",
            },
        ],
    },
    {
        "id": "culture-pulse",
        "title": "Team Culture & Sentiment Pulse",
        "description": "Warm peach and coral sunrise theme with sentiment emoji scales and team collaboration graphics.",
        "category": "People & Culture",
        "theme": "coral_sunset",
        "slides": [
            {
                "slide_type": Slide.SCALE,
                "question": "How satisfied are you with this sprint?",
                "scale_min": 1,
                "scale_max": 5,
                "min_label": "Very Dissatisfied",
                "max_label": "Very Satisfied",
            },
            {
                "slide_type": Slide.WORDCLOUD,
                "question": "Share one word describing team spirit today:",
            },
            {
                "slide_type": Slide.TEXT,
                "question": "Who went above and beyond this week? Give them a shout-out!",
            },
        ],
    },
    {
        "id": "summit-retro",
        "title": "Mountain Summit & Project Review",
        "description": "Mint breeze and deep ocean spruce theme with climbing silhouettes and progress indicators.",
        "category": "Milestones",
        "theme": "teal_mint",
        "slides": [
            {
                "slide_type": Slide.SCALE,
                "question": "How satisfied are you with our current project progress?",
                "scale_min": 1,
                "scale_max": 5,
                "min_label": "Very Dissatisfied",
                "max_label": "Very Satisfied",
            },
            {
                "slide_type": Slide.POLL,
                "question": "Are we on track for project completion?",
                "options": [
                    ("Ahead of schedule", False),
                    ("On track for milestone", True),
                    ("Minor blockers to clear", False),
                    ("Needs replanning", False),
                ],
            },
            {
                "slide_type": Slide.WORDCLOUD,
                "question": "What is our primary focus reaching the summit?",
            },
        ],
    },
    {
        "id": "trivia-quiz",
        "title": "Interactive Trivia Challenge",
        "description": "Engage your audience with a competitive quiz featuring speed bonuses and a live podium.",
        "category": "Education & Fun",
        "theme": "sunset",
        "slides": [
            {
                "slide_type": Slide.QUIZ,
                "question": "Which planet is known as the Red Planet?",
                "options": [("Mars", True), ("Venus", False), ("Jupiter", False), ("Mercury", False)],
            },
            {
                "slide_type": Slide.QUIZ,
                "question": "What is the powerhouse of the cell?",
                "options": [("Nucleus", False), ("Ribosome", False), ("Mitochondria", True), ("Endoplasmic reticulum", False)],
            },
            {
                "slide_type": Slide.QUIZ,
                "question": "Which programming language was created by Guido van Rossum?",
                "options": [("Python", True), ("Ruby", False), ("JavaScript", False), ("Rust", False)],
            },
            {
                "slide_type": Slide.QUIZ,
                "question": "What year was the World Wide Web introduced to the public?",
                "options": [("1989", False), ("1991", True), ("1995", False), ("2001", False)],
            },
        ],
    },
    {
        "id": "town-hall",
        "title": "All-Hands / Town Hall Meeting",
        "description": "Open questions, sentiment checks, and real-time pulse polling for company meetings.",
        "category": "Company",
        "theme": "ocean",
        "slides": [
            {
                "slide_type": Slide.POLL,
                "question": "Where are you joining from today?",
                "options": [("HQ / Office", False), ("Home / Remote", False), ("Traveling / Mobile", False)],
            },
            {
                "slide_type": Slide.SCALE,
                "question": "How clear are you on our company goals for this quarter?",
                "scale_min": 1,
                "scale_max": 5,
                "min_label": "Not clear at all",
                "max_label": "Crystal clear",
            },
            {
                "slide_type": Slide.TEXT,
                "question": "What questions or topics do you want leadership to address today?",
            },
            {
                "slide_type": Slide.WORDCLOUD,
                "question": "Share a shout-out or appreciation for a team member!",
            },
        ],
    },
    {
        "id": "workshop-icebreaker",
        "title": "Workshop Icebreaker & Feedback",
        "description": "Warm up the room, check audience expectations, and collect end-of-session takeaways.",
        "category": "Workshops",
        "theme": "emerald",
        "slides": [
            {
                "slide_type": Slide.WORDCLOUD,
                "question": "What do you hope to learn or take away from this session?",
            },
            {
                "slide_type": Slide.POLL,
                "question": "How much experience do you have with today's topic?",
                "options": [
                    ("Complete beginner", False),
                    ("Some basic knowledge", False),
                    ("Intermediate / Regular user", False),
                    ("Advanced / Expert", False),
                ],
            },
            {
                "slide_type": Slide.SCALE,
                "question": "Rate the pacing and clarity of today's workshop:",
                "scale_min": 1,
                "scale_max": 5,
                "min_label": "Needs improvement",
                "max_label": "Perfect pace",
            },
        ],
    },
    {
        "id": "executive-townhall",
        "title": "Executive Town Hall & Live Q&A",
        "description": "Welcome keynote, sentiment check, open audience Q&A with upvoting, and prioritization.",
        "category": "Company & Leadership",
        "theme": "ocean",
        "slides": [
            {
                "slide_type": Slide.CONTENT,
                "question": "Welcome to our Annual All-Hands & Strategy Briefing",
                "options": [
                    ("Key highlights from our previous quarter", False),
                    ("Strategic pillars for the upcoming milestones", False),
                    ("Live interactive Q&A and prioritization", False),
                ],
            },
            {
                "slide_type": Slide.POLL,
                "question": "Which of our key initiatives excites you the most?",
                "options": [
                    ("Customer experience & speed", False),
                    ("Global scalability & uptime", False),
                    ("Developer productivity & tooling", False),
                    ("Innovation & new products", False),
                ],
            },
            {
                "slide_type": Slide.QA,
                "question": "Executive AMA: Ask questions or upvote topics you want answered live!",
            },
            {
                "slide_type": Slide.SCALE,
                "question": "How optimistic do you feel about our team's mission and future?",
                "scale_min": 1,
                "scale_max": 5,
                "min_label": "Uncertain",
                "max_label": "Extremely motivated",
            },
        ],
    },
    {
        "id": "product-strategy",
        "title": "Product Roadmap & Feature Prioritization",
        "description": "Feature ranking, true/false consensus checks, and rapid user feedback.",
        "category": "Product & Design",
        "theme": "ocean",
        "slides": [
            {
                "slide_type": Slide.CONTENT,
                "question": "Product Vision: Designing the Future of Audience Engagement",
                "options": [
                    ("User interview insights and telemetry findings", False),
                    ("Feature candidates for upcoming release", False),
                ],
            },
            {
                "slide_type": Slide.RANKING,
                "question": "Rank these prospective features in order of user value:",
                "options": [
                    ("Real-time collaborative editing", False),
                    ("Custom branded themes & CSS", False),
                    ("Executive PDF & printable analytics", False),
                    ("Granular participant moderation", False),
                ],
            },
            {
                "slide_type": Slide.TRUEFALSE,
                "question": "Should we make participant nicknames mandatory for all sessions?",
                "options": [("True", False), ("False", False)],
            },
            {
                "slide_type": Slide.WORDCLOUD,
                "question": "One word to summarize your top requirement for this release:",
            },
        ],
    },
]


def get_templates():
    return TEMPLATES


def create_from_template(user, template_id):
    tmpl = next((t for t in TEMPLATES if t["id"] == template_id), None)
    if not tmpl:
        raise ValueError(f"Unknown template: {template_id}")
    with transaction.atomic():
        p = Presentation.objects.create(
            owner=user,
            title=tmpl["title"],
            theme=normalize_theme(tmpl.get("theme")),
        )
        for s in tmpl["slides"]:
            create_slide(
                p,
                slide_type=s["slide_type"],
                question=s["question"],
                options=s.get("options", ()),
                scale_min=s.get("scale_min", 1),
                scale_max=s.get("scale_max", 5),
                min_label=s.get("min_label", ""),
                max_label=s.get("max_label", ""),
            )
    return p


# ------------------------------------------------------------------ results
def results_data(slide):
    visible = Response.objects.filter(slide=slide, is_hidden=False)

    if slide.type in (Slide.POLL, Slide.QUIZ, Slide.TRUEFALSE):
        counts = {str(o.id): 0 for o in slide.options.all()}  # string keys: JSON + msgpack safe
        for row in visible.filter(option__isnull=False).values("option_id").annotate(n=Count("id")):
            counts[str(row["option_id"])] = row["n"]
        return {"kind": "options", "counts": counts, "total": sum(counts.values())}

    if slide.type == Slide.RANKING:
        # Borda count ranking points
        options = list(slide.options.all())
        scores = {str(o.id): 0 for o in options}
        rank_responses = visible.filter(text__startswith="rank:")
        for r in rank_responses:
            order = [x.strip() for x in r.text.removeprefix("rank:").split(",") if x.strip()]
            n = len(order)
            for idx, opt_id in enumerate(order):
                if opt_id in scores:
                    scores[opt_id] += (n - idx)
        return {"kind": "ranking", "scores": scores, "total": rank_responses.count()}

    if slide.type == Slide.POINTS100:
        options = list(slide.options.all())
        totals = {str(o.id): 0 for o in options}
        rows = list(visible.filter(text__startswith="alloc:"))
        for r in rows:
            for opt_id, pts in parse_allocation(r.text).items():
                if opt_id in totals:
                    totals[opt_id] += pts
        n = len(rows)
        averages = {k: (round(v / n, 1) if n else 0) for k, v in totals.items()}
        return {"kind": "allocation", "averages": averages, "totals": totals, "total": n}

    if slide.type == Slide.QA:
        # Audience Q&A with upvoting and moderation
        hidden = Response.objects.filter(slide=slide, is_hidden=True, text__startswith="qa:").count()
        questions_qs = list(visible.filter(text__startswith="qa:").order_by("-id")[:100])
        upvotes_qs = Response.objects.filter(slide=slide, text__startswith="upvote:")
        upvote_counts = Counter(upvotes_qs.values_list("text", flat=True))

        qa_list = []
        for q in questions_qs:
            upvote_key = f"upvote:{q.id}"
            qa_list.append({
                "id": q.id,
                "text": q.text.removeprefix("qa:"),
                "upvotes": upvote_counts.get(upvote_key, 0),
                "answered": bool(q.group == "answered"),
                "pid": q.participant_id,
            })
        qa_list.sort(key=lambda x: (x["upvotes"], -x["id"]), reverse=True)
        return {"kind": "qa", "questions": qa_list, "total": len(qa_list), "hidden": hidden}

    if slide.type == Slide.CONTENT:
        return {
            "kind": "content",
            "total": 0,
            "bullets": [o.text for o in slide.options.all()],
        }

    if slide.type == Slide.PIN:
        texts = visible.filter(text__startswith="pin:")
        pins = []
        for t in texts.values_list("text", flat=True):
            try:
                coords = t.removeprefix("pin:").split(",")
                pins.append({"x": float(coords[0]), "y": float(coords[1])})
            except (ValueError, IndexError):
                pass
        return {
            "kind": "pins",
            "pins": pins,
            "total": len(pins),
            "image_url": slide.effective_image_url,
        }

    if slide.type == Slide.SCALE:
        counts = {str(v): 0 for v in range(slide.scale_min, slide.scale_max + 1)}
        total = weighted = 0
        for row in visible.values("value").annotate(n=Count("id")):
            key = str(row["value"])
            if key in counts:
                counts[key] = row["n"]
                total += row["n"]
                weighted += row["value"] * row["n"]
        average = round(weighted / total, 2) if total else None
        return {"kind": "scale", "counts": counts, "total": total, "average": average}

    hidden = Response.objects.filter(slide=slide, is_hidden=True).count()

    if slide.type == Slide.WORDCLOUD:
        counter, display = Counter(), {}
        for text, group in visible.values_list("text", "group"):
            label = group or text
            key = label.lower()
            counter[key] += 1
            display.setdefault(key, label)
        words = [{"word": display[k], "count": n} for k, n in counter.most_common(60)]
        return {"kind": "words", "words": words, "total": sum(counter.values()), "hidden": hidden}

    entries = list(visible.order_by("-id").values("id", "text", "group")[:60])
    return {"kind": "entries", "entries": entries, "total": visible.count(), "hidden": hidden}


def parse_allocation(text):
    """'alloc:12=40,13=60' -> {'12': 40, '13': 60}"""
    out = {}
    for part in text.removeprefix("alloc:").split(","):
        key, _, val = part.partition("=")
        if key.strip().isdigit() and val.strip().isdigit():
            out[key.strip()] = int(val)
    return out


def standings(presentation_id, exclude_slide_id=None):
    """{participant_id: total quiz points}, optionally leaving out one question."""
    qs = Response.objects.filter(slide__presentation_id=presentation_id, points__gt=0)
    if exclude_slide_id is not None:
        qs = qs.exclude(slide_id=exclude_slide_id)
    return {pid: total for pid, total in qs.values("participant_id").annotate(t=Sum("points")).values_list("participant_id", "t")}


def _ranks(totals):
    """{participant_id: rank}; equal points share a rank."""
    values = sorted(totals.values(), reverse=True)
    return {pid: 1 + sum(1 for v in values if v > pts) for pid, pts in totals.items()}


def _names(presentation_id, pids):
    return dict(Participant.objects.filter(presentation_id=presentation_id, pid__in=list(pids)).values_list("pid", "nickname"))


def leaderboard(presentation, limit=10, exclude_slide_id=None):
    totals = standings(presentation.id, exclude_slide_id)
    top = sorted(totals.items(), key=lambda kv: -kv[1])[:limit]
    names = _names(presentation.id, [pid for pid, _ in top])
    return [{"name": names.get(pid, "Guest"), "points": pts} for pid, pts in top]


def quiz_board(presentation, slide, revealed, limit=10):
    """Leaderboard for the quiz question on screen.

    While voting is open it shows the standings BEFORE this question, so nobody can read who got it
    right from the screen. Once voting is locked it includes this question and shows how far each
    person moved (delta > 0 = moved up, None = new on the board)."""
    before = standings(presentation.id, exclude_slide_id=slide.id)
    now = standings(presentation.id) if revealed else before
    rank_now, rank_before = _ranks(now), _ranks(before)
    top = sorted(now.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
    names = _names(presentation.id, [pid for pid, _ in top])
    entries = []
    for pid, pts in top:
        delta = None
        if revealed and pid in rank_before:
            delta = rank_before[pid] - rank_now[pid]
        entries.append({"rank": rank_now[pid], "name": names.get(pid, "Guest"), "points": pts, "delta": delta})
    return entries


def rank_info(presentation_id, pid, exclude_slide_id=None):
    """(rank, players, moved) for one participant. moved = places gained since before the question."""
    now = standings(presentation_id)
    if not now.get(pid):
        return None, len(now), None
    rank = _ranks(now)[pid]
    moved = None
    if exclude_slide_id is not None:
        before = standings(presentation_id, exclude_slide_id)
        if pid in before:
            moved = _ranks(before)[pid] - rank
    return rank, len(now), moved


def masked_results_data(raw_results):
    results = {
        "kind": raw_results["kind"],
        "total": raw_results["total"],
        "hidden": raw_results.get("hidden", 0),
    }
    if raw_results["kind"] == "qa":
        results["questions"] = raw_results["questions"]
    elif raw_results["kind"] == "content":
        results["bullets"] = raw_results["bullets"]
    elif raw_results["kind"] == "pins":
        results["pins"] = raw_results["pins"]
        results["image_url"] = raw_results["image_url"]
    return results


def build_state(presentation, is_presenter=False):
    """Everything a browser needs to draw the current slide."""
    slide, total, index = current_slide(presentation)
    state = {
        "type": "state",
        "title": presentation.title,
        "index": index,
        "total": total,
        "has_quiz": presentation.slides.filter(type=Slide.QUIZ).exists(),
        "status": presentation.session_status,
        "ended": presentation.session_status == Presentation.ENDED,
        "slide": None,
    }
    if state["ended"] and state["has_quiz"]:
        state["podium"] = leaderboard(presentation, 3)
    if slide is not None:
        raw_results = results_data(slide)
        if is_presenter or not slide.voting_open:
            results = raw_results
        else:
            results = masked_results_data(raw_results)

        data = {
            "id": slide.id,
            "type": slide.type,
            "question": slide.question,
            "voting_open": slide.voting_open,
            "image_url": slide.effective_image_url,
            # is_correct is NOT sent here, otherwise the audience could read the answer
            "options": [{"id": o.id, "text": o.text} for o in slide.options.all()],
            "scale": None,
            "max_entries": MAX_TEXT_ENTRIES,
            "results": results,
            "correct_option_id": None,
            "leaderboard": None,
            "bullets": [o.text for o in slide.options.all()] if slide.type == Slide.CONTENT else [],
            "style": slide.style or {},
            "notes": slide.notes if is_presenter else "",
            "notes_known": bool(is_presenter),  # False = this copy was built without the notes
        }
        if slide.type == Slide.SCALE:
            data["scale"] = {
                "min": slide.scale_min,
                "max": slide.scale_max,
                "min_label": slide.scale_min_label,
                "max_label": slide.scale_max_label,
            }
        if slide.type == Slide.QUIZ:
            revealed = not slide.voting_open
            if revealed:
                # voting locked = reveal the answer, the explanation and the new standings
                data["correct_option_id"] = next((o.id for o in slide.options.all() if o.is_correct), None)
            data["explanation"] = slide.explanation if (revealed or is_presenter) else ""
            data["leaderboard"] = quiz_board(presentation, slide, revealed)
            data["leaderboard_live"] = not revealed  # True = standings before this question
        elif slide.type == Slide.TRUEFALSE:
            correct_opt_id = next((o.id for o in slide.options.all() if o.is_correct), None)
            if correct_opt_id is not None:
                revealed = not slide.voting_open
                if revealed:
                    data["correct_option_id"] = correct_opt_id
                data["explanation"] = slide.explanation if (revealed or is_presenter) else ""
        state["slide"] = data
    return state


def rank_for(presentation_id, pid):
    """(rank, players) of one participant in the quiz, or (None, players) if they scored nothing."""
    rank, players, _ = rank_info(presentation_id, pid)
    return rank, players


def audience_view(state):
    """What an audience member may see: nothing but a waiting message until the presenter starts."""
    if state.get("type") != "state":
        return state
    if state.get("status") == Presentation.LOBBY:
        return {**state, "slide": None, "waiting": True}
    slide = state.get("slide")
    if not slide:
        return state
    slide = {**slide, "notes": ""}  # presenter notes are private
    if slide.get("voting_open"):
        slide["explanation"] = ""   # explanations and standings appear with the answer, not before
        slide["leaderboard"] = None
    return {**state, "slide": slide}


def mine_for(presentation_id, pid, slide_id):
    """What this particular participant has already answered / scored."""
    mine = {
        "vote": None,
        "count": 0,
        "points": 0,
        "total_points": 0,
        "nickname": None,
        "upvoted_qa": [],
        "ranking": [],
    }
    if not pid:
        return mine
    mine["nickname"] = (
        Participant.objects.filter(presentation_id=presentation_id, pid=pid)
        .values_list("nickname", flat=True)
        .first()
    )
    if slide_id:
        rows = list(Response.objects.filter(slide_id=slide_id, participant_id=pid))
        mine["count"] = len(rows)
        mine["points"] = sum(r.points for r in rows)
        for r in rows:
            if r.option_id is not None:
                mine["vote"] = r.option_id
            elif r.value is not None:
                mine["vote"] = r.value
            elif r.text.startswith("rank:"):
                mine["vote"] = [int(x) for x in r.text.removeprefix("rank:").split(",") if x.isdigit()]
                mine["ranking"] = mine["vote"]
            elif r.text.startswith("alloc:"):
                mine["vote"] = parse_allocation(r.text)
            elif r.text.startswith("upvote:"):
                raw_qid = r.text.removeprefix("upvote:")
                if raw_qid.isdigit():
                    mine["upvoted_qa"].append(int(raw_qid))
    mine["total_points"] = (
        Response.objects.filter(slide__presentation_id=presentation_id, participant_id=pid)
        .aggregate(t=Sum("points"))["t"]
        or 0
    )
    return mine


# ------------------------------------------------------------------ answers
def quiz_points(slide):
    bonus = 0
    if slide.opened_at:
        elapsed = (timezone.now() - slide.opened_at).total_seconds()
        bonus = max(0, int(QUIZ_BONUS_POINTS * (1 - elapsed / QUIZ_BONUS_SECONDS)))
    return QUIZ_BASE_POINTS + bonus


def qa_moderate(slide, question_id, action):
    """Mark question answered or toggle visibility / delete."""
    q = Response.objects.filter(id=question_id, slide=slide, text__startswith="qa:").first()
    if not q:
        return False
    if action == "answered":
        q.group = "answered" if q.group != "answered" else ""
        q.save(update_fields=["group"])
    elif action == "hide":
        q.is_hidden = not q.is_hidden
        q.save(update_fields=["is_hidden"])
    elif action == "delete":
        Response.objects.filter(slide=slide, text=f"upvote:{q.id}").delete()
        q.delete()
    return True


def save_answer(presentation_id, pid, content, ip_hash="", self_paced=False):
    """Validate and store one answer. Returns {"error": code} or {"slide_id", "broadcast"}.

    self_paced=True is used by the /p/<code>/ page: people answer at their own speed, so the
    "must be the slide on screen" check is skipped (the presentation still has to be open)."""
    if not pid:
        return {"error": "no_session"}
    try:
        slide = (
            Slide.objects.select_related("presentation")
            .prefetch_related("options")
            .get(id=content.get("slide_id"), presentation_id=presentation_id)
        )
        if self_paced:
            if not slide.presentation.self_paced or not slide.presentation.accepting_responses:
                return {"error": "closed"}
        else:
            active, _, _ = current_slide(slide.presentation)
            if active is None or active.id != slide.id:
                return {"error": "not_current"}
            if not slide.voting_open:
                return {"error": "closed"}
        if over_ip_limit(slide, pid, ip_hash):
            return {"error": "ip_limit"}

        if slide.type == Slide.CONTENT:
            return {"error": "closed"}

        if slide.type in (Slide.POLL, Slide.QUIZ, Slide.TRUEFALSE):
            option_id = int(content.get("option_id"))
            option = next((o for o in slide.options.all() if o.id == option_id), None)
            if option is None:
                return {"error": "bad_request"}
            points = quiz_points(slide) if slide.type == Slide.QUIZ and option.is_correct else 0
            with transaction.atomic():
                existing = Response.objects.filter(slide=slide, participant_id=pid, text="").first()
                if existing:
                    if content.get("allow_change") or content.get("change"):
                        existing.option = option
                        existing.points = points
                        existing.ip_hash = ip_hash
                        existing.save(update_fields=["option", "points", "ip_hash"])
                    else:
                        return {"error": "already_voted"}
                else:
                    Response.objects.create(
                        slide=slide, option=option, participant_id=pid, points=points, ip_hash=ip_hash
                    )
            return {"slide_id": slide.id, "broadcast": True}

        if slide.type == Slide.POINTS100:
            alloc = content.get("allocation")
            if not isinstance(alloc, dict):
                return {"error": "bad_request"}
            valid_ids = {str(o.id) for o in slide.options.all()}
            clean = {}
            for k, v in alloc.items():
                if str(k) not in valid_ids:
                    return {"error": "bad_request"}
                v = int(v)
                if v < 0:
                    return {"error": "bad_request"}
                if v:
                    clean[str(k)] = v
            if sum(clean.values()) != 100:
                return {"error": "bad_total"}
            text = "alloc:" + ",".join(f"{k}={v}" for k, v in sorted(clean.items(), key=lambda kv: int(kv[0])))
            with transaction.atomic():
                existing = Response.objects.filter(slide=slide, participant_id=pid, text__startswith="alloc:").first()
                if existing:
                    existing.text = text
                    existing.ip_hash = ip_hash
                    existing.save(update_fields=["text", "ip_hash"])
                else:
                    Response.objects.create(slide=slide, text=text, participant_id=pid, ip_hash=ip_hash)
            return {"slide_id": slide.id, "broadcast": True}

        if slide.type == Slide.PIN:
            coords = content.get("coords") or {}
            try:
                x = float(coords.get("x", content.get("x", 0)))
                y = float(coords.get("y", content.get("y", 0)))
                x = round(min(max(x, 0.0), 100.0), 1)
                y = round(min(max(y, 0.0), 100.0), 1)
            except (ValueError, TypeError):
                return {"error": "bad_request"}
            pin_str = f"pin:{x},{y}"
            with transaction.atomic():
                existing = Response.objects.filter(slide=slide, participant_id=pid).first()
                if existing:
                    if content.get("allow_change") or content.get("change"):
                        existing.text = pin_str
                        existing.ip_hash = ip_hash
                        existing.save(update_fields=["text", "ip_hash"])
                    else:
                        return {"error": "already_voted"}
                else:
                    Response.objects.create(slide=slide, text=pin_str, participant_id=pid, ip_hash=ip_hash)
            return {"slide_id": slide.id, "broadcast": True}

        if slide.type == Slide.SCALE:
            value = int(content.get("value"))
            if not slide.scale_min <= value <= slide.scale_max:
                return {"error": "bad_request"}
            with transaction.atomic():
                existing = Response.objects.filter(slide=slide, participant_id=pid, text="").first()
                if existing:
                    if content.get("allow_change") or content.get("change"):
                        existing.value = value
                        existing.ip_hash = ip_hash
                        existing.save(update_fields=["value", "ip_hash"])
                    else:
                        return {"error": "already_voted"}
                else:
                    Response.objects.create(slide=slide, value=value, participant_id=pid, ip_hash=ip_hash)
            return {"slide_id": slide.id, "broadcast": True}

        if slide.type == Slide.RANKING:
            order = content.get("ranking")
            if isinstance(order, str):
                order = [int(x.strip()) for x in order.split(",") if x.strip().isdigit()]
            elif isinstance(order, (list, tuple)):
                order = [int(x) for x in order if str(x).isdigit()]
            else:
                return {"error": "bad_request"}

            valid_ids = {o.id for o in slide.options.all()}
            if set(order) != valid_ids or len(order) != len(valid_ids):
                return {"error": "bad_request"}

            rank_str = f"rank:{','.join(str(x) for x in order)}"
            with transaction.atomic():
                existing = Response.objects.filter(slide=slide, participant_id=pid, text__startswith="rank:").first()
                if existing:
                    existing.text = rank_str
                    existing.ip_hash = ip_hash
                    existing.save(update_fields=["text", "ip_hash"])
                else:
                    Response.objects.create(slide=slide, text=rank_str, participant_id=pid, ip_hash=ip_hash)
            return {"slide_id": slide.id, "broadcast": True}

        if slide.type == Slide.PIN:
            coords = content.get("coords") or {}
            try:
                x = float(coords.get("x", content.get("x", 0)))
                y = float(coords.get("y", content.get("y", 0)))
                x = round(min(max(x, 0.0), 100.0), 1)
                y = round(min(max(y, 0.0), 100.0), 1)
            except (ValueError, TypeError):
                return {"error": "bad_request"}
            pin_str = f"pin:{x},{y}"
            with transaction.atomic():
                existing = Response.objects.filter(slide=slide, participant_id=pid).first()
                if existing:
                    if content.get("allow_change") or content.get("change"):
                        existing.text = pin_str
                        existing.ip_hash = ip_hash
                        existing.save(update_fields=["text", "ip_hash"])
                    else:
                        return {"error": "already_voted"}
                else:
                    Response.objects.create(slide=slide, text=pin_str, participant_id=pid, ip_hash=ip_hash)
            return {"slide_id": slide.id, "broadcast": True}

        if slide.type == Slide.QA:
            qa_action = content.get("qa_action")
            if qa_action == "upvote":
                qid = int(content.get("question_id", 0))
                target = Response.objects.filter(id=qid, slide=slide, text__startswith="qa:").first()
                if not target:
                    return {"error": "bad_request"}
                upvote_tag = f"upvote:{qid}"
                with transaction.atomic():
                    existing_upvote = Response.objects.filter(slide=slide, participant_id=pid, text=upvote_tag).first()
                    if existing_upvote:
                        existing_upvote.delete()
                    else:
                        Response.objects.create(slide=slide, text=upvote_tag, participant_id=pid, ip_hash=ip_hash)
                return {"slide_id": slide.id, "broadcast": True}
            else:
                text = " ".join(str(content.get("text", "")).split())[:280]
                if not text:
                    return {"error": "bad_request"}
                mine_qs = Response.objects.filter(slide=slide, participant_id=pid, text__startswith="qa:")
                if mine_qs.count() >= MAX_TEXT_ENTRIES:
                    return {"error": "limit"}
                hidden = is_blocked(text) or (
                    settings.AI_MODERATION and ai.ai_enabled() and ai.moderate_text(text)
                )
                Response.objects.create(
                    slide=slide, text=f"qa:{text}", participant_id=pid, is_hidden=bool(hidden), ip_hash=ip_hash
                )
                return {"slide_id": slide.id, "broadcast": not hidden}

        # word cloud / open text
        limit = 60 if slide.type == Slide.WORDCLOUD else 200
        text = " ".join(str(content.get("text", "")).split())[:limit]
        if not text:
            return {"error": "bad_request"}
        mine = Response.objects.filter(slide=slide, participant_id=pid)
        if mine.count() >= MAX_TEXT_ENTRIES:
            return {"error": "limit"}
        if mine.filter(text__iexact=text).exists():
            return {"error": "duplicate"}
        hidden = is_blocked(text) or (
            settings.AI_MODERATION and ai.ai_enabled() and ai.moderate_text(text)
        )
        Response.objects.create(
            slide=slide, text=text, participant_id=pid, is_hidden=bool(hidden), ip_hash=ip_hash
        )
        return {"slide_id": slide.id, "broadcast": not hidden}

    except IntegrityError:
        return {"error": "already_voted"}
    except (ObjectDoesNotExist, ValueError, TypeError):
        return {"error": "bad_request"}

    except IntegrityError:
        return {"error": "already_voted"}
    except (ObjectDoesNotExist, ValueError, TypeError):
        return {"error": "bad_request"}


# ----------------------------------------------------- text for AI summaries
def describe_slide(slide):
    """Plain-text description of one slide's results, used as input for AI summaries."""
    r = results_data(slide)
    lines = [f"Question ({slide.get_type_display()}): {slide.question}", f"Total answers: {r['total']}"]
    if r["kind"] == "options":
        for o in slide.options.all():
            mark = " (correct answer)" if slide.type == Slide.QUIZ and o.is_correct else ""
            lines.append(f"- {o.text}{mark}: {r['counts'].get(str(o.id), 0)} votes")
    elif r["kind"] == "scale":
        lines.append(f"Scale {slide.scale_min}-{slide.scale_max}; average: {r['average']}")
        lines.append("Distribution: " + ", ".join(f"{k}: {v}" for k, v in r["counts"].items()))
    elif r["kind"] == "allocation":
        for o in slide.options.all():
            lines.append(f"- {o.text}: {r['averages'].get(str(o.id), 0)} points on average")
    elif r["kind"] == "words":
        lines.append("Words: " + ", ".join(f"{w['word']} ({w['count']})" for w in r["words"][:40]))
    else:
        texts = Response.objects.filter(slide=slide, is_hidden=False).values_list("text", flat=True)[:100]
        lines.extend(f"- {t[:200]}" for t in texts)
    return "\n".join(lines)


# -------------------------------------------------- remote token & AI generator
from django.core import signing


def get_remote_token(presentation):
    """Generate a tamper-proof signed token for mobile presenter remote access."""
    return signing.dumps(
        {"presentation_id": presentation.id, "owner_id": presentation.owner_id},
        salt="livepoll-remote-token",
    )


def verify_remote_token(token, presentation_id):
    """Verify that a signed remote token is valid for the given presentation."""
    if not token:
        return False
    try:
        data = signing.loads(token, salt="livepoll-remote-token", max_age=86400 * 2)  # valid 48 hours
        return data.get("presentation_id") == presentation_id
    except Exception:
        return False


def generate_full_presentation(user, topic, count=5, theme=DEFAULT_THEME, audience_type="General"):
    """Generate a complete interactive presentation using AI or smart fallback."""
    count = min(max(int(count), 3), 10)
    title = ""
    questions = []

    if ai.ai_enabled():
        try:
            title, questions = ai.generate_full_presentation_ai(topic, count, audience_type)
        except Exception:
            logger.exception("AI full presentation generation failed; using fallback")

    if not questions:
        title, questions = ai.generate_presentation_fallback(topic, count)

    theme_val = normalize_theme(theme)
    presentation = Presentation.objects.create(
        owner=user,
        title=title[:200],
        theme=theme_val,
    )

    for q in questions:
        create_slide(presentation, **q)

    return presentation


def reset_presentation(presentation):
    """Clear all active participant answers across all slides in a presentation."""
    with transaction.atomic():
        Response.objects.filter(slide__presentation=presentation).delete()
        Participant.objects.filter(presentation=presentation).delete()
        presentation.current_index = 0
        presentation.session_status = Presentation.LOBBY  # a fresh run waits for Start
        presentation.save(update_fields=["current_index", "session_status"])


def duplicate_slide(slide):
    """Copy a slide (question, options, settings, image) right after the original. Answers are not copied."""
    with transaction.atomic():
        Slide.objects.filter(presentation=slide.presentation, order__gt=slide.order).update(order=models_F("order") + 1)
        copy = Slide.objects.create(
            presentation=slide.presentation, type=slide.type, question=slide.question[:300],
            order=slide.order + 1, required=slide.required,
            image=slide.image or None, image_url=slide.image_url,
            scale_min=slide.scale_min, scale_max=slide.scale_max,
            scale_min_label=slide.scale_min_label, scale_max_label=slide.scale_max_label,
            notes=slide.notes, explanation=slide.explanation, style=dict(slide.style or {}),
        )
        Option.objects.bulk_create(
            [Option(slide=copy, text=o.text, order=o.order, is_correct=o.is_correct) for o in slide.options.all()]
        )
    return copy


def archive_session(presentation, name=None):
    """Save an immutable snapshot of all current results into a SessionInstance, then reset active responses."""
    from .models import SessionInstance

    slide_snapshots = []
    total_responses = 0
    participants_count = Participant.objects.filter(presentation=presentation).count()

    for s in presentation.slides.all():
        r = results_data(s)
        total_responses += r.get("total", 0)
        slide_snapshots.append({
            "slide_id": s.id,
            "question": s.question,
            "type": s.type,
            "results": r,
        })

    run_name = name or f"Session #{presentation.session_runs.count() + 1} ({timezone.now().strftime('%b %d, %H:%M')})"
    instance = SessionInstance.objects.create(
        presentation=presentation,
        name=run_name,
        total_participants=participants_count,
        total_responses=total_responses,
        data_snapshot={"slides": slide_snapshots, "archived_at": timezone.now().isoformat(),
                       "leaderboard": leaderboard(presentation, 10)},
    )

    reset_presentation(presentation)
    broadcast(presentation.id, build_state(presentation))
    return instance




# ------------------------------------------------------------ PowerPoint import
MAX_IMPORT_MB = 15
MAX_IMPORT_SLIDES = 60


class ImportError_(Exception):
    """Raised with a message that is safe to show to the user."""


def import_pptx(user, upload):
    """Create a presentation from a .pptx file: every slide becomes a content slide
    (title + bullet points). Interactive questions can then be added in the editor."""
    from io import BytesIO

    if upload.size > MAX_IMPORT_MB * 1024 * 1024:
        raise ImportError_(f"That file is too large (max {MAX_IMPORT_MB} MB).")
    if not upload.name.lower().endswith(".pptx"):
        raise ImportError_("Please choose a PowerPoint (.pptx) file.")
    try:
        from pptx import Presentation as Deck
        deck = Deck(BytesIO(upload.read()))
    except Exception:
        raise ImportError_("We could not read that file. Save it as .pptx from PowerPoint and try again.")

    slides_spec = []
    for number, sl in enumerate(deck.slides, start=1):
        if number > MAX_IMPORT_SLIDES:
            break
        title, bullets = "", []
        title_shape = sl.shapes.title
        if title_shape is not None and title_shape.has_text_frame:
            title = " ".join(title_shape.text_frame.text.split())
        for shape in sl.shapes:
            if (title_shape is not None and shape.shape_id == title_shape.shape_id) or not getattr(shape, "has_text_frame", False):
                continue
            for para in shape.text_frame.paragraphs:
                text = " ".join("".join(r.text for r in para.runs).split())
                if text:
                    bullets.append(text[:200])
        if not title and bullets:
            title = bullets.pop(0)
        if not title and not bullets:
            continue
        slides_spec.append((title[:300] or f"Slide {number}", bullets[:10]))
    if not slides_spec:
        raise ImportError_("That file has no text we can import.")

    name = upload.name.rsplit(".", 1)[0][:190] or "Imported presentation"
    with transaction.atomic():
        presentation = Presentation.objects.create(owner=user, title=name, theme=DEFAULT_THEME)
        for title, bullets in slides_spec:
            create_slide(presentation, slide_type=Slide.CONTENT, question=title,
                         options=[(b, False) for b in bullets])
    return presentation



# ------------------------------------------------ archived run: readable rows
def snapshot_rows(run):
    """Turn a saved SessionInstance snapshot into plain rows for the history page and CSV.

    Returns a list of {"question", "type", "total", "rows": [{"label", "value", "pct"}], "note"}."""
    snap = run.data_snapshot or {}
    slides = snap.get("slides", [])
    ids = [s.get("slide_id") for s in slides if s.get("slide_id")]
    option_text = {str(o.id): o.text for o in Option.objects.filter(slide_id__in=ids)}

    def label(opt_id):
        return option_text.get(str(opt_id), "(option removed)")

    def with_pct(pairs, total=None):
        total = total if total is not None else sum(v for _, v in pairs)
        return [{"label": l, "value": v, "pct": round(v / total * 100) if total else 0} for l, v in pairs]

    out = []
    for s in slides:
        r = s.get("results") or {}
        kind = r.get("kind")
        item = {"question": s.get("question", ""), "type": s.get("type", ""), "total": r.get("total", 0),
                "rows": [], "note": ""}
        if kind == "options":
            item["rows"] = with_pct([(label(k), v) for k, v in (r.get("counts") or {}).items()])
        elif kind == "ranking":
            item["rows"] = with_pct([(label(k), v) for k, v in (r.get("scores") or {}).items()])
            item["note"] = "Borda score (higher = ranked higher)"
        elif kind == "allocation":
            avgs = r.get("averages") or {}
            item["rows"] = [{"label": label(k), "value": v, "pct": round(v)} for k, v in avgs.items()]
            item["note"] = "Average points out of 100"
        elif kind == "scale":
            item["rows"] = with_pct([(f"{k}", v) for k, v in (r.get("counts") or {}).items()])
            if r.get("average") is not None:
                item["note"] = f"Average {r['average']}"
        elif kind == "words":
            item["rows"] = with_pct([(w["word"], w["count"]) for w in r.get("words", [])[:20]])
        elif kind == "qa":
            item["rows"] = [{"label": q["text"], "value": q["upvotes"], "pct": 0} for q in r.get("questions", [])[:20]]
            item["note"] = "Upvotes per question"
        elif kind == "entries":
            item["rows"] = [{"label": e["text"], "value": "", "pct": 0} for e in r.get("entries", [])[:20]]
        elif kind == "pins":
            item["note"] = f"{r.get('total', 0)} pins placed"
        elif kind == "content":
            item["note"] = "Content slide"
        out.append(item)
    return out
