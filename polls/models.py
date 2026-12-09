import secrets

from django.conf import settings
from django.db import models


def generate_join_code():
    """Random 8-digit code that is not used by any other presentation."""
    while True:
        code = "".join(secrets.choice("0123456789") for _ in range(8))
        if not Presentation.objects.filter(join_code=code).exists():
            return code


DEFAULT_THEME = "modern_minimal"

# The five presentation (slide) themes. Only the slide canvas is themed; the app chrome never changes.
PRESENTATION_THEMES = [
    ("modern_minimal", "Modern Business"),
    ("creative_gradient", "Creative Gradient"),
    ("elegant_light", "Elegant Minimal"),
    ("corporate_professional", "Corporate Blue"),
    ("dark_executive", "Dark Executive"),
]

THEME_INFO = {
    "modern_minimal": {
        "tagline": "Navy, white and amber",
        "description": "Crisp business look: navy header band, amber accents and clean sans-serif type.",
        "colors": ["#14213D", "#FFFFFF", "#FFB020"],
    },
    "creative_gradient": {
        "tagline": "Purple, blue and pink",
        "description": "Vibrant gradient backdrop with glass panels, floating shapes and rounded type.",
        "colors": ["#7C3AED", "#2563EB", "#EC4899"],
    },
    "elegant_light": {
        "tagline": "Linen, beige and dark type",
        "description": "Calm editorial style: warm linen paper, serif headings and fine rules.",
        "colors": ["#F4EDE4", "#D9C7B0", "#2B2320"],
    },
    "corporate_professional": {
        "tagline": "Professional blue and white",
        "description": "Structured corporate deck: solid blue title bar, corner accent and tidy grids.",
        "colors": ["#0B5CAD", "#FFFFFF", "#38BDF8"],
    },
    "dark_executive": {
        "tagline": "Black, charcoal and gold",
        "description": "Premium boardroom style: charcoal canvas, gold frame and serif headlines.",
        "colors": ["#0B0B0F", "#26262E", "#D4AF37"],
    },
}

# Older theme keys still stored in existing presentations map onto the five new designs.
LEGACY_THEME_MAP = {
    "ocean": "modern_minimal", "indigo": "modern_minimal", "teal_mint": "modern_minimal",
    "midnight_gold": "dark_executive", "midnight": "dark_executive",
    "geometric_navy": "corporate_professional", "electric_blue": "corporate_professional",
    "emerald_growth": "elegant_light", "emerald": "elegant_light",
    "royal_violet": "creative_gradient", "coral_sunset": "creative_gradient", "sunset": "creative_gradient",
}


def normalize_theme(key):
    """Return one of the five current theme keys for any (possibly legacy or unknown) value."""
    valid = {k for k, _ in PRESENTATION_THEMES}
    if key in valid:
        return key
    return LEGACY_THEME_MAP.get(key, DEFAULT_THEME)


THEME_CHOICES = PRESENTATION_THEMES + [
    ("ocean", "Ocean Linen (Cream & Amber)"),
    ("midnight_gold", "Midnight Gold (Executive Dark)"),
    ("geometric_navy", "Geometric Navy (Corporate Deck)"),
    ("electric_blue", "Electric Blue (Cyber Tech)"),
    ("emerald_growth", "Emerald Growth (Forest & Mint)"),
    ("royal_violet", "Royal Violet (Purple & Lavender)"),
    ("coral_sunset", "Coral Sunset (Peach & Tangerine)"),
    ("teal_mint", "Teal Mountain (Mint Breeze)"),
    ("indigo", "Indigo Classic"),
    ("emerald", "Emerald Classic"),
    ("sunset", "Sunset Classic"),
    ("midnight", "Midnight Classic"),
]


class Presentation(models.Model):
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="presentations"
    )
    title = models.CharField(max_length=200)
    join_code = models.CharField(max_length=8, unique=True, default=generate_join_code)
    current_index = models.PositiveIntegerField(default=0)
    theme = models.CharField(max_length=30, choices=THEME_CHOICES, default=DEFAULT_THEME)
    accepting_responses = models.BooleanField(default=True)
    form_description = models.TextField(blank=True, default="")
    # Optional anti-abuse limit: at most this many different people per network address
    # per question. 0 = no limit. Leave at 0 for classrooms where everyone shares one Wi-Fi.
    max_per_ip = models.PositiveSmallIntegerField(default=0)
    # Live session state: lobby (audience waits) -> live -> ended. Saved, so a refresh never reopens an ended session.
    LOBBY, LIVE, ENDED = "lobby", "live", "ended"
    session_status = models.CharField(
        max_length=8, default="lobby",
        choices=[("lobby", "Waiting to start"), ("live", "Live"), ("ended", "Ended")],
    )
    # Self-paced mode: people answer every slide on their own at /p/<code>/, no presenter needed.
    self_paced = models.BooleanField(default=False)
    # Self-paced practice: show the options of poll / quiz questions in a random order, and (if > 0)
    # give each person only this many randomly chosen questions.
    shuffle_options = models.BooleanField(default=False)
    question_limit = models.PositiveSmallIntegerField(default=0)
    # Branding (applies to the slide canvas only, never to the app chrome)
    brand_color = models.CharField(max_length=7, blank=True, default="")
    brand_logo = models.ImageField(upload_to="logos/%Y/%m/", blank=True, null=True)
    background_image = models.ImageField(upload_to="backgrounds/%Y/%m/", blank=True, null=True)
    rtl = models.BooleanField(default=False)  # right-to-left languages (Arabic, Hebrew, ...)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.title

    @property
    def response_count(self):
        """Answers received so far across all slides (shown on the Responses tab)."""
        return Response.objects.filter(slide__presentation=self).count()

    @property
    def theme_label(self):
        return dict(PRESENTATION_THEMES)[self.slide_theme]

    @property
    def slide_theme(self):
        """The slide-theme key to render with (legacy values are mapped)."""
        return normalize_theme(self.theme)

    @property
    def brand_style(self):
        """Inline CSS custom properties that re-colour the slide canvas with the brand colour."""
        import re
        c = (self.brand_color or "").strip()
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", c):
            return ""
        return f"--primary:{c};--c1:{c};--sc-accent:{c};"

    @property
    def background_url(self):
        if self.background_image:
            try:
                return self.background_image.url
            except Exception:
                return ""
        return ""

    @property
    def canvas_style(self):
        """Inline CSS variables for the slide canvas: brand colour and optional background picture."""
        style = self.brand_style
        url = self.background_url
        if url:
            safe = (url.replace("\\", "%5C").replace('"', "%22").replace("'", "%27")
                    .replace("(", "%28").replace(")", "%29").replace(" ", "%20").replace(";", "%3B"))
            style += f'--bg-image:url("{safe}");'
        return style

    @property
    def brand_logo_url(self):
        if self.brand_logo:
            try:
                return self.brand_logo.url
            except Exception:
                return ""
        return ""

    @property
    def display_code(self):
        return f"{self.join_code[:4]} {self.join_code[4:]}"


class Slide(models.Model):
    POLL = "poll"
    WORDCLOUD = "wordcloud"
    SCALE = "scale"
    QUIZ = "quiz"
    TEXT = "text"
    QA = "qa"
    RANKING = "ranking"
    CONTENT = "content"
    TRUEFALSE = "truefalse"
    PIN = "pin"
    POINTS100 = "points100"
    # Form-only field types (used by self-paced forms; shown as plain text boxes in live sessions)
    EMAIL = "email"
    PHONE = "phone"
    DATE = "date"
    PARAGRAPH = "paragraph"
    DROPDOWN = "dropdown"
    CHECKBOXES = "checkboxes"
    FORM_TYPE_CHOICES = [
        (EMAIL, "Email address"),
        (PHONE, "Phone number"),
        (DATE, "Date"),
        (PARAGRAPH, "Long answer (paragraph)"),
        (DROPDOWN, "Dropdown"),
        (CHECKBOXES, "Checkboxes (pick several)"),
    ]
    TEXT_LIKE_FORM_TYPES = (EMAIL, PHONE, DATE, PARAGRAPH)

    TYPE_CHOICES = [
        (POLL, "Poll (multiple choice)"),
        (WORDCLOUD, "Word cloud"),
        (SCALE, "Scale"),
        (QUIZ, "Quiz (one correct answer)"),
        (TEXT, "Open text"),
        (QA, "Audience Q&A (with upvoting)"),
        (RANKING, "Ranking (prioritization)"),
        (CONTENT, "Content slide (informational)"),
        (TRUEFALSE, "True / False"),
        (PIN, "Pin on Image (Heatmap)"),
        (POINTS100, "100 points (spread points over options)"),
    ]
    ALL_TYPE_CHOICES = TYPE_CHOICES + FORM_TYPE_CHOICES

    presentation = models.ForeignKey(Presentation, on_delete=models.CASCADE, related_name="slides")
    type = models.CharField(max_length=20, choices=ALL_TYPE_CHOICES, default=POLL)
    required = models.BooleanField(default=False)  # self-paced forms: must be answered
    question = models.CharField(max_length=300)
    order = models.PositiveIntegerField(default=0)
    voting_open = models.BooleanField(default=True)
    notes = models.TextField(blank=True, default="")  # private presenter notes, never sent to the audience
    # quiz only: shown to the audience together with the correct answer, never before voting is locked
    explanation = models.TextField(blank=True, default="")
    image = models.ImageField(upload_to="slides/%Y/%m/", blank=True, null=True)
    image_url = models.URLField(max_length=500, blank=True)
    # Look of the slide text (size, bold, italic, underline, alignment, colour) and the content-slide
    # variant ("heading", "text", "image"). Always cleaned by services.clean_style before it is saved.
    style = models.JSONField(default=dict, blank=True)

    # scale slides
    scale_min = models.PositiveSmallIntegerField(default=1)
    scale_max = models.PositiveSmallIntegerField(default=5)
    scale_min_label = models.CharField(max_length=60, blank=True)
    scale_max_label = models.CharField(max_length=60, blank=True)

    # quiz speed bonus is measured from this moment
    opened_at = models.DateTimeField(null=True, blank=True)

    # cached AI summary (re-used while the number of answers has not changed)
    ai_summary = models.TextField(blank=True)
    ai_summary_count = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]

    def __str__(self):
        return self.question

    @property
    def effective_image_url(self):
        if self.image:
            try:
                return self.image.url
            except Exception:
                pass
        return self.image_url or ""


class SessionInstance(models.Model):
    """Archived historical run of a presentation, preserving responses."""
    presentation = models.ForeignKey(Presentation, on_delete=models.CASCADE, related_name="session_runs")
    name = models.CharField(max_length=120, default="Session Run")
    created_at = models.DateTimeField(auto_now_add=True)
    total_participants = models.PositiveIntegerField(default=0)
    total_responses = models.PositiveIntegerField(default=0)
    data_snapshot = models.JSONField(default=dict)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.presentation.title} - {self.name}"


class Option(models.Model):
    slide = models.ForeignKey(Slide, on_delete=models.CASCADE, related_name="options")
    text = models.CharField(max_length=200)
    order = models.PositiveIntegerField(default=0)
    is_correct = models.BooleanField(default=False)  # quiz slides only

    class Meta:
        ordering = ["order", "id"]

    def __str__(self):
        return self.text


class Participant(models.Model):
    """Anonymous audience member, identified by a session id. Nickname is optional."""

    presentation = models.ForeignKey(
        Presentation, on_delete=models.CASCADE, related_name="participants"
    )
    pid = models.CharField(max_length=64)
    nickname = models.CharField(max_length=24)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["presentation", "pid"], name="unique_participant")
        ]

    def __str__(self):
        return self.nickname


class Response(models.Model):
    """One answer. Uses `option` (poll/quiz), `value` (scale) or `text` (wordcloud/text)."""

    slide = models.ForeignKey(Slide, on_delete=models.CASCADE, related_name="responses")
    option = models.ForeignKey(
        Option, null=True, blank=True, on_delete=models.CASCADE, related_name="responses"
    )
    value = models.PositiveSmallIntegerField(null=True, blank=True)
    text = models.CharField(max_length=1000, blank=True)
    group = models.CharField(max_length=100, blank=True)  # AI theme / merged word
    is_hidden = models.BooleanField(default=False)  # held back by moderation or hidden by presenter
    points = models.PositiveIntegerField(default=0)  # quiz points
    participant_id = models.CharField(max_length=64)
    ip_hash = models.CharField(max_length=64, blank=True)  # salted hash, never the raw address
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            # Poll / quiz / scale answers (text is empty): one per participant per slide.
            # Text answers may be several per participant (limited in code).
            models.UniqueConstraint(
                fields=["slide", "participant_id"],
                condition=models.Q(text=""),
                name="one_choice_per_slide",
            )
        ]

    def __str__(self):
        return f"{self.participant_id[:6]} on {self.slide_id}"


# Google Forms-like Module Models
from .form_models import (
    Form,
    FormFolder,
    FormSection,
    FormQuestion,
    FormOption,
    FormGridRow,
    FormGridColumn,
    FormResponse,
    QuestionResponse,
    ExportFile,
    generate_form_share_code,
    FORM_THEME_CHOICES,
    QUESTION_TYPE_CHOICES,
)
